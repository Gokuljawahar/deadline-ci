# Who stole my deadline? Finding real-time bugs with QNX 8.0 kernel tracing

**Time:** about 30 minutes · **Level:** beginner to QNX · **You need:** Ubuntu, QNX SDP 8.0 (free QNX Everywhere license), a QNX 8.0 QEMU target

A periodic task misses its deadline. Logs only tell you *that* it was late. The QNX kernel can tell you *why*: every time a thread becomes ready, starts running or blocks, the instrumented kernel can record it. In this codelab you'll:

1. build a small program where a 5 ms control loop misses deadlines,
2. record a **kernel trace** with `tracelogger`,
3. decode it with `traceprinter` and **read the scheduler events yourself**,
4. find the thread that stole the CPU, fix it, and prove the fix with a second trace.

Everything here was run on QNX 8.0.0 in QEMU on an Ubuntu laptop.

---

## 1. Set up the target (10 min, once)

If you already have a QNX 8.0 target reachable over SSH, skip to step 2.

```bash
# QNX SDP 8.0 installed with QNX Software Center into ~/qnx800
source ~/qnx800/qnxsdp-env.sh
sudo apt install -y qemu-system-x86 bridge-utils
ls ~/.ssh/id_ed25519.pub || ssh-keygen -t ed25519

mkdir -p ~/qnxvm && cd ~/qnxvm
mkqnximage --type=qemu --arch=x86_64 --ssh-ident=$HOME/.ssh/id_ed25519.pub --build --run
```

When you see `Startup complete`, run `ifconfig` in that window and note the `inet` address of `vtnet0` (for example `169.254.33.17`). In a **second** terminal, connect your host to the VM's bridge:

```bash
sudo ip link set br0 up
sudo ip addr add 169.254.33.1/16 dev br0
ssh root@169.254.33.17 uname -a        # QNX noname 8.0.0 ... x86_64
```

> **Why this works for tracing:** run `pidin` in the QNX window. The kernel is listed as `procnto-smp-instr`. The `instr` means it's the **instrumented kernel**, which can emit trace events. `mkqnximage` images use it by default.

From here on, `$VM` means your target, for example `export VM=root@169.254.33.17`.

---

## 2. Build a program that misses deadlines (5 min)

[`steal.c`](steal.c) starts two threads, both pinned to CPU 0 with a QNX **runmask** (`ThreadCtl(_NTO_TCTL_RUNMASK, …)`):

| Thread | Priority | Behaviour |
|---|---|---|
| `controller` | 50 | wakes every **5 ms** (`clock_nanosleep(TIMER_ABSTIME)`) and measures how late it woke |
| `hog` | 60 by default | burns **8 ms** of CPU every 50 ms |

Build on the host and copy it to the target:

```bash
cd deadline-ci/docs/codelab
source ~/qnx800/qnxsdp-env.sh
qcc -Vgcc_ntox86_64 -O2 -o steal steal.c
scp steal $VM:/tmp/
ssh $VM /tmp/steal
```

Expected output (your numbers will differ a little):

```
controller pid 1007637 tid 2 prio 50
hog        pid 1007637 tid 3 prio 60
controller: 400 cycles, 21 missed deadlines, worst wake-up 8086 us late
```

The controller has missed deadlines, and its worst wake-up is about 8 ms late. **Note the pid and the controller's tid**; you'll need them in a moment. On QNX a `pthread_t` *is* the kernel thread id, so the tid printed here is the one the trace uses.

---

## 3. Record a kernel trace (3 min)

`tracelogger` records kernel events into a `.kev` file. Start it in the background, run the program while it records, then wait for it to finish:

```bash
ssh $VM 'tracelogger -s 3 -f /tmp/steal.kev >/dev/null 2>&1 & sleep 0.5; /tmp/steal; wait'
scp $VM:/tmp/steal.kev .
```

`-s 3` records for 3 seconds (the program runs for 2), and `-f` sets the output file. The file is binary. Decode it **on the host** with `traceprinter` from the SDP:

```bash
traceprinter -f steal.kev > steal-trace.txt
wc -l steal-trace.txt          # tens of thousands of lines for 3 seconds
```

---

## 4. Read the scheduler's diary (5 min)

The header tells you the clock:

```
  TRACE_CYCLES_PER_SEC:: 3793026372
         TRACE_CPU_NUM:: 2
     TRACE_SYS_RELEASE:: 8.0.0
```

