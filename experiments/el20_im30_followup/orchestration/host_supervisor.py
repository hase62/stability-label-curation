"""One sealed worker per idle GPU, with durable exclusive claims."""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import zipfile

from capture_runtime import dump, read_json, sha
from coord_cutover import acquire_exclusive
from worker_key import exact_local, normalize_uuid, own_gpu, scoped_release, stage

BATCH="202612062305"
RETURN_BATCH="202612070056"
REPO="https://github.com/hase62/stability-label-curation.git"


def title(path):
    return path.read_text().strip()


def atomic(path, value):
    temp=path.with_suffix(f".{os.getpid()}.pending")
    dump(temp,value)
    temp.replace(path)


def load_bundle(base):
    p=base/"study.json"
    config=read_json(p)
    sid=config["machine"]
    if sid not in ("WIN_WSL2","SSH_LINUX"):
        raise ValueError("Invalid host role")
    if config["batch"]!=BATCH or sha(base/config["runtime"])!=config["runtime_sha256"]:
        raise ValueError("Runtime lock or batch differs")
    if sha(base/config["release"])!=config["release_sha256"]:
        raise ValueError("Dispatch release differs")
    with (base/config["assignment"]).open(newline="") as f:
        rows=list(csv.DictReader(f,delimiter="\t"))
    if len(rows)!=15 or len({(r["arm"],r["seed"]) for r in rows})!=15 or any(r["owner"]!=sid for r in rows):
        raise ValueError("Assignment is not the fixed 15-key roster")
    return config,rows


def validate_key(base,config,row,full=True):
    own=config["machine"]
    arm,seed=row["arm"],int(row["seed"])
    release,proof,_,man,group=scoped_release(base,base/config["release"],own,arm,seed)
    root=base/"training_preview"
    for name in group["paths"]:
        if full:
            exact_local(root,man["files"][name])
        elif not (root/name).is_file():
            raise ValueError(f"Missing file {name}")
    if sha(base/"evaluation"/"manifest.json")!=config["evaluation_manifest"]:
        raise ValueError("Evaluation projection manifest differs")
    return proof,man,group


def devices():
    raw=subprocess.check_output(["nvidia-smi","--query-gpu=index,uuid,name","--format=csv,noheader"],text=True)
    gpu=[tuple(z.strip() for z in n.split(",",2)) for n in raw.splitlines()]
    return [(i,u) for i,u,name in gpu if "RTX 4090" in name and re.fullmatch(r"GPU-[a-fA-F0-9-]{36}",u)]


def busy():
    p=subprocess.run(["nvidia-smi","--query-compute-apps=gpu_uuid,used_gpu_memory","--format=csv,noheader"],
                     text=True,capture_output=True,check=True)
    return {normalize_uuid(x.split(",",1)[0]) for x in p.stdout.splitlines() if x.startswith("GPU-")}


def run_child(cmd, log, env=None, cwd=None):
    with log.open("x") as f:
        subprocess.run(cmd,stdout=f,stderr=subprocess.STDOUT,env=env,cwd=cwd,check=True)


