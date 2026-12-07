"""Read and authenticate the running study; stage only scoped private worker material."""
import argparse
import csv
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from capture_runtime import dump, read_json, sha

FROZEN = "49edbe25de06eca91fd4901eb076019d3c8c6288"
REFERENCE_KEYS = (
    "RNG_before", "RNG_after", "optimization_steps", "sampled_batch_sha256",
    "optimizer_defaults", "updated_parameters", "optimizer_skip_mask",
)
COMMON_INPUTS = {"inputs/EL_train.csv.gz", "inputs/EL_validation.csv.gz",
                 "inputs/IM_train.csv.gz", "preflight/initializations.json"}
TM = {"T","P","D"}
FILTERS = {"H","R1","R2","R3","R4","R5"}

def write_table(path, rows):
    with path.open("x", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=tuple(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

def status_snapshot(run, delivery, protocol):
    status = read_json(run / "reports/supervisor_status.json")
    now = datetime.now(timezone.utc)
    if not status["active"] or (now - datetime.fromisoformat(status["updated_UTC"])).total_seconds() > 120:
        raise ValueError("Supervisor heartbeat is unavailable or stale")
    active = status["active"].rsplit("_", 1)[0]
    gpu = subprocess.check_output(["nvidia-smi", "--query-gpu=uuid", "--format=csv,noheader"], text=True).splitlines()
    if len(gpu) != 1:
        raise ValueError("Expected a single coordinator GPU in the original run")
    counts = {}
    assignments = []
    for arm, seed in protocol["queue"]:
        key=f"{arm}_{seed}"
        receipts=run/"receipts"
        if (receipts/f"{key}_predictions_frozen.json").is_file():
            state, receipt = "COMPLETE", f"receipts/{key}_predictions_frozen.json"
        elif (receipts/f"{key}_queue_failure.json").is_file() or (receipts/f"{key}_FAILED.json").is_file():
            state, receipt = "FAILED", f"receipts/{key}_queue_failure.json"
            if not (run/receipt).is_file():
                receipt=f"receipts/{key}_FAILED.json"
        elif key==active:
            state,receipt="RUNNING","reports/current_progress.json"
        elif (receipts/f"{key}_completed.json").is_file():
            state,receipt="FIT_COMPLETE",f"receipts/{key}_completed.json"
        elif (receipts/f"{key}_started.json").is_file():
            state,receipt="STARTED_OFFLINE",f"receipts/{key}_started.json"
        else:
            state,receipt="WAITING_LEGACY",""
        counts[state]=counts.get(state,0)+1
        assignments.append(dict(arm=arm,seed=seed,owner="legacy_coordinator",host=subprocess.check_output(
            ["hostname"],text=True).strip(),gpu_uuid=gpu[0],status=state,
            protocol_sha=sha(run/"config/02_EXPERIMENT_CONTRACT.json"),attempt=1 if state not in {"WAITING_LEGACY"} else 0,
            heartbeat=status["updated_UTC"] if state=="RUNNING" else "",
            receipt=receipt,external_release="NO"))
    if len({(r["arm"],r["seed"]) for r in assignments}) != 39:
        raise ValueError("Unexpected queue size or repeated owner key")
    write_table(delivery/"OWNERSHIP_SNAPSHOT.csv", assignments)
    parent=Path(read_json(run/"config/workspace.json")["parent_run"])
    saved=[]
    with (parent/"metrics/FINAL_CHECKPOINT_MANIFEST.csv").open() as f:
        for r in csv.DictReader(f):
            if r["arm"]=="A":
                saved.append(dict(arm="A",seed=r["seed"],stage=r["stage"],checkpoint_map_sha256=r["map_SHA256"],owner="coordinator"))
    if len(saved)!=6:
        raise ValueError("A baseline endpoints missing")
    write_table(delivery/"REUSED_A_BASELINE.csv",saved)
    status.pop("resume_path", None)
    dump(delivery/"COORDINATOR_STATUS.json", {"snapshot_utc":now.isoformat(),"status_counts":counts,
        "owner_state":"ALL_RETAINED_BY_LEGACY_COORDINATOR","spare_workers_launched":0,
        "external_release":False,"supervisor":status})

def stage(run, root, source_worktree):
    delivery=root/"delivery"
    private=root/"private"
    common=private/"common"
    common.mkdir()
    contract=run/"config/02_EXPERIMENT_CONTRACT.json"
    seal_path=run/"preflight/PRETRAINING_PROTOCOL_SEAL.json"
    seal=read_json(seal_path)
    if seal["status"]!="PASS" or sha(contract)!=seal["contract_sha256"]:
        raise ValueError("Parent seal invalid")
    receipt_rows=[]
    listings=[]
    by_scope=[]

    def add(path, destination, scope, role, *, expected=None, why=None, copy_to=None):
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Required regular file unavailable: {path}")
        actual = sha(path)
        if expected is not None and actual!=expected:
            raise ValueError(f"Original hash mismatch: {path}")
        if copy_to is not None:
            copy_to.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(path,copy_to)
            copy_to.chmod(0o400)
            if sha(copy_to)!=actual:
                raise ValueError(f"Staged copy differs: {path}")
        row=dict(scope=scope,role=role,destination=destination,bytes=path.stat().st_size,
            sha256=actual,reference=why or "Frozen protocol",status="STAGED_PRIVATE" if copy_to else "SOURCE_VERIFIED_NO_COPY")
        listings.append(row)
        by_scope.append(dict(row,source=str(path),staged=str(copy_to) if copy_to else None))
        return row

    for name,h in seal["source_hashes"].items():
        source=run/name
        if name.startswith("scripts/"):
            relative="scripts/stability_followup/"+Path(name).name
            git_bytes=subprocess.check_output(["git","-C",str(source_worktree),"show",FROZEN+":"+relative])
            if source.read_bytes()!=git_bytes:
                raise ValueError(f"Frozen run script differs from committed blob: {name}")
        add(source,name,"common_training","frozen_source",expected=h,copy_to=common/name)
    for name,h in seal["input_hashes"].items():
        scope="common_training" if name in COMMON_INPUTS else None
        marker=re.fullmatch(r"private/([HR][1-5]?)_excluded_ids\.json",name)
        weights=re.fullmatch(r"controls_private/positive_control_weights_seed(42|123|456)\.csv\.gz",name)
        if marker and marker.group(1) in FILTERS:
            scope=f"filter:{marker.group(1)}"
        if weights:
            scope=f"rank_seed:{weights.group(1)}"
        if scope:
            add(run/name,name,scope,"sealed_model_input",expected=h,copy_to=(common/name if scope=="common_training"
                else private/"conditional"/scope.replace(":","_")/name))
        else:
            # Sensitive coordinator paths and the Tm-only gate stay on the coordinator.
            if sha(run/name)!=h:
                raise ValueError(f"Coordinator metadata hash mismatch: {name}")
            receipt_rows.append({"role":name,"sha256":h,"included":False,"verification":"COORDINATOR_ONLY"})
    for name in ("config/02_EXPERIMENT_CONTRACT.json","preflight/PRETRAINING_PROTOCOL_SEAL.json"):
        add(run/name,name if name.startswith("config/") else "preflight/PARENT_PROTOCOL_SEAL.json",
            "common_training","protocol_provenance",copy_to=common/(name if name.startswith("config/") else "preflight/PARENT_PROTOCOL_SEAL.json"))
    ctx=read_json(run/"preflight/authenticated_context.json")
    source_ids=["reference",*[role for role in ctx["native_inputs"] if role.startswith("source_")]]
    for key in source_ids:
        meta=ctx["native_inputs"][key]
        src=Path(meta["path"])
        dest=f"local_native/{key}/{src.name}"
        add(src,dest,"common_training",key,expected=meta["sha256"],copy_to=common/dest)
    # Only the per-epoch fields consulted by the original scientific assertions.
    p=Path(read_json(run/"config/workspace.json")["parent_run"])
    for seed in (42,123,456):
        for label,count in (("EL",20),("IM",30)):
            for epoch in range(1,count+1):
                name=f"A_{seed}_{label}_{epoch:02d}.json"
                source=p/"receipts/epochs"/name
                ref=read_json(source)
                base=private/"conditional"/f"schedule_{seed}_{label}"
                out=base/"parent"/"receipts/epochs"/name
                out.parent.mkdir(parents=True,exist_ok=True)
                dump(out,{key:ref[key] for key in REFERENCE_KEYS})
                out.chmod(0o400)
                add(out,f"parent/receipts/epochs/{name}",f"schedule:{seed}:{label}","native_schedule_assertion",
                    why=f"Projected required assertion keys; original receipt SHA256={sha(source)}")
                by_scope[-1].update(source=str(source),staged=str(out))
    tm=read_json(run/"preflight/TM_FINAL_GATE.json")
    if tm["status"]!="PASS":
        raise ValueError("Tm training data not authenticated")
    for path,h in tm["hashes"].items():
        source=Path(path)
        name=source.name
        add(source,f"tm/{name}","assigned_Tm_only","Tm_input",expected=h,
            why="Retained at source. Assign approved T/P/D owner before copy.")
    for seed in (42,123,456):
        receipt=p/f"receipts/A_{seed}_EL_20_checkpoint.json"
        ckpt=read_json(receipt)
        directory=Path(ckpt["checkpoint"])
        for name,h in ckpt["files"].items():
            add(directory/name,f"parent/checkpoints/A_{seed}_EL20/{name}",f"assigned_Tm_only:{seed}",
                "A_EL20_parent_tensor",expected=h,why="Retained at source. Copy only to assigned Tm owner.")
        add(receipt,f"parent/receipts/A_{seed}_EL_20_checkpoint.json",f"assigned_Tm_only:{seed}",
            "A_EL20_parent_receipt")
    dump(private/"SOURCE_INPUT_LOCATIONS.json",by_scope)
    dump(delivery/"SOURCE_AND_SEAL_VERIFICATION.json",dict(parent_seal_sha256=sha(seal_path),
        contract_sha256=sha(contract),frozen_wrapper_commit=FROZEN,
        source_files_verified=len(seal["source_hashes"]),source_snapshot="byte checked; exact frozen src",
        input_files_verified=len(seal["input_hashes"]),coordinator_only_inputs=receipt_rows,
        Tm_gate=tm["status"],stage_native_receipts="only validator-required fields; source and projection hashes recorded"))
    write_table(delivery/"WORKER_INPUT_MANIFEST.csv",listings)
    status_snapshot(run,delivery,read_json(contract))
    print("INPUT_MANIFEST",len(listings),"PRIVATE_STAGE_BYTES",sum(r["bytes"] for r in listings if r["scope"]!="assigned_Tm_only" and not r["scope"].startswith("assigned_Tm_only:")))

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("run",type=Path)
    parser.add_argument("root",type=Path)
    parser.add_argument("source_worktree",type=Path)
    args=parser.parse_args()
    stage(args.run,args.root,args.source_worktree)
