"""Coordinator-only queue inspection and fail-closed legacy dispatch fencing.

The snapshot CLI is read-only against the study. Process changes are separate
operations for an approved cutover. None are called by this CLI.
"""
from __future__ import annotations

import argparse
import csv
import fcntl
import json
import os
import re
import select
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from capture_runtime import dump, read_json, sha

HOSTS = ("COORD_WSL2", "WIN_WSL2", "SSH_LINUX")
BATCH = "202612062305"
TRAIN = {"train_main.py", "infer_main.py"}


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    start_ticks: int
    parent_pid: int
    state: str
    argv: tuple[str, ...]


def process(pid: int) -> ProcessIdentity | None:
    root = Path("/proc") / str(pid)
    try:
        first = (root / "stat").read_text().rsplit(")", 1)[1].split()
        args = (root / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
        last = (root / "stat").read_text().rsplit(")", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return None
    if first[19] != last[19]:
        raise RuntimeError("Process changed during inspection")
    return ProcessIdentity(pid, int(last[19]), int(last[1]), last[0],
                           tuple(os.fsdecode(s) for s in args))


def same_process(first: ProcessIdentity, second: ProcessIdentity | None) -> bool:
    return second is not None and (first.pid, first.start_ticks, first.argv) == (
        second.pid, second.start_ticks, second.argv)


def direct_children(pid: int) -> list[ProcessIdentity]:
    try:
        ids = (Path("/proc")/str(pid)/"task"/str(pid)/"children").read_text().split()
    except FileNotFoundError:
        return []
    return [p for n in ids if (p := process(int(n))) is not None and p.parent_pid == pid]


def verify_seal(run: Path) -> tuple[dict, Path]:
    seal_path = run / "preflight/PRETRAINING_PROTOCOL_SEAL.json"
    contract = run / "config/02_EXPERIMENT_CONTRACT.json"
    seal = read_json(seal_path)
    if seal["status"] != "PASS" or sha(contract) != seal["contract_sha256"]:
        raise ValueError("Original contract seal mismatch")
    for table in ("source_hashes", "input_hashes"):
        for name, expected in seal[table].items():
            if sha(run/name) != expected:
                raise ValueError(f"Sealed artifact differs: {name}")
    return read_json(contract), seal_path


def command_key(child: ProcessIdentity, run: Path) -> tuple[str, int] | None:
    if not any(str(run/"scripts"/name) in child.argv for name in TRAIN):
        return None
    return child.argv[child.argv.index("--arm")+1], int(child.argv[child.argv.index("--seed")+1])


def current_state(run: Path, queue: list, active: set[tuple[str, int]]) -> list[dict]:
    receipts = run/"receipts"
    partial_dir = run/"resume"
    is_tm_blocked = read_json(run/"preflight/TM_FINAL_GATE.json")["status"] != "PASS"
    keys = [(str(a), int(s)) for a, s in queue]
    if len(keys) != 39 or len(set(keys)) != 39 or not active.issubset(keys):
        raise ValueError("Queue must contain exactly 39 distinct original keys")
    rows = []
    for i, key in enumerate(keys, 1):
        arm, seed = key
        name = f"{arm}_{seed}"
        if key in active:
            state = "RUNNING"
        elif any((receipts/f"{name}_{v}.json").is_file() for v in ("FAILED", "queue_failure")):
            state = "FAILED"
        elif (receipts/f"{name}_predictions_frozen.json").is_file():
            state = "COMPLETED"
        elif (partial_dir/name).exists() or any(receipts.glob(f"{name}_*.json")):
            state = "INCOMPLETE"
        elif arm in {"T","P","D"} and is_tm_blocked:
            state = "BLOCKED"
        else:
            state = "NOT_STARTED"
        rows.append(dict(queue_order=i, arm=arm, seed=seed, status=state))
    return rows


def inspect(run: Path, output: Path, helper: Path, ready: Path) -> None:
    contract, seal_path = verify_seal(run)
    state = read_json(run/"reports/supervisor_status.json")
    old = process(state["supervisor_pid"])
    if old is None or str(run/"scripts/supervise_followup.py") not in old.argv:
        raise ValueError("Expected live legacy supervisor not found")
    kids = direct_children(old.pid)
    active = {key for child in kids if (key := command_key(child, run)) is not None}
    if len(active) > 1:
        raise ValueError("More than one direct training/inference child")
    queue = current_state(run,contract["queue"],active)
    output.mkdir(exist_ok=False)
    file = output/"QUEUE_SNAPSHOT.tsv"
    with file.open("x", newline="") as stream:
        w=csv.DictWriter(stream,fieldnames=tuple(queue[0]),delimiter="\t",lineterminator="\n")
        w.writeheader()
        w.writerows(queue)
    if not same_process(old,process(old.pid)):
        raise ValueError("Legacy supervisor changed during snapshot")
    captured = [asdict(p) for p in kids if command_key(p,run) is not None]
    readiness = {host:{ext:(ready/f"READY.{host}.{BATCH}.{ext}").is_file() for ext in ("json","md")}
                 for host in HOSTS[1:]}
    dump(output/"OBSERVATION.json",{"legacy":asdict(old),"workers":captured,
        "observed_utc":datetime.now(timezone.utc).isoformat(),
        "contract_sha256":sha(run/"config/02_EXPERIMENT_CONTRACT.json"),"seal_sha256":sha(seal_path),
        "helper_sha256":sha(helper),"ready_files_present":readiness,"snapshot_sha256":sha(file),
        "ownership_state":"ALL_KEYS_RETAINED_BY_COORD_WSL2","commitments_created":False})
    with (output/"PARTITION_STDOUT.log").open("x") as log:
        subprocess.run([sys.executable,"-B",str(helper),str(file),str(output/"DRAFT")],
            check=True,stdout=log,stderr=subprocess.STDOUT)


@contextmanager
def acquire_exclusive(path: Path):
    """Keep exclusive control for the entire authorized dispatch lifetime."""
    with path.open("a") as file:
        fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield file


def wait_state(pid: int, state: str, timeout: float = 3.0) -> ProcessIdentity:
    limit = time.monotonic() + timeout
    while time.monotonic() < limit:
        p = process(pid)
        if p is None:
            break
        if p.state == state:
            return p
        time.sleep(.02)
    raise RuntimeError(f"Process did not reach {state}")


class LegacyBoundary:
    """Pidfd fence restricted to the old supervisor. Never sends a signal to workers."""
    def __init__(self, supervisor: ProcessIdentity, supervisor_script: Path):
        if str(supervisor_script) not in supervisor.argv or supervisor.pid == os.getpid():
            raise ValueError("Wrong supervisor target")
        self.identity=supervisor
        self.fd=os.pidfd_open(supervisor.pid)
        if not same_process(supervisor,process(supervisor.pid)):
            os.close(self.fd)
            raise RuntimeError("Supervisor identity changed")
        self.paused=False
        self.retired=False

    def __enter__(self):
        return self

    def __exit__(self,_type,_value,_traceback):
        try:
            if self.paused and not self.retired:
                self.cancel()
        finally:
            os.close(self.fd)

    def pause_dispatch(self):
        signal.pidfd_send_signal(self.fd,signal.SIGSTOP)
        self.paused=True
        now=wait_state(self.identity.pid,"T")
        if not same_process(self.identity,now):
            raise RuntimeError("Supervisor pause identity mismatch")
        return direct_children(now.pid)

    def cancel(self):
        signal.pidfd_send_signal(self.fd,signal.SIGCONT)
        self.paused=False

    def retire_at_natural_boundary(self, terminal_receipt: Path, expected_child_pid: int):
        """Retire only the stopped parent after its recorded child exited on its own.

        Caller must authenticate the terminal receipt, readiness and exact current
        owner before calling. If anything is still running, preserve the parent and child.
        """
        now=process(self.identity.pid)
        if not self.paused or not same_process(self.identity,now) or now.state!="T":
            raise RuntimeError("Legacy supervisor is not fenced")
        lingering=[p for p in direct_children(now.pid) if p.state not in {"Z","X"}]
        if lingering:
            raise RuntimeError("Original worker still running")
        terminal=process(expected_child_pid)
        if terminal is not None and (terminal.parent_pid!=now.pid or terminal.state not in {"Z","X"}):
            raise RuntimeError("Recorded worker did not reach natural boundary")
        if not terminal_receipt.is_file():
            raise RuntimeError("Missing terminal receipt. Restore the predecessor")
        # The stopped supervisor holds its original lock and does not reap a
        # natural worker exit. Retire it without resuming its next dispatch.
        signal.pidfd_send_signal(self.fd,signal.SIGKILL)
        self.retired=True
        poller=select.poll()
        poller.register(self.fd,select.POLLIN)
        if not poller.poll(3000):
            raise RuntimeError("Cannot prove supervisor retirement")


def continuation_allowed(owner_rows: list[dict], key: tuple[str,int], done: set[tuple[str,int]]) -> bool:
    """Strict coordinator pending-owner allowlist. Old/completed jobs are never fitted again."""
    owners={}
    for row in owner_rows:
        coordinates=(row["arm"],int(row["seed"]))
        if coordinates in owners or row["owner"] not in HOSTS:
            raise ValueError("Invalid ownership table")
        owners[coordinates]=row["owner"]
    return key not in done and owners.get(key)=="COORD_WSL2"


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("run",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("helper",type=Path)
    parser.add_argument("ready",type=Path)
    args=parser.parse_args()
    inspect(args.run,args.output,args.helper,args.ready)
