"""Materialize a single non-Tm worker preview on the local Linux filesystem."""
import argparse
import csv
import os
import shutil
from pathlib import Path

from capture_runtime import dump, read_json, sha
from stage_inputs import FILTERS

def rows(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))

def scope_for(arm, seed):
    scopes={"common_training",f"schedule:{seed}:IM"}
    if arm in FILTERS:
        scopes.add(f"filter:{arm}")
    elif arm in {"UP","UP_perm","AUX","AUX_perm"}:
        scopes.update({f"rank_seed:{seed}",f"schedule:{seed}:EL"})
    else:
        raise ValueError("Tm worker requires a separately released, seed-matched A EL20 parent and scoped Tm inputs")
    return scopes

def unpack(private, manifest, target, repository, arm, seed):
    if target.exists() or str(target).startswith("/mnt/"):
        raise ValueError("Select a new directory on the local WSL filesystem")
    owned=target.parent.resolve(strict=True)
    if owned==Path("/"):
        raise ValueError("Use a user-owned run base directory")
    if not (repository/"src/stability_label_curation/paths.py").is_file():
        raise ValueError("Verified code worktree required")
    scopes=scope_for(arm,seed)
    plans=[r for r in rows(manifest) if r["scope"] in scopes]
    if {r["scope"] for r in plans}!=scopes:
        raise ValueError("Missing required input scope")
    dests=[r["destination"] for r in plans]
    if len(dests)!=len(set(dests)):
        raise ValueError("Repeated destination")
    target.mkdir(mode=0o700)
    expected={}
    for item in plans:
        rel=Path(item["destination"])
        if rel.is_absolute() or ".." in rel.parts or rel.parts[0] in {"cohorts","predictions","evaluation"}:
            raise ValueError("Unsafe worker path in manifest")
        sc=item["scope"]
        source=private/"common"/rel if sc=="common_training" else private/"conditional"/sc.replace(":","_")/rel
        if not source.is_file() or source.is_symlink() or sha(source)!=item["sha256"]:
            raise ValueError(f"Input checksum mismatch: {rel}")
        out=target/rel
        out.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        shutil.copyfile(source,out)
        out.chmod(0o400)
        if sha(out)!=item["sha256"]:
            raise ValueError(f"Copy checksum mismatch: {rel}")
        expected[str(rel)]=item["sha256"]
    contract=target/"config/02_EXPERIMENT_CONTRACT.json"
    original=read_json(target/"preflight/PARENT_PROTOCOL_SEAL.json")
    if sha(contract)!=original["contract_sha256"]:
        raise ValueError("Contract mismatch")
    if not any([arm,seed]==k for k in read_json(contract)["queue"]):
        raise ValueError("Unknown arm/seed")
    for k,v in original["source_hashes"].items():
        if expected[k]!=v:
            raise ValueError(f"Wrong frozen source {k}")
    for folder in ("logs","resume","receipts","checkpoints","metrics","reports","cache/cuda"):
        (target/folder).mkdir(parents=True,exist_ok=True)
    cfg={"device":"cuda","seed":seed,"learning_rate":5e-5,"batch_size":16,"cpu_threads":4}
    context=target/"preflight/authenticated_context.json"
    native={}
    for item in plans:
        if item["destination"].startswith("local_native/"):
            native[item["role"]]={"path":str(target/item["destination"]),"sha256":item["sha256"]}
    dump(context,{"native_inputs":native,"native_training_config":cfg})
    workspace=target/"config/workspace.json"
    dump(workspace,{"run":str(target),"repository":str(repository),"parent_run":str(target/"parent"),
                    "worker_preview":True})
    gate=target/"preflight/TM_FINAL_GATE.json"
    dump(gate,{"status":"NOT_REQUIRED_FOR_THIS_ARM"})
    for p in (context,workspace,gate):
        expected[str(p.relative_to(target))]=sha(p)
    # This relocated receipt intentionally fails the scientific runner's PASS gate
    # until the coordinator issues a verified exclusive release and GPU QA passes.
    dump(target/"preflight/PRETRAINING_PROTOCOL_SEAL.json",{
        "status":"PREVIEW_NOT_RELEASED","contract_sha256":original["contract_sha256"],
        "parent_protocol_seal_sha256":sha(target/"preflight/PARENT_PROTOCOL_SEAL.json"),
        "source_hashes":original["source_hashes"],
        "input_hashes":{k:v for k,v in expected.items() if k not in original["source_hashes"]},
        "arm":arm,"seed":seed,"preview_without_external_cohort":True})
    dump(target/"reports/PREPARATION.json",{
        "status":"READY_FOR_ENVIRONMENT_QA_ONLY","arm":arm,"seed":seed,"GPU_started":False,
        "actual_assignment":False,"manifest_sha256":sha(manifest),"staged_member_count":len(plans)})
    return len(plans)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--private-input",required=True,type=Path)
    p.add_argument("--manifest",required=True,type=Path)
    p.add_argument("--output",required=True,type=Path)
    p.add_argument("--repo",required=True,type=Path)
    p.add_argument("--arm",required=True)
    p.add_argument("--seed",required=True,choices=(42,123,456),type=int)
    a=p.parse_args()
    os.umask(0o077)
    print("VERIFIED_PREVIEW_MEMBERS",unpack(a.private_input.resolve(),a.manifest.resolve(),a.output.absolute(),a.repo.resolve(),a.arm,a.seed))
