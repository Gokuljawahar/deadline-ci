# Demo script (under 3 minutes)

**0:00 – The problem (20 s).** "Brake software must be correct *and* on time. Unit tests catch wrong answers. Nothing in a normal CI pipeline catches *late* answers."

**0:20 – The app (20 s).** Show `examples/brake-controller`: a 5 ms brake control loop at priority 50, a diagnostics logger at priority 10, and a wheel-speed sensor server reached through QNX message passing. Show `deadline.yaml`: `missed_deadlines: 0`, `p99_lateness: 2ms`.

**0:40 – Green run on QNX 8.0 (30 s).** Run `deadline-ci run -c examples/brake-controller/deadline.yaml` against the QEMU target. Show the noise probe, 3 runs, and all contracts ✅. Point out the 1 ms clock tick explained in the hints.

**1:10 – The innocent pull request (20 s).** Run `git apply examples/brake-controller/demo-regression.patch`: "raise logger priority so diagnostics never lag." It compiles, and any functional test still passes.

**1:30 – Caught, and explained (40 s).** The PR check turns ❌: 207 missed deadlines, and p99 lateness of 8.86 ms against a 3 ms limit. Then show the **"Who stole the deadline?"** section: deadline-ci re-ran the program under the QNX kernel tracer and shows *logger (priority 60) held CPU 0 for X ms while the controller was ready, in every missed deadline*. That's evidence from the kernel, not a guess.

**2:10 – Why it's trustworthy (30 s).** Explain noise handling: the probe measures the environment first, judgement uses the worst of N runs, and regressions compare medians with a noise-aware threshold. Show the experiment: host load pushed QEMU worst-case to 5.3 ms, while load *inside* QNX at lower priority left the controller's timing within an 80 µs spread.

**2:40 – Close (20 s).** "deadline-ci: unit tests for time, for every pull request, on QNX 8.0."
