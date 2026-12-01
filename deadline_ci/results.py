"""Combining repeated runs into one result document."""
from __future__ import annotations

import statistics

from .config import AGGS, COUNTERS

SCHEMA = "deadline-ci/results-1"


def _series(task: dict, key: str, agg: str) -> int:
    return int(task.get(key, {}).get(agg, 0))


def aggregate(runs: list[dict], probe: dict | None = None, meta: dict | None = None) -> dict:
    """Judge on the worst run (conservative), compare regressions on the median run (stable)."""
    if not runs:
        raise ValueError("no runs to aggregate")
    names = [t["name"] for t in runs[0]["tasks"]]
    tasks = {}
    for name in names:
        per_run = [next(t for t in r["tasks"] if t["name"] == name) for r in runs]
        first = per_run[0]
        entry = {
            "priority": first.get("priority"),
            "period_ns": first.get("period_ns"),
            "priority_applied": all(t.get("priority_applied", False) for t in per_run),
            "samples": min(int(t.get("samples", 0)) for t in per_run),
            "median": {},
        }
        for c in COUNTERS:
            entry[c] = max(int(t.get(c, 0)) for t in per_run)
        for key in ("lateness_ns", "response_ns"):
            entry[key] = {a: max(_series(t, key, a) for t in per_run) for a in AGGS}
            entry["median"][key] = {a: int(statistics.median(_series(t, key, a) for t in per_run)) for a in AGGS}
        tasks[name] = entry

    noise = None
    if probe:
        p = probe["tasks"][0]["lateness_ns"]
        noise = {
            "p50_ns": p["p50"],
            "p99_ns": p["p99"],
            "max_ns": p["max"],
            "spread_ns": max(0, p["p99"] - p["p50"]),
            "priority_applied": probe["tasks"][0].get("priority_applied", False),
        }

    return {
        "schema": SCHEMA,
        "program": runs[0].get("program"),
        "platform": runs[0].get("platform", {}),
        "runs": len(runs),
        "noise": noise,
        "tasks": tasks,
        "meta": meta or {},
        "raw": {"runs": runs, "probe": probe},
    }


def value_at(task_result: dict, path: tuple, median: bool = False):
    node = task_result["median"] if median and len(path) > 1 else task_result
    for p in path:
        if not isinstance(node, dict) or p not in node:
            return None
        node = node[p]
    return node
