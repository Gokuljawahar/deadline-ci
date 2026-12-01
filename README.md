# deadline-ci

**Unit tests for time.** Write timing contracts next to your real-time code. On every pull request, deadline-ci builds it for **QNX 8.0**, runs it on a QNX target, measures real deadlines and jitter, and **fails the build when timing regresses**.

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
                 ▼
   ✅/❌ exit code · markdown report · PR comment · hints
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

## Repository layout

```
include/deadline.h              header-only instrumentation (QNX + Linux)
probe/rtprobe.c                 environment noise probe
examples/brake-controller/      demo ECU: controller + logger + sensor server, contracts, regression patch
deadline_ci/                    the CLI: config, runner, checker, reports
.github/workflows/              ci.yml (hosted Linux) · qnx-timing.yml (self-hosted QNX)
scripts/qnx-net.sh              host networking for a mkqnximage QEMU VM
experiments/jitter.c            the first measurement that started the project
tests/                          unit tests for the checker
```

## Status and limitations

- QEMU timing is **not** real-hardware timing. In QEMU, deadline-ci is a regression detector. For certification-grade numbers, point `targets.qnx.host` at a real board.
- The QNX code paths are built with `qcc` on the author's machine. Hosted CI can only compile the Linux paths, because the QNX SDP can't be redistributed.
- The self-hosted QNX job only runs for branches in this repository, never for forks.

## License

MIT. See [LICENSE](LICENSE).
