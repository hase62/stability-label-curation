"""Verify and start exactly one assigned key using only this host's readiness."""
import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from capture_runtime import dump, read_json, sha
from coord_cutover import BATCH, acquire_exclusive
from package_cutover import serialize
from stage_inputs import TM

CUDA_PROBE = """
import importlib.metadata as md,json,platform,sys,torch
pkgs={d.metadata['Name']:d.version for d in md.distributions()}
assert torch.cuda.device_count()==1
p=torch.cuda.get_device_properties(0)
print(json.dumps(dict(uuid=str(p.uuid), gpu=p.name, cudnn=torch.backends.cudnn.version(),
    torch=str(torch.__version__), cuda=torch.version.cuda,python=platform.python_version(),
    executable=sys._base_executable,pkgs=pkgs)))
"""


def assignment(path):
    with path.open(newline="") as stream:
        rows=list(csv.DictReader(stream,delimiter="\t"))
    if len({(r["arm"],r["seed"]) for r in rows})!=len(rows):
        raise ValueError("Repeated assignment")
    return rows


def safe_child(parent, name):
    value=Path(name)
    if value.is_absolute() or ".." in value.parts or not value.parts:
        raise ValueError("Unsafe recorded path")
    return parent/value


def exact_local(root, record):
    path=safe_child(root,record["root_path"])
    if not path.is_file() or not path.resolve().is_relative_to(root) or path.is_symlink():
        raise ValueError(f"Input not staged: {record['root_path']}")
    if path.stat().st_size!=record["bytes"] or sha(path)!=record["sha256"]:
        raise ValueError(f"Input bytes differ: {record['root_path']}")
    return path


def scoped_release(handoff, release_path, host, arm, seed):
    release=read_json(release_path)
    if release["status"]!="OWNERSHIP_FINAL_PER_KEY_GATED" or release["batch"]!=BATCH:
        raise ValueError("No matching authority")
    def required(obj):
        p=safe_child(handoff,obj["file"])
        if sha(p)!=obj["sha256"]:
            raise ValueError(f"Release artifact differs: {p.name}")
        return p
    proof=read_json(required(release["fence"]))
    if proof["status"]!="LEGACY_NEW_DISPATCH_FENCED" or proof["cutover_id"]!=release["cutover_id"]:
        raise ValueError("No coordinator fence certificate")
    binding=release["hosts"][host]
    rows=assignment(required(binding["assignment"]))
    if len(rows)!=15 or any(r["owner"]!=host or r["protocol_sha256"]!=proof["contract_sha256"]
                           or r["cutover_id"]!=proof["cutover_id"] for r in rows):
        raise ValueError("Assignment owner/protocol differs")
    key=next((r for r in rows if (r["arm"],int(r["seed"]))==(arm,seed)),None)
    if key is None:
        raise ValueError("Key belongs to another owner")
    inputs=read_json(required(binding["inputs"]))
    group=inputs["keys"][f"{arm}_{seed}"]
    frozen=[{k:inputs["files"][p][k] for k in ("root_path","sha256","bytes")} for p in group["paths"]]
    if hashlib.sha256(serialize(frozen)).hexdigest()!=key["input_sha256"]:
        raise ValueError("Assigned input digest differs")
    return release, proof, key, inputs, group


def normalize_uuid(value):
    return value.strip().removeprefix("GPU-").lower()


def own_gpu(python, runtime, gpu_uuid):
    lines=subprocess.check_output(["nvidia-smi","--query-gpu=index,uuid,name","--format=csv,noheader"],text=True)
    devices=[tuple(s.strip() for s in line.split(",",2)) for line in lines.splitlines()]
    hits=[i for i,u,name in devices if normalize_uuid(u)==normalize_uuid(gpu_uuid)]
    if len(hits)!=1:
        raise ValueError("GPU UUID does not resolve uniquely on this machine")
    env=dict(os.environ,CUDA_VISIBLE_DEVICES=hits[0],PYTHONDONTWRITEBYTECODE="1",
             OMP_NUM_THREADS="4",OPENBLAS_NUM_THREADS="4",MKL_NUM_THREADS="4")
    for k in runtime["absent_live_env_keys"]:
        env.pop(k,None)
    info=json.loads(subprocess.check_output([str(python),"-B","-c",CUDA_PROBE],env=env,text=True))
    expected={k:v["version"] for k,v in runtime["packages"].items()}
    installed={k:v for k,v in info["pkgs"].items() if k in expected}
    if (normalize_uuid(info["uuid"])!=normalize_uuid(gpu_uuid)
            or {k:info[k] for k in ("torch","cuda","cudnn","python")}
               !={k:runtime[k] for k in ("torch","cuda","cudnn","python")}
            or installed!=expected or sha(Path(info["executable"]).resolve())!=runtime["python_executable_sha256"]):
        raise ValueError("The host CUDA mapping, runtime, or package pins differ")
    return env,info