def fit_one(base,config,row,root,repo,python,uuid,env,proof,man,group):
    prefix=f"{row['arm']}_{row['seed']}"
    attempt=root/"attempts"/prefix
    try:
        # Certified completed fits may advance to inference only; an interrupted
        # fit is protected until its full resume state can be authenticated.
        if not attempt.exists():
            stage(base/"training_preview",attempt,repo,proof,man,group)
            evaldir=attempt/"cohorts"
            evaldir.mkdir()
            cases=read_json(base/"evaluation"/"manifest.json")
            for name,h in cases["artifacts"].items():
                src=base/"evaluation"/name
                if sha(src)!=h:
                    raise ValueError("Bound evaluation artifact changed")
                if name.endswith("_identities.jsonl"):
                    shutil.copyfile(src,evaldir/name)
            dump(attempt/"reports"/"OWNER.json",dict(host_id=config["machine"],
                   gpu_uuid=uuid,input_sha256=group["input_sha256"],release_sha256=config["release_sha256"],
                   source_commit=config["frozen_trainer_commit"]))
            env=dict(env,XDG_CACHE_HOME=str(attempt/"cache"),CUDA_CACHE_PATH=str(attempt/"cache/cuda"))
            run_child([str(python),"-B","-u",str(attempt/"scripts/train_main.py"),"--arm",row["arm"],"--seed",row["seed"]],
                      attempt/"logs/live_train.log",env=env,cwd=attempt)
        if not (attempt/"receipts"/f"{prefix}_completed.json").is_file():
            raise ValueError("Existing attempt has no certified fit completion; protect resume files")
        scores=attempt/"receipts"/f"{prefix}_predictions_frozen.json"
        if not scores.exists():
            run_child([str(python),"-B","-u",str(attempt/"scripts/infer_main.py"),"--arm",row["arm"],"--seed",row["seed"]],
                      attempt/"logs/live_infer.log",env=env,cwd=attempt)
        aggregate=root/"public_fragment"/"fits"/prefix
        if not aggregate.exists():
            cpu=dict(env,CUDA_VISIBLE_DEVICES="",OPENBLAS_NUM_THREADS="1",OMP_NUM_THREADS="1")
            cpu["PYTHONPATH"]=str(attempt/"source/native_project/src")
            run_child([str(python),"-B",str(base/"code/distributed_metrics.py"),str(base/"evaluation/bench.json"),
                       str(attempt/"private/predictions"),row["arm"],row["seed"],str(aggregate)],
                      attempt/"logs/aggregate.log",env=cpu,cwd=attempt)
        receipt=read_json(scores)
        if len(receipt)!=4:
            raise ValueError("Incomplete inference receipt")
        verify_eval={}
        for name,v in receipt.items():
            p=attempt/"private/predictions"/name
            if sha(p)!=v["sha256"]:
                raise ValueError("Prediction artifact differs")
            verify_eval[name]=v["sha256"]
        atomic(root/"receipts"/f"{prefix}.json",dict(status="COMPLETE",arm=row["arm"],seed=int(row["seed"]),
             host_id=config["machine"],gpu_uuid=uuid,attempt=str(attempt),score_hashes=verify_eval,
             aggregate_sha256=sha(aggregate/"metrics.json"),input_sha256=group["input_sha256"]))
    except Exception as error:
        atomic(root/"receipts"/f"{prefix}.json",dict(status="ATTEMPT_REVIEW",arm=row["arm"],seed=int(row["seed"]),
               error=repr(error),attempt=str(attempt)))


def terminal_zip(base,config,root,rows):
    export=root/"export"
    export.mkdir(exist_ok=True)
    stamp=datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d%H%M")
    name=f"Return_{config['short']}.{stamp}.zip"
    output=export/name
    if (export/f"Return_{config['short']}.{RETURN_BATCH}.sha256").exists():
        return
    files={}
    status=[]
    for row in rows:
        key=f"{row['arm']}_{row['seed']}"
        rec=root/"receipts"/(key+".json")
        obj=read_json(rec)
        status.append(obj)
        files["receipts/"+rec.name]=rec
        if obj["status"]=="COMPLETE":
            attempt=Path(obj["attempt"])
            for p in (attempt/"private/predictions").glob("*.jsonl"):
                files["private/predictions/"+p.name]=p
            for p in (attempt/"receipts").glob(f"{key}_*checkpoint.json"):
                files["lineage/"+p.name]=p
            for suffix in ("completed","predictions_frozen"):
                p=attempt/"receipts"/f"{key}_{suffix}.json"
                files["lineage/"+p.name]=p
            for p in (attempt/"metrics/epochs").glob(f"{key}_*.json"):
                files["epoch_metrics/"+p.name]=p
            for p in (root/"public_fragment/fits"/key).glob("*"):
                files[f"fits/{key}/{p.name}"]=p
    hashes={n:sha(p) for n,p in files.items()}
    manifest=dict(machine=config["machine"],batch=BATCH,owner_matrix_sha256=config["owner_matrix_sha256"],
                  protocol_sha256=config["protocol_sha256"],release_sha256=config["release_sha256"],
                  run_source_commit=config["frozen_trainer_commit"],keys=status,artifacts=hashes)
    temp=output.with_suffix(".pending")
    with zipfile.ZipFile(temp,"x",zipfile.ZIP_DEFLATED,compresslevel=5) as z:
        for n,p in files.items():
            z.write(p,n)
        z.writestr("RETURN_MANIFEST.json",json.dumps(manifest,indent=2,sort_keys=True))
    with zipfile.ZipFile(temp) as z:
        if z.testzip() is not None:
            raise ValueError("Return archive CRC failure")
        for n,h in hashes.items():
            with z.open(n) as f:
                if hashlib.file_digest(f,"sha256").hexdigest()!=h:
                    raise ValueError(f"Return member changed: {n}")
    temp.rename(output)
    side=export/f"Return_{config['short']}.{RETURN_BATCH}.sha256"
    staged=side.with_suffix(".pending")
    staged.write_text(f"{sha(output)}  {output.name}\n")
    staged.rename(side)
    route=base/"ReturnRoute.202612070056.id"
    if route.is_file():
        shutil.copyfile(route,export/route.name)
    public=root/"public_fragment"
    compact=[]
    for row in status:
        compact.append({k:row[k] for k in ("arm","seed","status")})
    atomic(public/"RESULTS_MANIFEST.json",dict(machine=config["machine"],batch=BATCH,
        owner_matrix_sha256=config["owner_matrix_sha256"],protocol_sha256=config["protocol_sha256"],
        results=compact,input_release_sha256=config["release_sha256"]))


