"""Human-readable reports: terminal text and GitHub-flavoured markdown."""
from __future__ import annotations

from .check import Outcome
from .config import Config
from .units import fmt_ns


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
    if out.hints:
        lines += ["", "### 💡 Hints"] + [f"- {h}" for h in out.hints]
    return "\n".join(lines) + "\n"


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
    for h in out.hints:
        rows.append(f"  hint: {h.replace('`', '')}")
    rows.append("PASS" if out.passed else "FAIL")
    return "\n".join(rows)
