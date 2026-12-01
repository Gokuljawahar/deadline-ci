"""Root-cause analysis of missed deadlines from a QNX kernel trace.

Input:  the text output of `traceprinter -f trace.kev` (QNX SDP 8.0, instrumented kernel
        procnto-*-instr, captured with `tracelogger`), plus the program's deadline-ci JSON.
Output: for every missed deadline, what the task's thread was doing between its scheduled
        release and its completion — and, while it was READY (wanted the CPU but didn't get
        it), which thread was RUNNING on its CPU instead.

Timestamps: the trace's `t:` values are ClockCycles() ticks (TRACE_CYCLES_PER_SEC in the
header); deadline.h stamps each missed deadline with ClockCycles() on QNX, so both line up.
"""
from __future__ import annotations

import bisect
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

_EVENT = re.compile(r"^t:0x([0-9a-fA-F]+)\s+CPU:(\d+)\s+(\S+)\s*:(\S+)\s*(.*)$")
_ATTR_LINE = re.compile(r"^\s+(\w+):(.*)$")
_KV = re.compile(r"(\w+):(\S+)")
_HEADER = re.compile(r"^\s*(TRACE_\w+)::\s*(.*)$")

# THREAD-class events that are not state changes.
_NOT_STATES = {"THCREATE"}


@dataclass
class ThreadEvent:
    t: int
    cpu: int
    pid: int
    tid: int
    state: str  # e.g. RUNNING, READY, NANOSLEEP, REPLY, SEND, RECEIVE, MUTEX, INTR, DESTROY ...


@dataclass
class Trace:
    cycles_per_sec: float = 0.0
    header: dict = field(default_factory=dict)
    events: list = field(default_factory=list)          # ThreadEvent, sorted by t
    proc_names: dict = field(default_factory=dict)      # pid -> name
    thread_names: dict = field(default_factory=dict)    # (pid, tid) -> name

    @property
    def start(self) -> int:
        return self.events[0].t if self.events else 0

    @property
    def end(self) -> int:
        return self.events[-1].t if self.events else 0

    def ns(self, cycles: float) -> float:
        return cycles * 1e9 / self.cycles_per_sec if self.cycles_per_sec else 0.0

    def cycles(self, ns: float) -> float:
        return ns * self.cycles_per_sec / 1e9


def parse(text: str) -> Trace:
    """Parse traceprinter output."""
    tr = Trace()
    pending = None  # (cls, name, attrs) of a multi-line event being collected

    def flush():
        if pending is None:
            return
        cls, name, attrs = pending
        if cls == "PROCESS" and name.startswith("PROCCREATE") and "pid" in attrs and "name" in attrs:
            tr.proc_names[int(attrs["pid"])] = attrs["name"].strip()
        elif cls == "PROCESS" and name.startswith("PROCTHREAD_NAME") and {"pid", "tid", "name"} <= attrs.keys():
            tr.thread_names[(int(attrs["pid"]), int(attrs["tid"]))] = attrs["name"].strip()

    for line in text.splitlines():
        m = _EVENT.match(line)
        if m:
            flush()
            pending = None
            t, cpu, cls, name, rest = int(m.group(1), 16), int(m.group(2)), m.group(3), m.group(4), m.group(5)
            attrs = dict(_KV.findall(rest))
            if cls == "THREAD" and name.startswith("TH") and name not in _NOT_STATES \
                    and "pid" in attrs and "tid" in attrs:
                tr.events.append(ThreadEvent(t, cpu, int(attrs["pid"]), int(attrs["tid"]), name[2:]))
            elif cls == "PROCESS":
                pending = (cls, name, attrs)
            continue
        a = _ATTR_LINE.match(line)
        if a and pending is not None:
            pending[2][a.group(1)] = a.group(2).strip()
            continue
        h = _HEADER.match(line)
        if h:
            tr.header[h.group(1)] = h.group(2).strip()
    flush()

    tr.cycles_per_sec = float(tr.header.get("TRACE_CYCLES_PER_SEC", 0) or 0)
    tr.events.sort(key=lambda e: e.t)  # per-CPU buffers are interleaved in the file
    return tr


