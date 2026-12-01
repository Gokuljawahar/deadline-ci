"""Human-readable reports: terminal text and GitHub-flavoured markdown."""
from __future__ import annotations

from .check import Outcome
from .config import Config
from .units import fmt_ns
from .visual import ascii_timeline


def _status(i) -> str:
    if i.status == "missing":
        return "⚠️ missing"
    if i.status == "fail":
        return "❌ fail"
    if i.regressed:
        return "📉 regressed"
    return "✅ pass"


def _platform_line(results: dict) -> str:
    p = results.get("platform") or {}
    bits = [f"{p.get('os', '?')} {p.get('release', '')}".strip(), p.get("machine", "")]
    if p.get("tick_ns"):
        bits.append(f"tick {fmt_ns(p['tick_ns'])}")
    return " · ".join(b for b in bits if b)


def markdown(cfg: Config, out: Outcome) -> str:
    r = out.results or {}
    head = "✅ **All timing contracts met**" if out.passed else f"❌ **{len(out.failed)} timing check(s) failed**"
    lines = [
        f"## ⏱️ deadline-ci — `{cfg.program}` on `{cfg.target_name}`",
        "",
        head,
        "",
        f"**Platform:** {_platform_line(r)} · **runs:** {r.get('runs', 1)} (judged on the worst run)",
    ]
    n = r.get("noise")
    if n:
        lines.append(f"**Environment noise (probe):** p50 {fmt_ns(n['p50_ns'])} · p99 {fmt_ns(n['p99_ns'])} "
                     f"· max {fmt_ns(n['max_ns'])} · spread {fmt_ns(n['spread_ns'])}")
    lines += ["", "| Task | Contract | Limit | Measured (worst) | Baseline (median) | Status |",
              "|---|---|---|---|---|---|"]
    for i in out.items:
        lim = ("≥ " if i.rule.kind == "min_samples" else "≤ ") + i.fmt(i.rule.limit)
        base = i.fmt(i.baseline) if i.baseline is not None else "–"
        lines.append(f"| `{i.rule.task}` | {i.rule.describe()} | {lim} | {i.fmt(i.measured)} | {base} | {_status(i)} |")

    lines += ["", "<details><summary>Per-task detail</summary>", "",
              "| Task | Prio | Period | Samples | Missed | Lateness p50 / p99 / max | Response p50 / p99 / max |",
              "|---|---|---|---|---|---|---|"]
    for name, t in (r.get("tasks") or {}).items():
        la, re_ = t["lateness_ns"], t["response_ns"]
        lines.append(
            f"| `{name}` | {t.get('priority')} | {fmt_ns(t.get('period_ns'))} | {t.get('samples')} | "
            f"{t.get('missed_deadlines')} | {fmt_ns(la['p50'])} / {fmt_ns(la['p99'])} / {fmt_ns(la['max'])} | "
            f"{fmt_ns(re_['p50'])} / {fmt_ns(re_['p99'])} / {fmt_ns(re_['max'])} |")
    lines += ["", "</details>"]
    lines += _diagnosis_md(r)
    if out.hints:
        lines += ["", "### 💡 Hints"] + [f"- {h}" for h in out.hints]
    return "\n".join(lines) + "\n"


def _diagnosis_md(r: dict) -> list:
    diags = [d for d in (r.get("diagnosis") or []) if d.get("misses_analyzed") or d.get("notes")]
    if not diags and not r.get("diagnosis_note"):
        return []
    lines = ["", "### 🔎 Who stole the deadline? — QNX kernel trace"]
    if r.get("diagnosis_note"):
        lines.append(f"_{r['diagnosis_note']}_")
    for d in diags:
        n = d.get("misses_analyzed", 0)
        lines += ["", f"**`{d['task']}`** on CPU {d.get('cpu', '?')} — {n} missed deadline(s) analysed from the trace."]
        if d.get("culprits"):
            lines += ["", f"| Ran on `{d['task']}`'s CPU while it was ready | Priority | CPU time taken | Per miss | In misses |",
                      "|---|---|---|---|---|"]
            for c in d["culprits"]:
                prio = c["priority"] if c.get("priority") is not None else "–"
                per = fmt_ns(c["ns"] / c["misses"]) if c.get("misses") else "–"
                lines.append(f"| `{c['label']}` | {prio} | {fmt_ns(c['ns'])} | {per} | {c['misses']}/{n} |")
        if d.get("breakdown_ns") and n:
            parts = " · ".join(f"{k} {fmt_ns(v / n)}" for k, v in d["breakdown_ns"].items())
            lines += ["", f"Average late job, from release to completion: {parts}"]
        for e in d.get("examples", [])[:2]:
            who = ", ".join(f"`{p['label']}` {fmt_ns(p['ns'])}" for p in e["preempted_by"]) or "nobody (see breakdown)"
            fin = e.get("finished_ns", e["response_ns"])
            lines.append(f"- Job #{e['cycle']} at {e['at_s']:.3f} s into the trace: woke {fmt_ns(e['lateness_ns'])} late, "
                         f"finished {fmt_ns(fin)} after its release — preempted by {who}.")
        tl = next((e["timeline"] for e in d.get("examples", []) if e.get("timeline")), None)
        if tl:
            lines += ["", f"Worst miss, as the kernel saw it (CPU {tl['cpu']}):", "", "```",
                      ascii_timeline(tl, d["task"]), "```"]
        for note in d.get("notes", []):
            lines.append(f"- _{note}_")
    return lines


def text(cfg: Config, out: Outcome) -> str:
    r = out.results or {}
    rows = [f"deadline-ci: {cfg.program} on {cfg.target_name} — {_platform_line(r)}"]
    n = r.get("noise")
    if n:
        rows.append(f"  noise probe: p50 {fmt_ns(n['p50_ns'])}, p99 {fmt_ns(n['p99_ns'])}, max {fmt_ns(n['max_ns'])}")
    for i in out.items:
        lim = (">= " if i.rule.kind == "min_samples" else "<= ") + i.fmt(i.rule.limit)
        extra = f" (baseline {i.fmt(i.baseline)}, threshold {i.fmt(i.threshold)})" if i.baseline is not None else ""
        rows.append(f"  {_status(i):14} {i.rule.task:>14} {i.rule.key:<18} {i.fmt(i.measured):>10}  limit {lim}{extra}")
    for d in r.get("diagnosis") or []:
        n = d.get("misses_analyzed", 0)
        rows.append(f"  who stole the deadline? {d['task']} (CPU {d.get('cpu', '?')}), {n} misses analysed from the kernel trace:")
        for c in d.get("culprits", [])[:5]:
            prio = f"prio {c['priority']}" if c.get("priority") is not None else "prio ?"
            per = fmt_ns(c["ns"] / c["misses"]) if c.get("misses") else "–"
            rows.append(f"    {fmt_ns(c['ns']):>10}  ≈{per:>9} per miss  {c['label']}  ({prio}, in {c['misses']}/{n} misses)")
        tl = next((e["timeline"] for e in d.get("examples", []) if e.get("timeline")), None)
        if tl:
            rows.append("")
            rows += ["    " + l for l in ascii_timeline(tl, d["task"]).splitlines()]
            rows.append("")
        for note in d.get("notes", []):
            rows.append(f"    note: {note}")
    if r.get("diagnosis_note"):
        rows.append(f"  trace: {r['diagnosis_note']}")
    for h in out.hints:
        rows.append(f"  hint: {h.replace('`', '')}")
    rows.append("PASS" if out.passed else "FAIL")
    return "\n".join(rows)