Every event has a timestamp in **CPU cycles** (`t:`), the CPU it happened on, a class and an event:

```
t:0x58dab65cd44 CPU:01 THREAD          :THREADY            pid:1 tid:1
t:0x58dab66b4fa CPU:00 THREAD          :THRUNNING          pid:1 tid:1
t:0x58dab662f3c CPU:01 THREAD          :THNANOSLEEP        pid:1 tid:7
```

The `THREAD` events are **state changes**, and three of them tell the whole story:

| Event | Meaning |
|---|---|
| `THNANOSLEEP` | the thread is sleeping until its next period |
| `THREADY` | the thread **wants the CPU**: its timer fired |
| `THRUNNING` | the thread **has** the CPU (one per CPU at any moment) |

Others you'll see include `THRECEIVE`/`THREPLY`/`THSEND` (QNX message passing), `THSEM`, `THMUTEX` and `THINTR`.

Now look at just your two threads, using your own pid:

```bash
grep -E "pid:1007637 tid:(2|3) " steal-trace.txt | head -40
```

Somewhere you'll find a pattern like this:

```
... CPU:00 THREAD :THRUNNING   pid:1007637 tid:3      ← hog takes CPU 0
... CPU:01 THREAD :THREADY     pid:1007637 tid:2      ← controller's 5 ms timer fires: READY
...                                                   ← ...nothing for ~8 ms...
... CPU:00 THREAD :THRUNNING   pid:1007637 tid:2      ← controller finally runs, too late
```

**That gap is the stolen deadline.** The controller was `READY`, wanting to run, but CPU 0 belonged to a higher-priority thread. To turn the gap into time, subtract the two `t:` values and divide by `TRACE_CYCLES_PER_SEC`.

Doing this by hand for every cycle is tedious, so [`ready_gaps.py`](ready_gaps.py) automates exactly the reasoning above:

```bash
python3 ready_gaps.py steal-trace.txt 1007637 2
```

```
63 times READY -> RUNNING for pid 1007637 tid 2 (CPU 0); longest waits:
     7.98 ms ready but not running. CPU taken by: hog 7.98 ms
     ...
```

The output names the thief: `hog`. If the trace doesn't contain your thread names, you'll see `pid … tid 3`, which is the hog's tid from step 2.

---

## 5. Fix it and prove the fix (3 min)

The diagnosis is a **priority inversion by design**: a best-effort thread outranks the hard real-time loop. Give the hog a priority *below* the controller:

```bash
ssh $VM 'tracelogger -s 3 -f /tmp/steal.kev >/dev/null 2>&1 & sleep 0.5; /tmp/steal 10; wait'
scp $VM:/tmp/steal.kev . && traceprinter -f steal.kev > steal-trace.txt
python3 ready_gaps.py steal-trace.txt <pid> 2
```

```
controller: 400 cycles, 0 missed deadlines, ...
```

The longest "ready but not running" waits drop from milliseconds to microseconds, because QNX now preempts the hog the instant the controller's timer fires. That's priority-based real-time scheduling doing its job, and now you've *seen* it in the kernel's own events.

> **About the remaining ~1 ms of lateness:** QNX checks timers on a clock tick (1 ms by default; `ClockPeriod()` reports it), so a wake-up can land up to one tick late. That isn't jitter and it isn't a thief. It shows up as lateness *before* the `THREADY` event, not as a READY gap.

---

## 6. Automate it on every pull request

You just did, by hand, what **[deadline-ci](../../README.md)** does automatically:

- `deadline.h` stamps every missed deadline with `ClockCycles()`, the same clock as the trace,
- `deadline-ci run` checks timing contracts on QNX, and **when one fails** it re-runs the program under `tracelogger`, replays the trace, and posts **"Who stole the deadline?"** with a timeline in the pull request.

```bash
deadline-ci init --program my-app --source main.c --task control:5ms
```

## What you learned
- The instrumented kernel (`procnto-*-instr`) plus `tracelogger` and `traceprinter` gives you a timestamped record of every scheduling decision.
- **`THREADY` → `THRUNNING`** is the gap that matters: time a thread *wanted* the CPU and didn't get it.
- A runmask (`ThreadCtl(_NTO_TCTL_RUNMASK)`) and `SCHED_FIFO` priorities make contention reproducible. The trace makes the cause **visible** instead of guessed.