class _Timeline:
    """Who was RUNNING on each CPU, as step functions over time."""

    def __init__(self, trace: Trace):
        self.times = defaultdict(list)
        self.who = defaultdict(list)
        for e in trace.events:
            if e.state == "RUNNING":
                self.times[e.cpu].append(e.t)
                self.who[e.cpu].append((e.pid, e.tid))

    def segments(self, cpu: int, a: int, b: int) -> list:
        """[(start, end, (pid, tid))] of who ran on `cpu`, clipped to [a, b)."""
        times, who = self.times.get(cpu, []), self.who.get(cpu, [])
        out = []
        if not times or b <= a:
            return out
        i = max(bisect.bisect_right(times, a) - 1, 0)
        while i < len(times) and times[i] < b:
            s, e = max(times[i], a), min(times[i + 1] if i + 1 < len(times) else b, b)
            if e > s:
                out.append((s, e, who[i]))
            i += 1
        return out

    def overlap(self, cpu: int, a: int, b: int) -> dict:
        """Cycles each thread spent RUNNING on `cpu` within [a, b)."""
        out = Counter()
        times, who = self.times.get(cpu, []), self.who.get(cpu, [])
        if not times or b <= a:
            return out
        i = max(bisect.bisect_right(times, a) - 1, 0)
        while i < len(times) and times[i] < b:
            seg_start = max(times[i], a)
            seg_end = min(times[i + 1] if i + 1 < len(times) else b, b)
            if seg_end > seg_start and times[i] <= b:
                out[who[i]] += seg_end - seg_start
            i += 1
        return out


def _state_segments(events: list, a: int, b: int):
    """[(start, end, state)] for one thread's events within [a, b)."""
    ts = [e.t for e in events]
    i = bisect.bisect_right(ts, a) - 1
    state = events[i].state if i >= 0 else "UNKNOWN"
    cur, j = a, i + 1
    segs = []
    while j < len(events) and events[j].t < b:
        if events[j].t > cur:
            segs.append((cur, events[j].t, state))
        cur, state = events[j].t, events[j].state
        j += 1
    if b > cur:
        segs.append((cur, b, state))
    return segs


