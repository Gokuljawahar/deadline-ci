"""deadline-ci command line: unit tests for time."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

from . import __version__, config, report
from .check import evaluate
from .results import aggregate
from .runner import RunError, build, log, make_target
from . import trace as kernel_trace


def _git_sha() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
    except Exception:
        return None


def _load_json(path) -> dict | None:
    p = Path(path)
    return json.loads(p.read_text()) if p.exists() else None


def _emit(cfg, outcome, args) -> int:
    print(report.text(cfg, outcome))
    md = report.markdown(cfg, outcome)
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(md)
        log(f"markdown report written to {args.report}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(md)
    return 0 if outcome.passed else 1


def _write_timelines(cfg, results: dict, out_dir: Path) -> None:
    from .visual import svg_timeline
    for d in results.get("diagnosis") or []:
        tl = next((e["timeline"] for e in d.get("examples", []) if e.get("timeline")), None)
        if tl:
            path = out_dir / f"{cfg.program}.{cfg.target_name}.{d['task']}.timeline.svg"
            path.write_text(svg_timeline(tl, d["task"], f"Who stole the deadline? — {cfg.program} / {d['task']}"))
            log(f"timeline of the worst miss written to {path}")


def _guess_seconds(run_args: list) -> int:
    """Trace long enough to cover the program: its --duration-s plus a margin."""
    for i, a in enumerate(run_args):
        if a in ("--duration-s", "--duration") and i + 1 < len(run_args):
            try:
                return int(float(run_args[i + 1])) + 3
            except ValueError:
                pass
    return 15


def cmd_run(args) -> int:
    cfg = config.load(args.config, args.target)
    if args.host:
        cfg.target["host"] = args.host
    if args.repeat:
        cfg.repeat = args.repeat
    if args.no_probe:
        cfg.probe_args = None

    bins = build(cfg, Path(args.build_dir))
    if args.build_only:
        log(f"built: {', '.join(str(b) for b in bins.values())}")
        return 0

    tgt = make_target(cfg)
    tgt.upload(bins)
    probe = None
    if "probe" in bins:
        log("measuring environment noise (rtprobe)…")
        probe = tgt.run("rtprobe", bins["probe"], cfg.probe_args)
    runs = []
    for n in range(cfg.repeat):
        log(f"run {n + 1}/{cfg.repeat}: {cfg.output} {' '.join(cfg.run_args)}")
        runs.append(tgt.run(cfg.output, bins["app"], cfg.run_args))

    results = aggregate(runs, probe, meta={
        "target": cfg.target_name, "commit": _git_sha(), "tool_version": __version__,
        "when": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    })
    out = Path(args.out or f".deadline-ci/{cfg.program}.{cfg.target_name}.results.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=2))
    log(f"results written to {out}")

    baseline = None if args.update_baseline else (_load_json(cfg.baseline) if cfg.baseline else None)
    outcome = evaluate(cfg, results, baseline)

    mode = "always" if args.trace else ("never" if args.no_trace else cfg.trace_mode)
    want_trace = cfg.target_name != "local" and (mode == "always" or (mode == "on-failure" and not outcome.passed))
    if want_trace:
        secs = cfg.trace_seconds or _guess_seconds(cfg.run_args)
        log(f"capturing a QNX kernel trace of one more run ({secs} s) to find who stole the deadlines…")
        try:
            run, text = tgt.run_traced(cfg.output, bins["app"], cfg.run_args, secs, out.parent / "trace")
            results["diagnosis"] = kernel_trace.analyze(kernel_trace.parse(text), run)
            if not any(d.get("misses_analyzed") for d in results["diagnosis"]):
                results["diagnosis_note"] = "the traced run recorded no missed deadlines to analyse"
        except RunError as e:
            log(f"trace diagnosis skipped: {e}")
            results["diagnosis_note"] = f"trace capture failed: {e}"
        out.write_text(json.dumps(results, indent=2))
        _write_timelines(cfg, results, out.parent)
        outcome = evaluate(cfg, results, baseline)

    rc = _emit(cfg, outcome, args)

    if args.update_baseline and cfg.baseline:
        cfg.baseline.parent.mkdir(parents=True, exist_ok=True)
        cfg.baseline.write_text(json.dumps({k: v for k, v in results.items() if k != "raw"}, indent=2))
        log(f"baseline updated: {cfg.baseline}")
    return rc


def cmd_check(args) -> int:
    cfg = config.load(args.config, args.target)
    results = _load_json(args.results)
    if results is None:
        raise RunError(f"no results file at {args.results}")
    bpath = args.baseline or cfg.baseline
    baseline = _load_json(bpath) if bpath else None
    return _emit(cfg, evaluate(cfg, results, baseline), args)


def cmd_baseline(args) -> int:
    cfg = config.load(args.config, args.target)
    results = _load_json(args.results)
    if results is None or not cfg.baseline:
        raise RunError("need a results file and regression.baseline in the config")
    cfg.baseline.parent.mkdir(parents=True, exist_ok=True)
    cfg.baseline.write_text(json.dumps({k: v for k, v in results.items() if k != "raw"}, indent=2))
    log(f"baseline written to {cfg.baseline}")
    return 0


INIT_TEMPLATE = """# deadline-ci timing contracts — https://github.com/Gokuljawahar/deadline-ci
program: {program}