def host_ready(path, host, uuid, manifest_sha, environment_sha):
    ready=read_json(path)
    if (ready["host_id"]!=host or ready["hostname"]!=os.uname().nodename
            or ready["manifest_sha256"]!=manifest_sha or ready["runtime_lock_sha256"]!=environment_sha):
        raise ValueError("Own readiness scope/identity mismatch")
    gpu=ready["gpus"][uuid]
    if not all(gpu.get(k)=="PASS" for k in ("deterministic_probe","ordered_input_probe","save_resume_probe")):
        raise ValueError("The selected GPU has no passing local QA")
    return ready


def stage(root, attempt, repository, proof, manifest, group):
    attempt.mkdir(mode=0o700,parents=True,exist_ok=False)
    for folder in ("logs","resume","receipts","checkpoints","metrics","reports","cache/cuda"):
        (attempt/folder).mkdir(parents=True,exist_ok=True)
    copied={}
    source_files={}
    tm_files={}
    gate={}
    arm,seed=group["arm"],group["seed"]
    for name in group["paths"]:
        item=manifest["files"][name]
        source=exact_local(root,item)
        if item["scope"]=="common_training":
            rel=item["root_path"].removeprefix("common/")
        elif item["scope"].startswith("tm:"):
            rel="/".join(Path(name).parts[2:])
        else:
            rel="/".join(Path(name).parts[2:])
        target=safe_child(attempt,rel)
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(source,target)
        if sha(target)!=item["sha256"]:
            raise ValueError(f"Staged data changed: {name}")
        target.chmod(0o400)
        copied[rel]=item["sha256"]
        role=item["role"]
        if role=="reference" or role.startswith("source_"):
            source_files[role]=dict(path=str(target),sha256=item["sha256"])
        if rel.startswith("tm/"):
            tm_files[str(target)]=item["sha256"]
    original=read_json(attempt/"preflight/PARENT_PROTOCOL_SEAL.json")
    if sha(attempt/"preflight/PARENT_PROTOCOL_SEAL.json")!=proof["seal_sha256"]:
        raise ValueError("Wrong coordinator seal")
    if not all(copied[name]==h for name,h in original["source_hashes"].items()):
        raise ValueError("Original code differs")
    if arm in TM:
        cp=attempt/f"parent/receipts/A_{seed}_EL_20_checkpoint.json"
        previous=read_json(cp)
        previous["checkpoint"]=str(attempt/f"parent/checkpoints/A_{seed}_EL20")
        cp.chmod(0o600)
        cp.write_bytes(serialize(previous))
        copied[str(cp.relative_to(attempt))]=sha(cp)
        gate=dict(status="PASS",optimizer=manifest["tm"]["optimizer"],hashes=tm_files,
                  source_run=str(attempt/"tm"),parent_gate_sha256=manifest["tm"]["parent_gate_sha256"])
    else:
        gate={"status":"NOT_REQUIRED_FOR_THIS_ARM"}
    configs={
        "config/workspace.json":{"run":str(attempt),"repository":str(repository),"parent_run":str(attempt/"parent")},
        "preflight/authenticated_context.json":{"native_inputs":source_files,
            "native_training_config":{"device":"cuda","seed":seed,"learning_rate":5e-5,"batch_size":16,"cpu_threads":4}},
        "preflight/TM_FINAL_GATE.json":gate,
    }
    for rel, value in configs.items():
        path=attempt/rel
        dump(path,value)
        copied[rel]=sha(path)
    dump(attempt/"preflight/PRETRAINING_PROTOCOL_SEAL.json",{"status":"PASS",
        "contract_sha256":original["contract_sha256"], "source_hashes":original["source_hashes"],
        "input_hashes":{k:v for k,v in copied.items() if k not in original["source_hashes"]},
        "assigned_arm":arm,"assigned_seed":seed,"parent_protocol_seal_sha256":proof["seal_sha256"]})