def analyze(trace: Trace, run: dict, max_examples: int = 3) -> list:
    """Attribute each recorded missed deadline in `run` (deadline-ci JSON) to trace evidence."""
    app_pid = run.get("pid")
    program = run.get("program", "app")
    own_names = {t["tid"]: t["name"] for t in run.get("threads", [])}
    task_prio = {(t.get("pid"), t.get("tid")): t.get("priority") for t in run.get("tasks", [])}
    timeline = _Timeline(trace)
    by_thread = defaultdict(list)
    for e in trace.events:
        by_thread[(e.pid, e.tid)].append(e)

    def label(pid: int, tid: int) -> str:
        if pid == app_pid and tid in own_names:
            name, proc = own_names[tid], program
        else:
            name = trace.thread_names.get((pid, tid))
            proc = os.path.basename(trace.proc_names.get(pid, "")) or f"pid {pid}"
        if pid == 1 and name and name.startswith("idle"):
            return "idle"
        if pid == 1:
            proc = "kernel"
        return f"{name} ({proc})" if name else f"{proc} tid {tid}"

    diagnoses = []
    for task in run.get("tasks", []):
        recs = [r for r in task.get("miss_records", []) if r.get("wake_cc")]
        if not recs:
            continue
        key = (task.get("pid", app_pid), task.get("tid"))
        evs = by_thread.get(key, [])
        diag = {"task": task["name"], "misses_recorded": len(task.get("miss_records", [])),
                "misses_analyzed": 0, "culprits": [], "breakdown_ns": {}, "examples": [], "notes": []}
        if not evs:
            diag["notes"].append(f"thread {key[1]} of `{task['name']}` not found in the trace "
                                 f"(was the trace running while the program ran?)")
            diagnoses.append(diag)
            continue
        cpus = Counter(e.cpu for e in evs if e.state == "RUNNING")
        cpu = cpus.most_common(1)[0][0] if cpus else evs[0].cpu
        diag["cpu"] = cpu

        culprit_cycles, culprit_misses = Counter(), Counter()
        breakdown = Counter()
        examples = []
        outside = 0
        for r in recs:
            release = r["wake_cc"] - trace.cycles(r["lateness_ns"])
            done = r["done_cc"]
            if done <= release or release < trace.start or done > trace.end:
                outside += 1
                continue
            parts = Counter()
            for a, b, state in _state_segments(evs, int(release), int(done)):
                if state == "READY":
                    for who, cyc in timeline.overlap(cpu, a, b).items():
                        if who == key:
                            continue
                        parts[("preempted", who)] += cyc
                    breakdown["ready (waiting for the CPU)"] += b - a
                elif state == "RUNNING":
                    breakdown["running"] += b - a
                else:
                    breakdown[f"blocked: {state}"] += b - a
            for (_, who), cyc in parts.items():
                culprit_cycles[who] += cyc
                culprit_misses[who] += 1
            diag["misses_analyzed"] += 1
            stolen = sum(parts.values())
            examples.append((stolen, r, parts, release))

        if outside:
            diag["notes"].append(f"{outside} missed deadline(s) fell outside the trace window")
        diag["breakdown_ns"] = {k: round(trace.ns(v)) for k, v in breakdown.most_common()}
        diag["culprits"] = [
            {"label": label(*who), "pid": who[0], "tid": who[1], "priority": task_prio.get(who),
             "ns": round(trace.ns(cyc)), "misses": culprit_misses[who]}
            for who, cyc in culprit_cycles.most_common(8)
        ]
        examples.sort(key=lambda x: -x[0])
        for n_ex, (stolen, r, parts, release) in enumerate(examples[:max_examples]):
            tl = None
            if n_ex == 0:  # the worst miss gets a full timeline for the report / SVG
                period_c = trace.cycles(task["period_ns"])
                lo = release - 0.15 * period_c
                hi = max(r["done_cc"], release + period_c) + 0.15 * period_c
                rel = lambda c: round(trace.ns(c - release))
                cpu_segs = []
                for a, b, who in timeline.segments(cpu, int(lo), int(hi)):
                    kind = "self" if who == key else ("idle" if label(*who) == "idle" else "other")
                    cpu_segs.append([rel(a), rel(b), task["name"] if who == key else label(*who), kind])
                tl = {
                    "cpu": cpu,
                    "window_ns": [rel(lo), rel(hi)],
                    "period_ns": task["period_ns"],
                    "response_ns": r["response_ns"],
                    "done_ns": rel(r["done_cc"]),  # from the job's original release
                    "lateness_ns": r["lateness_ns"],
                    "cpu_segments": cpu_segs,
                    "state_segments": [[rel(a), rel(b), st] for a, b, st in _state_segments(evs, int(lo), int(hi))],
                }
            diag["examples"].append({
                "cycle": r["cycle"],
                "at_s": round(trace.ns(release - trace.start) / 1e9, 4),
                "lateness_ns": r["lateness_ns"],
                "response_ns": r["response_ns"],
                "finished_ns": round(trace.ns(r["done_cc"] - release)),
                "skipped": r.get("skipped", 0),
                "preempted_by": [{"label": label(*who), "ns": round(trace.ns(c))}
                                 for (_, who), c in parts.most_common(3)],
                **({"timeline": tl} if tl else {}),
            })
        diagnoses.append(diag)
    return diagnoses
