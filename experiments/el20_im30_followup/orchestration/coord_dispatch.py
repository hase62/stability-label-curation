"""Legacy-lock preserving continuation for already authorized coordinator keys."""
import argparse
import csv
import os
import subprocess
from collections import Counter
from pathlib import Path

from capture_runtime import dump, read_json, sha
from coord_cutover import BATCH, HOSTS, acquire_exclusive, continuation_allowed, process, verify_seal


def ownership(rows, snapshot):
    original=[(r["arm"],int(r["seed"])) for r in snapshot]
    actual=[(r["arm"],int(r["seed"])) for r in rows]
    if len(original)!=39 or len(set(original))!=39 or actual!=original:
        raise ValueError("Ownership table must cover the original 39 keys in order")
    if any(r["owner"] not in HOSTS for r in rows):
        raise ValueError("Unknown ownership")
    pending=[i for i,r in enumerate(snapshot) if r["status"]=="NOT_STARTED"]
    count=4*len(pending)//5
    expected=set(pending[len(pending)-count:])
    if {i for i,r in enumerate(rows) if r["owner"]!="COORD_WSL2"}!=expected:
        raise ValueError("External work must be exactly the last floor(4N/5) unstarted keys")
    owners=Counter(r["owner"] for r in rows)
    if owners["WIN_WSL2"]!=(count+1)//2 or owners["SSH_LINUX"]!=count//2:
        raise ValueError("External owner counts do not match the frozen rule")
    return rows


def table(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f,delimiter="\t"))


def authenticated_release(run, release_file):
    reference,seal=verify_seal(run)
    release=read_json(release_file)
    if (release["status"] not in {"DISPATCH_RELEASED","COORDINATOR_DISPATCH_ACTIVATED"} or release["batch"]!=BATCH
            or release["protocol_sha"]!=sha(run/"config/02_EXPERIMENT_CONTRACT.json")
            or release["seal_sha"]!=sha(seal)):
        raise ValueError("No matching authenticated COORD release")
    root=release_file.parent
    def record(key):
        name=Path(release[key]["file"])
        if name.name!=str(name) or sha(root/name)!=release[key]["sha256"]:
            raise ValueError(f"Release reference mismatch: {key}")
        return root/name
    evidence=read_json(record("legacy_retirement"))
    if evidence["status"]!="LEGACY_RETIRED_AT_NATURAL_WORKER_BOUNDARY":
        raise ValueError("Legacy owner retirement was not verified")
    old=process(evidence["pid"])
    if old is not None and old.state not in {"Z","X"} and old.start_ticks==evidence["start_ticks"]:
        raise ValueError("Legacy supervisor still exists")
    if release["status"]=="DISPATCH_RELEASED":
        for machine in HOSTS[1:]:
            record(f"ready_{machine}")
            record(f"assignment_{machine}")
    elif release.get("owner")!="COORD_WSL2":
        raise ValueError("Local-only activation is restricted to the coordinator")
    snapshot=table(record("queue_snapshot"))
    if [(r['arm'],int(r['seed'])) for r in snapshot]!=[tuple(r) for r in reference["queue"]]:
        raise ValueError("Queue snapshot differs from the frozen roster")
    return ownership(table(record("owner_matrix")),snapshot)


def run_local(run:Path, release_file:Path, audit_dir:Path):
    # Acquiring the actual predecessor lock before auth makes a concurrently
    # running old supervisor fail closed. Keep it across fit and inference.
    lock=run/"reports/supervisor.lock"
    if not lock.is_file() or lock.is_symlink():
        raise ValueError("Missing original supervisor lock")
    with acquire_exclusive(lock):
        rows=authenticated_release(run,release_file)
        audit_dir.mkdir(exist_ok=False,parents=True)
        cfg=read_json(run/"config/workspace.json")
        cache=run/"cache"
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", CUDA_VISIBLE_DEVICES="0",
                 XDG_CACHE_HOME=str(cache), CUDA_CACHE_PATH=str(cache/"cuda"),
                 OMP_NUM_THREADS="4",OPENBLAS_NUM_THREADS="4",MKL_NUM_THREADS="4")
        for r in rows:
            arm,seed=r["arm"],int(r["seed"])
            key=(arm,seed)
            name=f"{arm}_{seed}"
            receipts=run/"receipts"
            complete=receipts/f"{name}_completed.json"
            p=receipts/f"{name}_predictions_frozen.json"
            excluded=p.is_file() or any((receipts/f"{name}_{suffix}.json").is_file()
                                        for suffix in ("FAILED","queue_failure"))
            if not continuation_allowed(rows,key,{key} if excluded else set()):
                continue
            # Only a fit known to have finished can continue at inference.
            # Any other begun or partial attempt requires an authenticated resume.
            if not complete.exists() and ((run/"resume"/name).exists() or any(receipts.glob(f"{name}_*.json"))):
                dump(audit_dir/f"{name}_hold.json",{"status":"EXISTING_ATTEMPT_REQUIRES_REVIEW"})
                continue
            for stage in (("infer",) if complete.exists() else ("train","infer")):
                if stage=="infer" and not complete.is_file():
                    raise ValueError("Inference requires host-certified completion")
                target=audit_dir/f"{name}_{stage}.log"
                with target.open("x") as log:
                    ret=subprocess.run([cfg["python"],"-B","-u",str(run/"scripts"/f"{stage}_main.py"),
                                        "--arm",arm,"--seed",str(seed)], env=env,cwd=run,
                                       stdout=log,stderr=subprocess.STDOUT,check=False).returncode
                if ret:
                    dump(audit_dir/f"{name}_failed.json",{"status":"FAILED","stage":stage,"exit":ret})
                    break
        # Joint final evaluation has a separate gate after all worker outputs
        # are authenticated and imported by the sole coordinator.
        dump(audit_dir/"COORDINATOR_DISPATCH_DRAINED.json",{"release_sha256":sha(release_file),
             "external_evaluation_started":False})


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("run",type=Path)
    p.add_argument("release",type=Path)
    p.add_argument("new_dispatch_log_dir",type=Path)
    a=p.parse_args()
    run_local(a.run,a.release,a.new_dispatch_log_dir)
