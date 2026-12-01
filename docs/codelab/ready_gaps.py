#!/usr/bin/env python3
"""ready_gaps.py — from `traceprinter` output, find the longest times a thread was READY
(wanted the CPU) and who was RUNNING on that CPU instead.

    traceprinter -f trace.kev > trace.txt
    python3 ready_gaps.py trace.txt <pid> <tid>
"""
import re
import sys
from collections import Counter

EV = re.compile(r"^t:0x([0-9a-fA-F]+)\s+CPU:(\d+)\s+THREAD\s*:TH(\w+)\s+pid:(\d+) tid:(\d+)")
NAME = re.compile(r"^\s+(pid|tid|name):(.*)$")

text = open(sys.argv[1]).read().splitlines()
pid, tid = int(sys.argv[2]), int(sys.argv[3])
cps = float(next(l.split("::")[1] for l in text if "TRACE_CYCLES_PER_SEC" in l))

events, names, cur = [], {}, {}
for line in text:
    m = EV.match(line)
    if m:
        events.append((int(m[1], 16), int(m[2]), m[3], int(m[4]), int(m[5])))
        cur = {}
        continue
    n = NAME.match(line)
    if n:                                   # PROCTHREAD_NAME blocks: pid / tid / name
        cur[n[1]] = n[2].strip()
        if {"pid", "tid", "name"} <= cur.keys():
            names[(int(cur["pid"]), int(cur["tid"]))] = cur["name"]
events.sort()

# the CPU our thread runs on (pinned with a runmask in steal.c)
my_cpu = Counter(c for _, c, st, p, th in events if st == "RUNNING" and (p, th) == (pid, tid)).most_common(1)[0][0]
running = {}                                # CPU -> (thread, since)
gaps, wait = [], None                       # wait = (ready_at, Counter of who ran meanwhile)
for t, cpu, state, p, th in events:
    me = (p, th) == (pid, tid)
    if state == "RUNNING":
        prev = running.get(cpu)
        if wait is not None and cpu == my_cpu and prev:          # charge the previous runner
            wait[1][prev[0]] += t - max(prev[1], wait[0])
        running[cpu] = ((p, th), t)
        if me and wait is not None:
            gaps.append((t - wait[0], wait[1]))
            wait = None
    elif me and state == "READY" and wait is None:
        wait = (t, Counter())

gaps.sort(key=lambda g: -g[0])
print(f"{len(gaps)} times READY -> RUNNING for pid {pid} tid {tid} (CPU {my_cpu}); longest waits:")
for cycles, who in gaps[:5]:
    culprits = ", ".join(f"{names.get(w, f'pid {w[0]} tid {w[1]}')} {c / cps * 1e3:.2f} ms"
                         for w, c in who.most_common(3) if w != (pid, tid)) or "?"
    print(f"  {cycles / cps * 1e3:7.2f} ms ready but not running. CPU taken by: {culprits}")