build:
  sources: [{sources}]
  includes: [.]
  output: {program}

run:
  args: [--duration-s, "10"]     # your program must run for a fixed time, then print its report
  repeat: 3

noise_probe:
  args: [--period-us, "{probe_us}", --loops, "1000"]

contracts:
{contracts}
diagnose:
  trace: on-failure              # on QNX: kernel-trace root cause of missed deadlines

regression:
  baseline: .deadline-ci/{program}.{{target}}.baseline.json
  tolerance: 25%

targets:
  qnx:
    host: {host}
    arch: {arch}
    remote_dir: /tmp/deadline-ci
  local:
    sudo: true
"""

INIT_SNIPPET = """
Next: instrument each periodic loop (C/C++, QNX or Linux):

    #include "deadline.h"            /* include first; deadline-ci adds its include/ dir */

    static dl_task {var};
    dl_task_init(&{var}, "{task}", {period_c}, 1 << 16);   /* at startup */

    /* inside the task's own thread: */
    dl_task_priority(&{var}, 50);     /* SCHED_FIFO + thread name for traces */
    dl_start(&{var});
    while (!stop && !dl_full(&{var})) {{
        dl_wait_next(&{var});         /* sleep until the next release */
        do_work();
        dl_mark_done(&{var});         /* records lateness, response time, misses */
    }}

    /* when the run ends (e.g. after --duration-s): */
    dl_report_json(stdout, tasks, ntasks, "{program}");

Then: deadline-ci run --update-baseline      # record a known-good baseline
      deadline-ci run                        # check every change against it
"""


def cmd_init(args) -> int:
    from .units import parse_duration
    out = Path(args.output)
    if out.exists() and not args.force:
        raise RunError(f"{out} already exists (use --force to overwrite)")
    tasks = args.task or ["control:10ms"]
    blocks, periods = [], []
    for spec in tasks:
        name, _, period = spec.partition(":")
        p_ns = parse_duration(period or "10ms")
        periods.append(p_ns)
        budget_us = int(p_ns * 0.9 / 1000)
        blocks.append(f"  {name}:\n    missed_deadlines: 0\n    max_response: {budget_us}us        # 90% of the {period or '10ms'} period\n")
    sources = ", ".join(args.source or ["main.c"])
    out.write_text(INIT_TEMPLATE.format(
        program=args.program, sources=sources, contracts="".join(blocks),
        probe_us=min(periods) // 1000, host=args.host, arch=args.arch))
    first = tasks[0].partition(":")[0]
    print(f"created {out}")
    print(INIT_SNIPPET.format(var=f"t_{first}".replace("-", "_"), task=first,
                              period_c=f"{periods[0] // 1000} * DL_US", program=args.program))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="deadline-ci", description="Unit tests for time on QNX 8.0.")
    ap.add_argument("--version", action="version", version=f"deadline-ci {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("-c", "--config", default="deadline.yaml", help="timing contracts file")
        p.add_argument("-t", "--target", default="qnx", help="target from the config (default: qnx; 'local' = this Linux host)")
        p.add_argument("--report", help="also write a markdown report to this path")

    r = sub.add_parser("run", help="build, run on the target, check contracts")
    common(r)
    r.add_argument("--host", help="override target SSH host, e.g. root@169.254.33.17")
    r.add_argument("--repeat", type=int, help="override number of runs")
    r.add_argument("--out", help="results JSON path")
    r.add_argument("--build-dir", default=".deadline-ci/build")
    r.add_argument("--build-only", action="store_true")
    r.add_argument("--no-probe", action="store_true", help="skip the environment noise probe")
    r.add_argument("--update-baseline", action="store_true", help="save these results as the new baseline")
    r.add_argument("--trace", action="store_true", help="always capture a QNX kernel trace and diagnose misses")
    r.add_argument("--no-trace", action="store_true", help="never capture a kernel trace")
    r.set_defaults(func=cmd_run)

    c = sub.add_parser("check", help="check an existing results file")
    common(c)
    c.add_argument("results")
    c.add_argument("--baseline")
    c.set_defaults(func=cmd_check)

    b = sub.add_parser("baseline", help="store a results file as the regression baseline")
    common(b)
    b.add_argument("results")
    b.set_defaults(func=cmd_baseline)

    i = sub.add_parser("init", help="create a starter deadline.yaml and show how to instrument a loop")
    i.add_argument("--program", default=Path.cwd().name.replace(" ", "-") or "app")
    i.add_argument("--source", action="append", help="C/C++ source file (repeatable)")
    i.add_argument("--task", action="append", help="NAME:PERIOD, e.g. control:5ms (repeatable)")
    i.add_argument("--host", default="root@169.254.33.17")
    i.add_argument("--arch", default="x86_64", choices=["x86_64", "aarch64le"])
    i.add_argument("-o", "--output", default="deadline.yaml")
    i.add_argument("--force", action="store_true")
    i.set_defaults(func=cmd_init)

    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except (RunError, ValueError, FileNotFoundError) as e:
        print(f"deadline-ci: error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
