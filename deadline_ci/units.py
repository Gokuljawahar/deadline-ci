"""Duration and percentage parsing/formatting for timing contracts."""
from __future__ import annotations

import re

_UNITS = {"ns": 1, "us": 1_000, "µs": 1_000, "ms": 1_000_000, "s": 1_000_000_000}
_DURATION = re.compile(r"^\s*([0-9]*\.?[0-9]+)\s*(ns|us|µs|ms|s)\s*$")


def parse_duration(value) -> int:
    """'1.5ms' -> 1500000 (nanoseconds). Bare numbers are rejected to avoid unit mistakes."""
    if isinstance(value, bool):
        raise ValueError(f"not a duration: {value!r}")
    m = _DURATION.match(str(value))
    if not m:
        raise ValueError(f"not a duration: {value!r} (use a unit, e.g. 500us, 2ms, 1s)")
    return int(round(float(m.group(1)) * _UNITS[m.group(2)]))


def parse_percent(value) -> float:
    """'25%' -> 0.25; 0.25 -> 0.25"""
    s = str(value).strip()
    if s.endswith("%"):
        return float(s[:-1]) / 100.0
    return float(s)


def fmt_ns(ns: float | int | None) -> str:
    if ns is None:
        return "–"
    ns = float(ns)
    if abs(ns) >= 1_000_000_000:
        return f"{ns / 1e9:.2f} s"
    if abs(ns) >= 1_000_000:
        return f"{ns / 1e6:.2f} ms"
    if abs(ns) >= 1_000:
        return f"{ns / 1e3:.0f} µs"
    return f"{ns:.0f} ns"
