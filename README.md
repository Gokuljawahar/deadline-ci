# deadline-ci

**Unit tests for time.** Write timing contracts next to your real-time code. On every pull request, deadline-ci builds it for **QNX 8.0**, runs it on a QNX target, measures real deadlines and jitter, and **fails the build when timing regresses**. When a deadline is missed, it replays a **QNX kernel trace** and tells you **who stole it**.

> QNX Global Hackathon 2026 · Developer Tooling & Host Tools

```
$ git apply examples/brake-controller/demo-regression.patch   # "raise logger priority"
$ deadline-ci run -c examples/brake-controller/deadline.yaml -t local
  ❌ fail   controller  missed_deadlines   202   limit <= 20   (baseline 0)
  ❌ fail   controller  p99_lateness   8.13 ms   limit <= 2.00 ms (baseline 179 µs)
  hint: logger runs at priority 60, ≥ controller's 50. On a shared CPU it can
        preempt controller for up to its full response time (12.60 ms). Is that intended?
FAIL
```
<sub>Output above is from a Linux run of the same pipeline. QNX 8.0 results are in the project write-up.</sub>

## Why

In cars, medical devices and robots, code has to be correct **and on time**. Teams run unit tests on every pull request to catch logic bugs. Timing bugs are different. A change that adds 2 ms to a control loop, or a priority tweak that lets a logger preempt the brakes, still compiles and still passes every functional test. These bugs usually surface weeks later in a hardware-in-the-loop lab, where they're slow and expensive to trace back to the commit that caused them.

deadline-ci moves that check to the pull request.

## How it works

```
 deadline.yaml ──┐
 your C code ────┤   deadline-ci run
                 ▼
   qcc (QNX SDP 8.0) ──► scp ──► QNX 8.0 target (QEMU or board)
                                   1. rtprobe: measure environment noise
                                   2. your program × N runs, instrumented
                                      with deadline.h (lateness, response,
                                      missed deadlines per task)
                 ◄────── JSON ─────┘
   check contracts (worst run) + regressions vs baseline (median run, noise-aware)
                 │
                 ├─ any failure? ──► one more run under tracelogger (QNX kernel trace)
                 │                   ► match each missed deadline (ClockCycles stamp) to the
                 │                     trace: who RAN on its CPU while it was READY?
                 ▼
   ✅/❌ exit code · markdown report · PR comment · "who stole the deadline?" · hints
```

1. **Instrument** periodic tasks with the header-only [`include/deadline.h`](include/deadline.h): `dl_wait_next()` at the top of each cycle, `dl_mark_done()` at the end.
2. **Declare contracts** in `deadline.yaml`, for example `controller: {missed_deadlines: 0, p99_lateness: 2ms}`.
3. **Run** `deadline-ci run`. It cross-compiles with `qcc`, uploads to the QNX target, measures, and checks.
4. **In CI**, [`qnx-timing.yml`](.github/workflows/qnx-timing.yml) does this on every pull request and posts the report as a PR comment.

## Quick start