def supervise(base,root,repo,python):
    config,rows=load_bundle(base)
    with acquire_exclusive(root/"supervisor.lock"):
        export=root/"export"
        export.mkdir(exist_ok=True)
        marker=base/"ReturnRoute.202612070056.id"
        if (export/marker.name).exists():
            if sha(export/marker.name)!=sha(marker):
                raise ValueError("Existing return-route binding differs")
        else:
            shutil.copyfile(marker,export/marker.name)
        runtime=read_json(base/config["runtime"])
        gpu_list=devices()
        if len(gpu_list)!=2:
            raise ValueError(f"Expected two named RTX 4090 devices; got {len(gpu_list)}")
        atomic(root/"SUPERVISOR.json",dict(pid=os.getpid(),hostname=os.uname().nodename,
            eligible_gpu_uuids=[u for _,u in gpu_list],machine=config["machine"]))
        plans=[]
        for row in rows:
            key=f"{row['arm']}_{row['seed']}"
            if (root/"receipts"/f"{key}.json").is_file():
                continue
            try:
                proof,m,g=validate_key(base,config,row)
                plans.append((row,proof,m,g))
            except Exception as error:
                atomic(root/"receipts"/f"{key}.json",dict(status="INPUT_BLOCKED",arm=row["arm"],
                    seed=int(row["seed"]),error=repr(error)))
        active={};rejected=set()
        with ThreadPoolExecutor(max_workers=2) as pool:
            while active or plans:
                for u,task in list(active.items()):
                    if task.done():
                        task.result()
                        del active[u]
                visible_busy=busy()
                for index,u in gpu_list:
                    if not plans or u in active or u in rejected or normalize_uuid(u) in visible_busy:
                        continue
                    try:
                        env,_=own_gpu(python,runtime,u)
                    except Exception as error:
                        atomic(root/"receipts"/f"{u}.gpu_failure.json",{"reason":repr(error)})
                        rejected.add(u)
                        continue
                    row,proof,m,g=plans.pop(0)
                    active[u]=pool.submit(fit_one,base,config,row,root,repo,python,u,env,proof,m,g)
                if len(rejected)==len(gpu_list):
                    raise RuntimeError("No compatible GPU on this host")
                if active or plans:
                    time.sleep(15)
        terminal_zip(base,config,root,rows)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    for n in ("base","root","repo","python"):
        p.add_argument(n,type=lambda v:Path(v).resolve())
    a=p.parse_args()
    os.umask(0o077)
    supervise(a.base,a.root,a.repo,a.python)
