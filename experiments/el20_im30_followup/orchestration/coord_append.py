"""Append jobs at the original coordinator's natural, exclusive queue boundary."""
from __future__ import annotations

import argparse
import fcntl
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess

from capture_runtime import dump, read_json, sha
from coord_cutover import acquire_exclusive, command_key, process
from coord_dispatch import authenticated_release, table

EXTRA = (("R2", 456), ("UP", 42), ("UP", 123), ("AUX", 42), ("AUX", 456), ("T", 42), ("D", 456))


def stamp():
    return datetime.now(timezone.utc).isoformat()


def record(path, data):
    from tempfile import NamedTemporaryFile
    import json
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(dict(data, utc=stamp()), f, indent=2, sort_keys=True)
        f.write("\n")
    Path(f.name).replace(path)


def active_fit(run):
    for item in Path("/proc").iterdir():
        if not item.name.isdecimal():
            continue
        child = process(int(item.name))
        if child is not None and command_key(child, run) is not None:
            return child
    return None


def run_append(run, release, append, downloads=None):
    audit = append.parent
    a = read_json(append)
    keys = tuple((r["arm"], r["seed"]) for r in a["keys"])
    if keys != EXTRA or a["original_activation_sha256"] != sha(release):
        raise ValueError("Amended coordinator queue differs from authorized selection")
    lock = run/"reports/supervisor.lock"
    if not lock.is_file() or lock.is_symlink():
        raise ValueError("Original coordinator lock is unavailable")
    with acquire_exclusive(audit/"append.lock"), lock.open("r+") as held:
        original = authenticated_release(run, release)
        original_local = {(r["arm"],int(r["seed"])) for r in original if r["owner"]=="COORD_WSL2"}
        if original_local & set(keys) or not set(keys) <= {(r["arm"],int(r["seed"])) for r in original}:
            raise ValueError("Overlay duplicates existing local work or is outside contract")
        preflight=read_json(audit/"PREFLIGHT.json")
        if preflight["append_sha256"] != sha(append) or set(preflight["tm_parents"]) != {"T_42","D_456"}:
            raise ValueError("Overlay input preflight commitment differs")
        record(audit/"STATUS.json", dict(state="WAIT_ORIGINAL_QUEUE_BOUNDARY", pid=os.getpid(),
                                        registered=list(keys)))
        fcntl.flock(held, fcntl.LOCK_EX)
        if not (release.parent/"coordinator_logs/COORDINATOR_DISPATCH_DRAINED.json").is_file():
            raise ValueError("Original dispatch has no verified queue drain")
        receipts=run/"receipts"
        if active_fit(run) is not None:
            raise ValueError("Original run worker remains active")
        cfg=read_json(run/"config/workspace.json")
        cache=run/"cache"
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", CUDA_VISIBLE_DEVICES="0",
                 XDG_CACHE_HOME=str(cache), CUDA_CACHE_PATH=str(cache/"cuda"),
                 OMP_NUM_THREADS="4",OPENBLAS_NUM_THREADS="4",MKL_NUM_THREADS="4")
        rc={}
        for arm,seed in keys:
            prefix=f"{arm}_{seed}"
            done=receipts/f"{prefix}_completed.json"
            prediction=receipts/f"{prefix}_predictions_frozen.json"
            if prediction.is_file():
                if not done.is_file():
                    raise ValueError("Local predictions have no training receipt")
                rc[prefix]="EXISTING_COMPLETE"
                continue
            if active_fit(run) is not None:
                raise ValueError("A local trainer would be duplicated")
            if arm in {"T","D"}:
                parent=Path(cfg["parent_run"])/"receipts"/f"A_{seed}_EL_20_checkpoint.json"
                if sha(parent)!=preflight["tm_parents"][prefix]["receipt_sha256"]:
                    raise ValueError(f"Parent checkpoint receipt changed for {prefix}")
            if not done.exists() and ((run/"resume"/prefix).exists() or any(receipts.glob(f"{prefix}_*.json"))):
                rc[prefix]="EXISTING_ATTEMPT_REQUIRES_REVIEW"
                dump(audit/f"{prefix}_hold.json",dict(state=rc[prefix],utc=stamp()))
                continue
            for stage in (("infer",) if done.exists() else ("train","infer")):
                if stage=="infer" and not done.is_file():
                    raise ValueError("Inference has no training receipt")
                record(audit/"STATUS.json",dict(state=stage.upper(),arm=arm,seed=seed,
                                                owner_pid=os.getpid(), terminal=rc))
                with (audit/f"{prefix}_{stage}.log").open("x") as log:
                    issue=subprocess.run([cfg["python"],"-B","-u",str(run/"scripts"/f"{stage}_main.py"),
                                          "--arm",arm,"--seed",str(seed)],env=env,cwd=run,
                                         stdout=log,stderr=subprocess.STDOUT)
                if issue.returncode:
                    rc[prefix]="FAILED"
                    dump(audit/f"{prefix}_failed.json",dict(stage=stage,exit=issue.returncode,utc=stamp()))
                    break
            else:
                if not done.is_file() or not prediction.is_file():
                    raise ValueError("Expected both completion receipts")
                rc[prefix]="COMPLETE"
        record(audit/"STATUS.json",dict(state="ADDITION_QUEUE_DRAINED",terminal=rc))
    if downloads is not None:
        export_local(run,audit,original_local | set(keys),downloads)

def export_local(run, audit, roster, downloads):
    from local_worker_handoff import author_zip
    count=0
    summary={"COORD_EXTRA7.json":audit/"COORD_EXTRA7.json","QUEUE_STATUS.json":audit/"STATUS.json"}
    private={}
    for arm,seed in sorted(roster):
        prefix=f"{arm}_{seed}"
        receipt=run/"receipts"/f"{prefix}_predictions_frozen.json"
        if not receipt.is_file():
            continue
        records=read_json(receipt)
        if len(records)!=4:
            raise ValueError("Expected four completed predictions")
        for name,info in records.items():
            p=run/"private/predictions"/name
            if sha(p)!=info["sha256"]:
                raise ValueError("Local score artifact differs")
            private[f"predictions/{name}"]=p
        for p in (run/"metrics/epochs").glob(f"{prefix}_*.json"):
            summary[f"epochs/{p.name}"]=p
        for name in (f"{prefix}_completed.json",f"{prefix}_predictions_frozen.json"):
            summary[f"receipts/{name}"]=run/"receipts"/name
        count+=1
    t=datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d%H%M")
    dest=downloads/f"COORD_Local.{t}"
    dest.mkdir()
    scope="" if count==len(roster) else ".partial"
    artifacts=[]
    for n,outputs in ((f"Paper_COORD_Local{scope}.{t}.zip",summary),
                      (f"Private_COORD{scope}.{t}.zip",{**summary,**private})):
        p=dest/n
        author_zip(p,outputs)
        artifacts.append(dict(name=n,bytes=p.stat().st_size,sha256=sha(p)))
    dump(dest/"INVENTORY.json",dict(verified=artifacts,completed=count,assigned=len(roster)))
    record(audit/"LOCAL_DOWNLOADS.json",dict(path=str(dest),artifacts=artifacts))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    for n in ("run","release","append"):
        p.add_argument(n,type=Path)
    p.add_argument("--downloads",type=Path)
    a=p.parse_args()
    run_append(a.run,a.release,a.append,a.downloads)