def run(args):
    release,proof,r,manifest,group=scoped_release(args.handoff,args.release,args.host,args.arm,args.seed)
    paths=[manifest["files"][key] for key in group["paths"]]
    for item in paths:
        exact_local(args.inputs,item)
    if sha(args.runtime)!=release["runtime_lock_sha256"]:
        raise ValueError("Runtime lock differs")
    if args.verify_only:
        print("INPUTS_VERIFIED",args.host,args.arm,args.seed,len(paths))
        return
    runtime=read_json(args.runtime)
    ready=host_ready(args.ready,args.host,args.gpu_uuid,release["hosts"][args.host]["inputs"]["sha256"],sha(args.runtime))
    if any(x["delivery"] in {"TEACHER","HOLD_TM"} for x in paths) and r["input_sha256"] not in ready["approved_input_digests"]:
        raise ValueError("The selected key has no own data-use record")
    repo=args.repo.resolve(strict=True)
    declared=subprocess.check_output(["git","-C",str(repo),"rev-parse","HEAD"],text=True).strip()
    if declared!=release["frozen_source_commit"]:
        raise ValueError("Wrong checkout for the trainer")
    if str(args.run).startswith("/mnt/"):
        raise ValueError("Expected the local Linux work volume")
    args.run.mkdir(mode=0o700,parents=True,exist_ok=True)
    locks=args.run/"locks"
    locks.mkdir(exist_ok=True)
    uuid=args.gpu_uuid
    if not re.fullmatch(r"GPU-[0-9a-fA-F-]{36}",uuid):
        raise ValueError("Expected a verified GPU UUID")
    with acquire_exclusive(locks/(uuid+".lock")), acquire_exclusive(locks/f"{args.arm}_{args.seed}.lock"):
        env,_=own_gpu(args.python,runtime,uuid)
        attempt=args.run/"attempts"/f"{args.arm}_{args.seed}_{release['cutover_id']}_01"
        stage(args.inputs,attempt,repo,proof,manifest,group)
        env.update(XDG_CACHE_HOME=str(attempt/"cache"),CUDA_CACHE_PATH=str(attempt/"cache/cuda"))
        dump(attempt/"reports/LOCAL_CLAIM.json",{"arm":args.arm,"seed":args.seed,"owner":args.host,"gpu_uuid":uuid,
            "hostname":os.uname().nodename,"release_sha256":sha(args.release),"input_sha256":r["input_sha256"],
            "ready_sha256":sha(args.ready),"protocol_sha256":r["protocol_sha256"]})
        with (attempt/"logs/fit_worker.log").open("x") as log:
            subprocess.run([str(args.python),"-B","-u",str(attempt/"scripts/train_main.py"),
                            "--arm",args.arm,"--seed",str(args.seed)],env=env,cwd=attempt,
                           stdout=log,stderr=subprocess.STDOUT,check=True)

if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser()
    for n in ("handoff","release","inputs","runtime"):
        p.add_argument("--"+n,type=lambda v:Path(v).resolve(),required=True)
    for n in ("repo","run","python","ready"):
        p.add_argument("--"+n,type=lambda v:Path(v).resolve())
    p.add_argument("--host",choices=("WIN_WSL2","SSH_LINUX"),required=True)
    p.add_argument("--arm",required=True)
    p.add_argument("--seed",type=int,required=True)
    p.add_argument("--gpu-uuid")
    p.add_argument("--verify-only",action="store_true")
    opts=p.parse_args()
    if not opts.verify_only and any(getattr(opts,k) is None for k in ("gpu_uuid","repo","run","python","ready")):
        p.error("Launching requires --gpu-uuid, --repo, --run, --python and --ready")
    run(opts)