Requirements: QNX SDP 8.0 ([free QNX Everywhere license](https://www.qnx.com/products/everywhere/)), a QNX 8.0 target reachable over SSH (see [docs/SETUP.md](docs/SETUP.md) for QEMU on Ubuntu), and Python 3.9+.

```bash
git clone https://github.com/Gokuljawahar/deadline-ci && cd deadline-ci
python3 -m venv .venv && .venv/bin/pip install -e .
source ~/qnx800/qnxsdp-env.sh

# 1. record a baseline from known-good code
.venv/bin/deadline-ci run -c examples/brake-controller/deadline.yaml --update-baseline

# 2. introduce the demo regression and watch it get caught
git apply examples/brake-controller/demo-regression.patch
.venv/bin/deadline-ci run -c examples/brake-controller/deadline.yaml
```

There's no QNX target in hosted CI, so you can try the pipeline on plain Linux with `-t local`. Linux has no real-time guarantees, so the local target uses loose smoke-test limits.

## Who stole the deadline?

![Who stole the deadline? Real QNX 8.0 kernel trace: the logger (priority 60) holds CPU 0 while the 5 ms controller is ready but not running](docs/img/qnx-timeline.svg)
<sub>Real output from QNX 8.0 in QEMU: 200 of 200 missed deadlines attributed to `logger`, ≈ 8.01 ms per miss.</sub>

Knowing that a deadline was missed is half the job. The other half is finding out *why*, and that usually means reproducing the problem, recording a kernel trace by hand, and scrolling through thousands of scheduler events. deadline-ci does that part automatically:

1. On QNX, `deadline.h` stamps every missed deadline with `ClockCycles()`. That's the same clock the QNX kernel trace uses.
2. When a check fails, deadline-ci runs the program once more under `tracelogger`, downloads the trace and decodes it with `traceprinter`.
3. For each missed deadline, it replays the task's thread states from its scheduled release to its completion. Whenever the task was **READY** (it wanted the CPU but didn't have it), it records which thread was **RUNNING** on that CPU instead.

```
who stole the deadline? controller (CPU 0), N misses analysed from the kernel trace:
     <time>  logger (brake-controller)  (prio 60, in N/N misses)
```
<sub>Output format. The analysis is unit-tested on the exact `traceprinter` format of QNX SDP 8.0.</sub>

For the worst miss, it draws a **timeline** of CPU ownership against the task's own state, with release, deadline and completion marked. The timeline is plain text in the terminal and PR comment, and an SVG file in the CI artifacts:

```
CPU 0      LLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLLCCCCCCC.....
controller      ░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░█▓█████
                |                                !                   ^
           | release   ! deadline (+5.00 ms)   ^ done (+8.00 ms)
```
<sub>Rendered from the unit-test trace. Real runs produce the same layout.</sub>

It also breaks down where each late job's time went (ready, running, or blocked in `REPLY`/`MUTEX`/…), which separates "something preempted me" from "I was waiting on a server or a lock". Set `diagnose: {trace: on-failure | always | never}` in `deadline.yaml`, or pass `--trace` / `--no-trace`. You need the instrumented kernel (`procnto-*-instr`), which `mkqnximage` QEMU images already run.

## Add it to your project in 5 minutes

```bash
pip install -e path/to/deadline-ci          # or: pip install git+https://github.com/Gokuljawahar/deadline-ci
deadline-ci init --program motor-ctl --source motor.c --task speed-loop:2ms --task telemetry:100ms
```
`init` writes a starter `deadline.yaml` (missed deadlines = 0, response under 90% of each period) and prints the five lines to add around each loop. In GitHub Actions, on a self-hosted runner with QNX SDP 8.0:

```yaml
- uses: Gokuljawahar/deadline-ci@main
  with:
    config: deadline.yaml
```

## Learn the technique: codelab

**[Who stole my deadline? Finding real-time bugs with QNX 8.0 kernel tracing](docs/codelab/README.md)**: a 30-minute, hands-on tutorial. You record a `tracelogger` trace, read the `THREADY`/`THRUNNING` events yourself, find the thread that stole the CPU, and prove the fix. No deadline-ci needed.

## Timing contracts

```yaml
program: brake-controller
build:
  sources: [brake_controller.c]
  includes: [.]
  output: brake_controller
run:
  args: [--duration-s, "10"]
  repeat: 3                    # judged on the worst run
noise_probe:
  args: [--period-us, "5000", --loops, "1000", --cpu, "0"]
contracts:
  controller:
    missed_deadlines: 0
    p99_lateness: 2ms
    max_response: 4500us
regression:
  baseline: .deadline-ci/brake-controller.{target}.baseline.json
  tolerance: 25%
targets:
  qnx: {host: root@169.254.33.17, arch: x86_64}
```

| Contract key | Meaning |
|---|---|
| `missed_deadlines` | Completions after `release + period`, plus releases that never ran. |
| `<agg>_lateness` | Wake-up delay after the scheduled release. `agg` = `min mean p50 p90 p99 p999 max`. |
| `<agg>_response` | Time from scheduled release to `dl_mark_done()`. Must stay under the period. |
| `skipped_releases` | Releases lost because the task woke more than a full period late. |
| `min_samples` | Guard against a test that silently ran too few cycles. |

Durations need a unit (`ns`, `us`, `ms`, `s`), so a bare `200` is rejected rather than guessed. Each target can override contracts; the example uses loose limits for `local`.

### How it handles noise

Our first measurements showed that QNX running in QEMU inherits every hiccup of the Linux host underneath it. One worst-case wake-up jumped from 1.8 ms to 5.3 ms just because the laptop was busy. A naive timing test would be flaky. deadline-ci handles this in several ways:

- **Absolute limits** are checked on the **worst** of N runs, which is conservative.
- **Regressions** compare the **median** run against a committed baseline. The threshold is `baseline × (1 + tolerance) + noise spread`, where the spread (p99 − p50) comes from `rtprobe`, run on the same target right before the test.
- `max` values are not used for regression tracking, because a single worst sample is too noisy run-to-run. Absolute limits still cover them.
- **Hints** explain failures: a higher-priority task sharing the CPU, priorities not applied (not running as root), the environment alone exceeding a limit, or lateness that's really clock-tick quantisation.

## How it uses QNX 8.0

| What | Where |
|---|---|
| Cross-compiles with **`qcc`** (`-Vgcc_ntox86_64` / `gcc_ntoaarch64le`) from QNX SDP 8.0 | [`deadline_ci/runner.py`](deadline_ci/runner.py) `_compile()` |
| Runs on **QNX 8.0** (QEMU image from `mkqnximage`, or a board) over SSH | `SshTarget` in `runner.py`, [docs/SETUP.md](docs/SETUP.md) |
| **Neutrino message passing**: `ChannelCreate`, `ConnectAttach`, `MsgSend`, `MsgReceive`, `MsgReply` between the brake controller and its wheel-speed sensor server. Priority inheritance makes the server run at the controller's priority. | [`examples/brake-controller/brake_controller.c`](examples/brake-controller/brake_controller.c) |
| **Clock tick** via `ClockPeriod()`, reported in every result and adjustable in `rtprobe --tick-us` | [`include/deadline.h`](include/deadline.h) `dl_tick_ns()`, `dl_set_tick_ns()` |
| **CPU runmasks** via `ThreadCtl(_NTO_TCTL_RUNMASK)`, so tasks share a core like on a small ECU | `dl_pin_cpu()` in `deadline.h` |
| `SCHED_FIFO` priorities and `clock_nanosleep(TIMER_ABSTIME)` periodic releases | `dl_set_priority()`, `dl_wait_next()` |
| **Kernel tracing**: `tracelogger` on the target, `traceprinter` on the host, instrumented kernel `procnto-smp-instr` | `SshTarget.run_traced()` in `runner.py` |
| **Trace analysis**: `THREADY`/`THRUNNING`/`THREPLY`… events per CPU, matched to `ClockCycles()` stamps of missed deadlines | [`deadline_ci/trace.py`](deadline_ci/trace.py), `dl_mark_done()` in `deadline.h` |
| Thread names via `pthread_setname_np()`, so traces and reports say `logger` instead of `tid 3` | `dl_name_thread()` in `deadline.h` |

## Repository layout

```
include/deadline.h              header-only instrumentation (QNX + Linux)
probe/rtprobe.c                 environment noise probe
examples/brake-controller/      demo ECU: controller + logger + sensor server, contracts, regression patch
deadline_ci/                    the CLI: config, runner, checker, reports, trace.py (kernel-trace root cause)
.github/workflows/              ci.yml (hosted Linux) · qnx-timing.yml (self-hosted QNX)
action.yml                      reusable GitHub Action (uses: Gokuljawahar/deadline-ci@main)
docs/codelab/                   tutorial: QNX kernel tracing by hand (steal.c, ready_gaps.py)
scripts/qnx-net.sh              host networking for a mkqnximage QEMU VM
experiments/jitter.c            the first measurement that started the project
tests/                          unit tests: checker + trace analysis (QNX traceprinter format)
```

## Status and limitations

- QEMU timing is **not** real-hardware timing. In QEMU, deadline-ci is a regression detector. For certification-grade numbers, point `targets.qnx.host` at a real board.
- The QNX code paths are built with `qcc` on the author's machine. Hosted CI can only compile the Linux paths, because the QNX SDP can't be redistributed.
- The self-hosted QNX job only runs for branches in this repository, never for forks.

## License

MIT. See [LICENSE](LICENSE).
