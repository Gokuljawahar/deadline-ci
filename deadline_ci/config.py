"""Loading deadline.yaml and turning contracts into checkable rules."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .units import parse_duration, parse_percent

AGGS = ("min", "mean", "p50", "p90", "p99", "p999", "max")
SERIES = ("lateness", "response")
COUNTERS = ("missed_deadlines", "skipped_releases")


@dataclass
class Rule:
    task: str
    key: str          # as written in the contract, e.g. "p99_lateness"
    limit: int        # ns for durations, count for counters
    kind: str         # "duration" | "counter" | "min_samples"
    path: tuple       # where to read the value in a task result

    def describe(self) -> str:
        return self.key.replace("_", " ")


def parse_rule(task: str, key: str, value) -> Rule:
    if key in COUNTERS:
        return Rule(task, key, int(value), "counter", (key,))
    if key == "min_samples":
        return Rule(task, key, int(value), "min_samples", ("samples",))
    agg, _, series = key.partition("_")
    if agg in AGGS and series in SERIES:
        return Rule(task, key, parse_duration(value), "duration", (f"{series}_ns", agg))
    raise ValueError(
        f"unknown contract '{key}' for task '{task}'. Use e.g. p99_lateness, max_response, "
        f"missed_deadlines, min_samples (aggregates: {', '.join(AGGS)}; series: lateness, response)"
    )


@dataclass
class Config:
    path: Path
    program: str
    sources: list
    includes: list
    output: str
    run_args: list
    repeat: int
    probe_args: list | None
    rules: list
    baseline: Path | None
    tolerance: float
    target_name: str
    target: dict = field(default_factory=dict)
    trace_mode: str = "on-failure"   # on-failure | always | never
    trace_seconds: int | None = None

    @property
    def base_dir(self) -> Path:
        return self.path.parent


def load(path: str | Path, target: str = "qnx") -> Config:
    path = Path(path).resolve()
    raw = yaml.safe_load(path.read_text()) or {}
    base = path.parent

    targets = raw.get("targets") or {}
    tgt = copy.deepcopy(targets.get(target) or {})
    if target not in targets and target != "local":
        raise ValueError(f"target '{target}' not defined in {path.name} (have: {', '.join(targets) or 'none'})")

    contracts = copy.deepcopy(raw.get("contracts") or {})
    for task, overrides in (tgt.pop("contracts", None) or {}).items():
        contracts.setdefault(task, {}).update(overrides or {})
    rules = [parse_rule(task, k, v) for task, items in contracts.items() for k, v in (items or {}).items()]

    build = raw.get("build") or {}
    run = raw.get("run") or {}
    probe = raw.get("noise_probe", {"args": []})
    reg = raw.get("regression") or {}
    diag = raw.get("diagnose") or {}

    return Config(
        path=path,
        program=raw.get("program", path.stem),
        sources=[str((base / s).resolve()) for s in build.get("sources", [])],
        includes=[str((base / i).resolve()) for i in build.get("includes", [])],
        output=build.get("output", raw.get("program", "app")),
        run_args=[str(a) for a in run.get("args", [])],
        repeat=int(run.get("repeat", 1)),
        probe_args=None if probe is False or probe is None else [str(a) for a in probe.get("args", [])],
        rules=rules,
        baseline=(base / str(reg["baseline"]).replace("{target}", target)) if reg.get("baseline") else None,
        tolerance=parse_percent(reg.get("tolerance", "20%")),
        target_name=target,
        target=tgt,
        trace_mode=str(diag.get("trace", "on-failure")),
        trace_seconds=int(diag["trace_seconds"]) if diag.get("trace_seconds") else None,
    )
