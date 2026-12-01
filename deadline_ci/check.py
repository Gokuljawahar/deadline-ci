"""Evaluating timing contracts and regressions against measured results."""
from __future__ import annotations

from dataclasses import dataclass, field

from .config import Config, Rule
from .results import value_at
from .units import fmt_ns


@dataclass
class Item:
    rule: Rule
    measured: float | None
    status: str                      # "pass" | "fail" | "missing"
    baseline: float | None = None
    threshold: float | None = None   # regression threshold
    regressed: bool = False

    def fmt(self, v):
        if v is None:
            return "–"
        return fmt_ns(v) if self.rule.kind == "duration" else str(int(v))


@dataclass
class Outcome:
    items: list
    hints: list = field(default_factory=list)
    results: dict | None = None

    @property
    def failed(self) -> list:
        return [i for i in self.items if i.status != "pass" or i.regressed]

    @property
    def passed(self) -> bool:
        return not self.failed


def _check_limit(rule: Rule, v) -> str:
    if v is None:
        return "missing"
    if rule.kind == "min_samples":
        return "pass" if v >= rule.limit else "fail"
    return "pass" if v <= rule.limit else "fail"


def evaluate(cfg: Config, results: dict, baseline: dict | None = None) -> Outcome:
    tasks = results["tasks"]
    noise = results.get("noise") or {}
    spread = noise.get("spread_ns", 0) or 0
    items = []

    for rule in cfg.rules:
        tr = tasks.get(rule.task)
        measured = value_at(tr, rule.path) if tr else None
        item = Item(rule, measured, _check_limit(rule, measured))

        # Regressions are tracked on the distribution (p50..p999) and counters. The single
        # worst sample ("max") is too noisy to compare run-to-run; absolute limits cover it.
        tracks_regression = rule.kind == "counter" or (rule.kind == "duration" and rule.path[1] != "max")
        if baseline and tr and tracks_regression:
            btr = baseline.get("tasks", {}).get(rule.task)
            if btr:
                if rule.kind == "duration":
                    base = value_at(btr, rule.path, median=True)
                    cur = value_at(tr, rule.path, median=True)
                    if base is not None and cur is not None:
                        item.baseline = base
                        item.threshold = base * (1 + cfg.tolerance) + spread
                        item.regressed = cur > item.threshold
                else:
                    base = value_at(btr, rule.path)
                    if base is not None and measured is not None:
                        item.baseline = base
                        item.threshold = base
                        item.regressed = measured > base
        items.append(item)

    return Outcome(items, _hints(cfg, results, items), results)


def _hints(cfg: Config, results: dict, items: list) -> list:
    hints = []
    tasks = results["tasks"]
    noise = results.get("noise") or {}

    for d in results.get("diagnosis") or []:
        if d.get("culprits"):
            c = d["culprits"][0]
            prio = f" (priority {c['priority']})" if c.get("priority") is not None else ""
            hints.append(
                f"Kernel trace evidence: while `{d['task']}` was ready to run, `{c['label']}`{prio} held "
                f"CPU {d.get('cpu', '?')} for ≈{fmt_ns(c['ns'] / max(c['misses'], 1))} per miss "
                f"({fmt_ns(c['ns'])} in total), in {c['misses']} of {d['misses_analyzed']} analysed missed deadlines.")

    for name, t in tasks.items():
        if not t.get("priority_applied", True):
            hints.append(f"Real-time priority for `{name}` was not applied — run the test as root, "
                         f"otherwise the scheduler ignores priorities and results are meaningless.")

    failing = {i.rule.task for i in items if i.status == "fail" or i.regressed}
    for name in sorted(failing):
        t = tasks.get(name)
        if not t:
            continue
        for other, o in tasks.items():
            if other != name and (o.get("priority") or 0) >= (t.get("priority") or 0):
                hints.append(
                    f"`{other}` runs at priority {o.get('priority')}, ≥ `{name}`'s {t.get('priority')}. "
                    f"On a shared CPU it can preempt `{name}` for up to its full response time "
                    f"({fmt_ns(o['response_ns']['max'])}). Is that intended?")

    if noise:
        for i in items:
            agg = i.rule.path[1] if len(i.rule.path) > 1 else None
            probe_v = noise.get(f"{agg}_ns") if agg in ("p50", "p99", "max") else None
            if i.status == "fail" and i.rule.kind == "duration" and i.rule.path[0] == "lateness_ns" \
                    and probe_v is not None and probe_v > i.rule.limit \
                    and (i.measured or 0) <= 2 * probe_v:  # far above the noise = the code, not the machine
                hints.append(
                    f"The environment alone (noise probe {agg} {fmt_ns(probe_v)}) exceeds the "
                    f"`{i.rule.key}` limit for `{i.rule.task}` — the machine may be the cause, not the code.")

    tick = (results.get("platform") or {}).get("tick_ns") or 0
    if tick:
        hints.append(f"Clock tick is {fmt_ns(tick)}: timer wake-ups are quantised to it, so ~1 tick of "
                     f"lateness is expected and is not jitter.")
    return list(dict.fromkeys(hints))
