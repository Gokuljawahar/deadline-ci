import tempfile
import textwrap
import unittest
from pathlib import Path

from deadline_ci import config
from deadline_ci.check import evaluate
from deadline_ci.results import aggregate
from deadline_ci.units import fmt_ns, parse_duration, parse_percent

AGGS = ("min", "mean", "p50", "p90", "p99", "p999", "max")


def task(name, prio, lat, resp, missed=0, period=5_000_000):
    return {"name": name, "period_ns": period, "priority": prio, "priority_applied": True,
            "samples": 1000, "missed_deadlines": missed, "skipped_releases": 0,
            "lateness_ns": {a: lat for a in AGGS}, "response_ns": {a: resp for a in AGGS}}


def run(*tasks):
    return {"schema": "deadline-ci/1", "program": "demo",
            "platform": {"os": "QNX", "release": "8.0.0", "machine": "x86pc", "tick_ns": 1_000_000},
            "tasks": list(tasks)}


CONFIG = """
program: demo
build: {sources: [a.c], output: demo}
contracts:
  controller:
    missed_deadlines: 0
    p99_lateness: 2ms
    max_response: 4500us
  logger:
    max_response: 40ms
regression:
  baseline: base.json
  tolerance: 25%
targets:
  qnx: {host: root@example}
  local:
    contracts:
      controller: {missed_deadlines: 5}
"""


def load_cfg(target="qnx"):
    d = Path(tempfile.mkdtemp())
    (d / "deadline.yaml").write_text(textwrap.dedent(CONFIG))
    return config.load(d / "deadline.yaml", target)


class Units(unittest.TestCase):
    def test_durations(self):
        self.assertEqual(parse_duration("1.5ms"), 1_500_000)
        self.assertEqual(parse_duration("200us"), 200_000)
        self.assertEqual(parse_duration("1s"), 1_000_000_000)
        with self.assertRaises(ValueError):
            parse_duration("200")  # unit required

    def test_percent_and_format(self):
        self.assertAlmostEqual(parse_percent("25%"), 0.25)
        self.assertEqual(fmt_ns(1_500_000), "1.50 ms")


class Config(unittest.TestCase):
    def test_rules_and_target_override(self):
        cfg = load_cfg("local")
        missed = [r for r in cfg.rules if r.task == "controller" and r.key == "missed_deadlines"][0]
        self.assertEqual(missed.limit, 5)  # overridden by targets.local.contracts
        self.assertEqual(load_cfg().tolerance, 0.25)

    def test_unknown_contract(self):
        with self.assertRaises(ValueError):
            config.parse_rule("t", "p42_latency", "1ms")


class Aggregate(unittest.TestCase):
    def test_worst_and_median(self):
        runs = [run(task("controller", 50, x, x)) for x in (1_000_000, 3_000_000, 1_200_000)]
        r = aggregate(runs)
        c = r["tasks"]["controller"]
        self.assertEqual(c["lateness_ns"]["p99"], 3_000_000)            # judged on worst run
        self.assertEqual(c["median"]["lateness_ns"]["p99"], 1_200_000)  # regressions on median


class Evaluate(unittest.TestCase):
    def good(self):
        return aggregate([run(task("controller", 50, 1_000_000, 1_600_000), task("logger", 10, 500_000, 8_000_000))])

    def test_pass(self):
        out = evaluate(load_cfg(), self.good())
        self.assertTrue(out.passed, [(i.rule.key, i.status) for i in out.items])

    def test_priority_regression_fails_with_hint(self):
        bad = aggregate([run(task("controller", 50, 8_000_000, 9_000_000, missed=200),
                             task("logger", 60, 500_000, 12_000_000))])
        out = evaluate(load_cfg(), bad, baseline=self.good())
        self.assertFalse(out.passed)
        self.assertTrue(any("logger" in h and "priority 60" in h for h in out.hints))

    def test_regression_within_limits(self):
        slower = aggregate([run(task("controller", 50, 1_900_000, 1_600_000), task("logger", 10, 500_000, 8_000_000))])
        out = evaluate(load_cfg(), slower, baseline=self.good())
        p99 = [i for i in out.items if i.rule.key == "p99_lateness"][0]
        self.assertEqual(p99.status, "pass")  # still under the 2 ms limit...
        self.assertTrue(p99.regressed)        # ...but 90% worse than baseline

    def test_noise_widens_threshold(self):
        slower = aggregate([run(task("controller", 50, 1_300_000, 1_600_000), task("logger", 10, 500_000, 8_000_000))],
                           probe=run(task("noise-probe", 50, 0, 0)))
        slower["noise"]["spread_ns"] = 500_000
        out = evaluate(load_cfg(), slower, baseline=self.good())
        self.assertFalse([i for i in out.items if i.rule.key == "p99_lateness"][0].regressed)


if __name__ == "__main__":
    unittest.main()
