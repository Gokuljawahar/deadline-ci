"""Trace analysis tests, using the exact text format of QNX 8.0 `traceprinter` output."""
import unittest

from deadline_ci.trace import analyze, parse

CPS = 2_000_000_000  # 2 GHz: 2 cycles per ns
MS = CPS // 1000


def ev(t, cpu, cls, name, rest=""):
    return f"t:0x{t:x} CPU:{cpu:02d} {cls:<16}:{name:<19}{rest}"


def build_trace():
    base = 0x58DAB64B2A4
    L = [
        "TRACEPRINTER version 1.02",
        "TRACEPARSER LIBRARY version 1.02",
        " -- HEADER FILE INFORMATION -- ",
        f"  TRACE_CYCLES_PER_SEC:: {CPS}",
        "         TRACE_CPU_NUM:: 2",
        "         TRACE_SYSNAME:: QNX",
        "     TRACE_SYS_RELEASE:: 8.0.0",
        " -- KERNEL EVENTS -- ",
        ev(base, 0, "CONTROL", "TIME", "msb:0x0000058d lsb(offset):0xab64b2a4"),
        ev(base, 0, "CONTROL", "BUFFER", "sequence = 1, num_events = 1011"),
        "",
        ev(base, 0, "THREAD", "THRUNNING", "pid:1 tid:1 "),
        ev(base + 1, 1, "PROCESS", "PROCCREATE_NAME", ""),
        "                      ppid:1",
        "                       pid:1",
        "                      name:/proc/boot/procnto-smp-instr",
        ev(base + 2, 1, "PROCESS", "PROCTHREAD_NAME", ""),
        "                       pid:1",
        "                       tid:1",
        "                      name:idle_cpu_0",
        ev(base + 3, 1, "PROCESS", "PROCCREATE_NAME", ""),
        "                      ppid:57351",
        "                       pid:5000",
        "                      name:/tmp/deadline-ci/brake_controller",
        ev(base + 4, 1, "PROCESS", "PROCCREATE_NAME", ""),
        "                      ppid:1",
        "                       pid:131081",
        "                      name:system/bin/random",
        ev(base + 5, 1, "PROCESS", "PROCTHREAD_NAME", ""),
        "                       pid:131081",
        "                       tid:2",
        "                      name:Entropy Collection Thread",
    ]
    t0 = base + 1 * MS
    rel = t0 + 2 * MS  # scheduled release of the missed job
    L += [
        # controller (5000/2) sleeping; logger (5000/3) starts an 8 ms burst on CPU 0
        ev(t0, 0, "THREAD", "THNANOSLEEP", "pid:5000 tid:2 "),
        ev(t0 + 1 * MS, 0, "THREAD", "THRUNNING", "pid:5000 tid:3 "),
        # release: timer (on CPU 1) makes the controller READY, but the logger keeps CPU 0
        ev(rel, 1, "THREAD", "THREADY", "pid:5000 tid:2 "),
        # a random system thread briefly gets CPU 0 too
        ev(rel + 3 * MS, 0, "THREAD", "THRUNNING", "pid:131081 tid:2 "),
        ev(rel + 3 * MS + MS // 2, 0, "THREAD", "THRUNNING", "pid:5000 tid:3 "),
        # logger finishes 7 ms after release; controller finally runs
        ev(rel + 7 * MS, 0, "THREAD", "THRUNNING", "pid:5000 tid:2 "),
        ev(rel + 7 * MS + MS // 10, 0, "THREAD", "THREPLY", "pid:5000 tid:2 "),
        ev(rel + 7 * MS + MS // 5, 0, "THREAD", "THRUNNING", "pid:5000 tid:2 "),
        ev(rel + 8 * MS, 0, "THREAD", "THNANOSLEEP", "pid:5000 tid:2 "),
        ev(rel + 8 * MS, 0, "THREAD", "THRUNNING", "pid:1 tid:1 "),
        ev(rel + 20 * MS, 0, "THREAD", "THRUNNING", "pid:1 tid:1 "),
    ]
    return "\n".join(L) + "\n", rel


def run_json(rel):
    wake = rel + 7 * MS
    return {
        "schema": "deadline-ci/1", "program": "brake-controller", "pid": 5000,
        "threads": [{"tid": 1, "name": "main"}, {"tid": 2, "name": "controller"}, {"tid": 3, "name": "logger"}],
        "tasks": [
            {"name": "controller", "pid": 5000, "tid": 2, "priority": 50, "period_ns": 5_000_000,
             "miss_records": [{"cycle": 7, "wake_cc": wake, "done_cc": rel + 8 * MS,
                               "lateness_ns": 7_000_000, "response_ns": 8_000_000, "skipped": 1}]},
            {"name": "logger", "pid": 5000, "tid": 3, "priority": 60, "period_ns": 50_000_000, "miss_records": []},
        ],
    }


class TraceTests(unittest.TestCase):
    def setUp(self):
        text, self.rel = build_trace()
        self.trace = parse(text)

    def test_parse(self):
        self.assertEqual(self.trace.cycles_per_sec, CPS)
        self.assertEqual(self.trace.proc_names[5000], "/tmp/deadline-ci/brake_controller")
        self.assertEqual(self.trace.thread_names[(131081, 2)], "Entropy Collection Thread")
        self.assertTrue(all(a.t <= b.t for a, b in zip(self.trace.events, self.trace.events[1:])))

    def test_who_stole_the_deadline(self):
        (d,) = analyze(self.trace, run_json(self.rel))
        self.assertEqual(d["task"], "controller")
        self.assertEqual(d["misses_analyzed"], 1)
        top = d["culprits"][0]
        self.assertEqual(top["label"], "logger (brake-controller)")
        self.assertEqual(top["priority"], 60)
        self.assertAlmostEqual(top["ns"], 6_500_000, delta=1000)  # 7 ms ready minus 0.5 ms of `random`
        second = d["culprits"][1]
        self.assertEqual(second["label"], "Entropy Collection Thread (random)")
        self.assertAlmostEqual(second["ns"], 500_000, delta=1000)
        self.assertAlmostEqual(d["breakdown_ns"]["ready (waiting for the CPU)"], 7_000_000, delta=1000)
        self.assertIn("blocked: REPLY", d["breakdown_ns"])
        self.assertEqual(d["examples"][0]["preempted_by"][0]["label"], "logger (brake-controller)")

    def test_missing_thread_is_reported_not_crashed(self):
        run = run_json(self.rel)
        run["tasks"][0]["tid"] = 99
        (d,) = analyze(self.trace, run)
        self.assertEqual(d["misses_analyzed"], 0)
        self.assertTrue(d["notes"])


class TimelineTests(unittest.TestCase):
    def test_timeline_ascii_and_svg(self):
        from deadline_ci.visual import ascii_timeline, svg_timeline
        text, rel = build_trace()
        (d,) = analyze(parse(text), run_json(rel))
        tl = d["examples"][0]["timeline"]
        self.assertEqual(tl["period_ns"], 5_000_000)
        art = ascii_timeline(tl, "controller")
        self.assertIn("L logger (brake-controller)", art)
        self.assertIn("░", art)                       # ready-but-not-running is visible
        self.assertAlmostEqual(tl["done_ns"], 8_000_000, delta=1000)   # done is measured from the original release
        cpu_strip = art.splitlines()[0][11:]
        legend = art.split("CPU row:")[1].split("\n")[0]
        for code in [part.strip()[0] for part in legend.split("   ") if part.strip()]:
            self.assertIn(code, cpu_strip)                         # legend lists only what is drawn
        svg = svg_timeline(tl, "controller")
        self.assertTrue(svg.startswith("<svg") and svg.rstrip().endswith("</svg>"))
        self.assertIn("deadline +5.00 ms", svg)


class InitTests(unittest.TestCase):
    def test_init_writes_loadable_config(self):
        import os, tempfile, contextlib, io
        from deadline_ci import cli, config
        d = tempfile.mkdtemp()
        out = os.path.join(d, "deadline.yaml")
        with contextlib.redirect_stdout(io.StringIO()):
            rc = cli.main(["init", "--program", "motor", "--source", "m.c", "--task", "loop:2ms", "-o", out])
        self.assertEqual(rc, 0)
        cfg = config.load(out, "qnx")
        self.assertIn(("loop", "max_response", 1_800_000), [(r.task, r.key, r.limit) for r in cfg.rules])
        self.assertEqual(cfg.trace_mode, "on-failure")


if __name__ == "__main__":
    unittest.main()
