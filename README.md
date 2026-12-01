# deadline-ci

**Unit tests for time.** Write timing contracts next to your code; every pull request boots QNX 8.0, measures real deadlines and jitter, and fails the build when timing regresses.

> QNX Global Hackathon 2026 — Developer Tooling & Host Tools. Work in progress.

## Status
- [x] `jitter.c`: periodic-task wake-up lateness probe (builds for QNX 8.0 with `qcc` and for Linux with `gcc`)
- [ ] JSON output + timing contracts (YAML)
- [ ] QEMU runner + CI integration

## Build & run (so far)
- **QNX version:** QNX SDP 8.0 (QNX OS 8.0.0)
- **Target:** QEMU x86_64 image built with `mkqnximage`
- **Toolchain:** `qcc` (gcc 12.2.0, `gcc_ntox86_64`)

```bash
source ~/qnx800/qnxsdp-env.sh
qcc -Vgcc_ntox86_64 -o jitter-qnx jitter.c
scp jitter-qnx root@<qnx-vm-ip>:/tmp/ && ssh root@<qnx-vm-ip> /tmp/jitter-qnx
```
