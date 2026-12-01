"""Building the program under test and running it on a target (QNX over SSH, or local Linux)."""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from .config import Config

TOOL_ROOT = Path(__file__).resolve().parent.parent
TOOL_INCLUDE = TOOL_ROOT / "include"
PROBE_SRC = TOOL_ROOT / "probe" / "rtprobe.c"
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10"]


class RunError(RuntimeError):
    pass


def log(msg: str) -> None:
    print(f"[deadline-ci] {msg}", file=sys.stderr, flush=True)


def _sh(cmd: list, **kw) -> subprocess.CompletedProcess:
    log("$ " + " ".join(shlex.quote(c) for c in cmd))
    return subprocess.run(cmd, text=True, capture_output=True, **kw)


def _compile(cfg: Config, sources: list, out: Path, includes: list) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    inc = [f"-I{p}" for p in [str(TOOL_INCLUDE), *includes]]
    if cfg.target_name == "local":
        cmd = [cfg.target.get("compiler", "gcc"), "-O2", "-Wall", *inc, "-o", str(out), *sources, "-lpthread"]
    else:
        qcc = cfg.target.get("compiler", "qcc")
        if not shutil.which(qcc):
            raise RunError("qcc not found. Load the QNX SDP environment first: source ~/qnx800/qnxsdp-env.sh")
        arch = cfg.target.get("arch", "x86_64")
        cmd = [qcc, f"-Vgcc_nto{arch}", "-O2", "-Wall", *inc, "-o", str(out), *sources]
    p = _sh(cmd)
    if p.returncode != 0:
        raise RunError(f"build failed:\n{p.stdout}{p.stderr}")
    return out


def build(cfg: Config, build_dir: Path) -> dict:
    d = build_dir / cfg.target_name
    bins = {"app": _compile(cfg, cfg.sources, d / cfg.output, cfg.includes)}
    if cfg.probe_args is not None:
        bins["probe"] = _compile(cfg, [str(PROBE_SRC)], d / "rtprobe", [])
    return bins


def _parse_json(stdout: str, what: str) -> dict:
    start = stdout.find("{")
    if start < 0:
        raise RunError(f"{what} produced no JSON output:\n{stdout}")
    return json.loads(stdout[start:])


class Target:
    def __init__(self, cfg: Config):
        self.cfg = cfg

    def upload(self, bins: dict) -> None: ...

    def run(self, name: str, local_path: Path, args: list) -> dict: ...

    def run_traced(self, name: str, local_path: Path, args: list, seconds: int, out_dir: Path):
        raise RunError("kernel tracing is only available on QNX targets")


class LocalTarget(Target):
    def run(self, name, local_path, args):
        cmd = [str(local_path), *args]
        if self.cfg.target.get("sudo") and os.geteuid() != 0:
            if shutil.which("sudo") and subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode == 0:
                cmd = ["sudo", "-n", *cmd]
            else:
                log("warning: passwordless sudo unavailable; running without real-time priority")
        p = _sh(cmd, timeout=self.cfg.target.get("timeout", 600))
        sys.stderr.write(p.stderr)
        if p.returncode != 0:
            raise RunError(f"{name} exited with {p.returncode}")
        return _parse_json(p.stdout, name)


class SshTarget(Target):
    @property
    def host(self) -> str:
        h = self.cfg.target.get("host")
        if not h:
            raise RunError("no target host: set targets.qnx.host in deadline.yaml or pass --host")
        return h

    @property
    def rdir(self) -> str:
        return self.cfg.target.get("remote_dir", "/tmp/deadline-ci")

    def upload(self, bins):
        p = _sh(["ssh", *SSH_OPTS, self.host, f"mkdir -p {shlex.quote(self.rdir)}"])
        if p.returncode != 0:
            raise RunError(f"cannot reach {self.host} over SSH:\n{p.stderr}\n"
                           f"Is the QNX VM running and the network up? (scripts/qnx-net.sh)")
        p = _sh(["scp", "-q", *SSH_OPTS, *map(str, bins.values()), f"{self.host}:{self.rdir}/"])
        if p.returncode != 0:
            raise RunError(f"upload failed:\n{p.stderr}")

    def run(self, name, local_path, args):
        remote = f"{self.rdir}/{local_path.name}"
        cmd = " ".join(shlex.quote(c) for c in [remote, *args])
        p = _sh(["ssh", *SSH_OPTS, self.host, cmd], timeout=self.cfg.target.get("timeout", 600))
        sys.stderr.write("\n".join(l for l in p.stderr.splitlines() if "post-quantum" not in l
                                   and "store now, decrypt later" not in l and "openssh.com/pq" not in l) + "\n")
        if p.returncode != 0:
            raise RunError(f"{name} exited with {p.returncode} on {self.host}")
        return _parse_json(p.stdout, name)


    def run_traced(self, name, local_path, args, seconds, out_dir):
        """Run once under the QNX kernel tracer (tracelogger); return (result JSON, trace text)."""
        printer = shutil.which("traceprinter")
        if not printer:
            raise RunError("traceprinter not found on the host. Load the QNX SDP environment: "
                           "source ~/qnx800/qnxsdp-env.sh")
        kev = f"{self.rdir}/trace.kev"
        app = " ".join(shlex.quote(c) for c in [f"{self.rdir}/{local_path.name}", *args])
        script = (f"rm -f {kev}; tracelogger -s {int(seconds)} -f {kev} >/dev/null 2>&1 & "
                  f"sleep 1; {app}; rc=$?; wait; exit $rc")
        p = _sh(["ssh", *SSH_OPTS, self.host, script], timeout=seconds + 120)
        if p.returncode != 0:
            raise RunError(f"traced run of {name} failed (exit {p.returncode}). Is the target running the "
                           f"instrumented kernel (procnto-*-instr) and is tracelogger available?\n{p.stderr}")
        result = _parse_json(p.stdout, name)
        out_dir.mkdir(parents=True, exist_ok=True)
        local_kev = out_dir / "trace.kev"
        q = _sh(["scp", "-q", *SSH_OPTS, f"{self.host}:{kev}", str(local_kev)])
        if q.returncode != 0:
            raise RunError(f"could not download the trace:\n{q.stderr}")
        t = _sh([printer, "-f", str(local_kev)], timeout=300)
        if t.returncode != 0:
            raise RunError(f"traceprinter failed:\n{t.stderr}")
        (out_dir / "trace.txt").write_text(t.stdout)
        return result, t.stdout


def make_target(cfg: Config) -> Target:
    return LocalTarget(cfg) if cfg.target_name == "local" else SshTarget(cfg)
