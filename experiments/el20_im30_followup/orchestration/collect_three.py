"""Receive private worker returns and cross-check the public per-fit summaries."""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
import zipfile

from capture_runtime import dump, read_json, sha
from coord_cutover import acquire_exclusive

BATCH = "202612062305"
STAMP = "202612070056"
PUBLIC = "https://github.com/hase62/stability-label-curation.git"
ROLES = {"WIN":"WIN_WSL2","SSH":"SSH_LINUX"}


def atom(path, obj):
    p=path.with_suffix(".tmp")
    p.write_text(json.dumps(obj,indent=2,sort_keys=True)+"\n")
    p.replace(path)


def expected_files(prefix):
    return {f"{prefix}_{stage}_{cohort}.jsonl" for stage in ("EL20","IM30")
            for cohort in ("IMPROVE","Neo")}


def returned(directory, role, owners, protocol, owner_sha, release_sha, bench, dest):
    sidecar=directory/f"Return_{role}.{STAMP}.sha256"
    if not sidecar.is_file():
        return None
    match=re.fullmatch(rf"([a-f0-9]{{64}})  (Return_{role}\.[0-9]{{12}}\.zip)\n",
                       sidecar.read_text())
    if not match:
        raise ValueError("Malformed private return receipt")
    digest,name=match.groups()
    archive=directory/name
    if not archive.is_file() or sha(archive)!=digest:
        return None
    target=dest/digest
    if (target/"RECEIVED.json").is_file():
        return target
    if target.exists():
        raise ValueError("Partial previous receipt requires review")
    with zipfile.ZipFile(archive) as z:
        members=z.namelist()
        if len(members)!=len(set(members)) or z.testzip():
            raise ValueError("ZIP member duplicates or CRC failure")
        m=json.loads(z.read("RETURN_MANIFEST.json"))
        actual={f"{r['arm']}_{r['seed']}":r for r in m["keys"]}
        if (m["machine"],m["batch"],m["owner_matrix_sha256"],m["protocol_sha256"],m["release_sha256"])!=(
            ROLES[role],BATCH,owner_sha,protocol,release_sha) or len(m["keys"])!=15 or set(actual)!=owners:
            raise ValueError("Private receipt owner or key mismatch")
        artifact_sha=m["artifacts"]
        if set(members)!=(set(artifact_sha)|{"RETURN_MANIFEST.json"}):
            raise ValueError("Undeclared ZIP files")
        for p,h in artifact_sha.items():
            if Path(p).name in (".","..") or not re.fullmatch(r"(?:receipts|lineage|epoch_metrics|fits/[A-Za-z0-9_]+|private/predictions)/[A-Za-z0-9_.-]+",p):
                raise ValueError("Unexpected ZIP path")
            with z.open(p) as stream:
                if hashlib.file_digest(stream,"sha256").hexdigest()!=h:
                    raise ValueError("Member SHA-256 mismatch")
        for prefix,rec in actual.items():
            if rec["status"]!="COMPLETE":
                continue
            scores=json.loads(z.read(f"lineage/{prefix}_predictions_frozen.json"))
            if set(scores)!=expected_files(prefix) or set(rec["score_hashes"])!=set(scores):
                raise ValueError("Incomplete prediction receipt")
            for n,info in scores.items():
                cohort=n.removesuffix(".jsonl").rsplit("_",1)[1]
                ids=bench[cohort]["ids"]
                name=f"private/predictions/{n}"
                if not (artifact_sha[name]==info["sha256"]==rec["score_hashes"][n] and
                        info["n"]==len(ids) and not info["outcomes_accessed"]):
                    raise ValueError("Prediction receipt mismatch")
                rows=[json.loads(line) for line in z.read(name).splitlines()]
                if [r["source_id"] for r in rows]!=ids or any(not 0<=r["positive_probability"]<=1 for r in rows):
                    raise ValueError("Returned score alignment differs")
        target.mkdir(parents=True,mode=0o700)
        z.extractall(target)
    dump(target/"RECEIVED.json",dict(sha256=digest,records=len(actual),complete=sum(
                r["status"]=="COMPLETE" for r in actual.values()),zip=archive.name))
    return target


def branch_checkout(root, role, owners, protocol, owner_sha, release_sha):
    ref=f"refs/heads/results/el20-im30-{role.lower()}"
    completed=subprocess.run(["git","ls-remote",PUBLIC,ref],capture_output=True,text=True,
                             check=True,timeout=30)
    if not completed.stdout.strip():
        return None
    commit, name=completed.stdout.split()
    if name!=ref or not re.fullmatch("[0-9a-f]{40}",commit):
        raise ValueError("Unexpected result ref")
    dest=root/role/commit
    if (dest/"FETCHED.json").is_file():
        return dest
    if dest.exists():
        raise ValueError("Previously fetched branch did not validate")
    # Fetch into an independent audit clone, never the worker or training checkout.
    checkout=root/"git"
    if not checkout.exists():
        subprocess.run(["git","clone","--quiet","--bare","--filter=blob:none",PUBLIC,str(checkout)],check=True,timeout=180)
    subprocess.run(["git","-C",str(checkout),"fetch","--quiet","origin",ref],check=True,timeout=180)
    head=subprocess.check_output(["git","-C",str(checkout),"rev-parse","FETCH_HEAD"],text=True).strip()
    if commit!=head:
        return None
    prefix=f"worker_results/{role.lower()}"
    def file(name):
        return subprocess.check_output(["git","-C",str(checkout),"show",f"{commit}:{prefix}/{name}"],
                                       timeout=90)
    info=json.loads(file("RESULTS_MANIFEST.json"))
    fitrows={f"{r['arm']}_{r['seed']}":r for r in info["results"]}
    if (info["machine"],info["batch"],info["owner_matrix_sha256"],info["protocol_sha256"],info["input_release_sha256"])!=(
        ROLES[role],BATCH,owner_sha,protocol,release_sha) or set(fitrows)!=owners or len(info["results"])!=15:
        raise ValueError("Public result ownership differs")
    staging=dest.with_name("pending."+commit)
    staging.mkdir(parents=True,mode=0o700)
    for key,data in fitrows.items():
        if data["status"]!="COMPLETE":
            continue
        out=staging/"fits"/key
        out.mkdir(parents=True)
        for n in ("metrics.json","draw_metrics.npz"):
            (out/n).write_bytes(file(f"fits/{key}/{n}"))
        m=read_json(out/"metrics.json")
        if m["draws_artifact_sha256"]!=sha(out/"draw_metrics.npz"):
            raise ValueError("Public common-draw artifact hash differs")
    dump(staging/"FETCHED.json",dict(commit=commit,manifest=info))
    staging.rename(dest)
    return dest


def same_summaries(archive, branch):
    for p in (archive/"fits").glob("*/*"):
        result=branch/"fits"/p.parent.name/p.name
        if sha(p)!=sha(result):
            raise ValueError(f"Private and public aggregate bytes differ: {p.parent.name}/{p.name}")


def main(a):
    release=read_json(a.release)
    owner_sha=sha(a.owners)
    if owner_sha!=release["ownership_matrix"]["sha256"]:
        raise ValueError("Ownership matrix digest mismatch")
    with a.owners.open(newline="") as f:
        owners=list(csv.DictReader(f,delimiter="\t"))
    groups={host:{f"{r['arm']}_{r['seed']}" for r in owners if r["owner"]==host}
            for host in ["COORD_WSL2","WIN_WSL2","SSH_LINUX"]}
    if list(map(len,groups.values()))!=[9,15,15] or len(set.union(*groups.values()))!=39:
        raise ValueError("Owner scopes are not 9/15/15")
    a.output.mkdir(parents=True,exist_ok=True)
    bench=read_json(a.bench)
    with acquire_exclusive(a.output/"receiver.lock"):
        while True:
            status={}
            locations={}
            for role,host in ROLES.items():
                rec=groups[host],release["protocol_sha256"],owner_sha,sha(a.release)
                directory=a.sync/role
                status[role]={"route_ack":(directory/f"Online_{role}.{STAMP}.txt").is_file()}
                try:
                    ret=returned(directory,role,*rec,bench,a.output/"returned"/host)
                    branch=branch_checkout(a.output/"branches",role,*rec)
                    if branch:
                        status[role]["branch_commit"]=read_json(branch/"FETCHED.json")["commit"]
                    if ret:
                        seen=read_json(ret/"RECEIVED.json")
                        status[role]["verified_private_return"]=seen
                        if branch:
                            same_summaries(ret,branch)
                            status[role]["private_public_agreement"]="PASS"
                        if seen["complete"]==15 and branch:
                            locations[host]={"return":str(ret),"branch":str(branch)}
                except (OSError,KeyError,ValueError,zipfile.BadZipFile,subprocess.SubprocessError) as e:
                    status[role]["blocker"]=f"{e.__class__.__name__}: {e}"
            local=sorted(k for k in groups["COORD_WSL2"] if
                         (a.run/"receipts"/f"{k}_completed.json").is_file() and
                         (a.run/"receipts"/f"{k}_predictions_frozen.json").is_file())
            status["COORD_WSL2"]={"completed_keys":local}
            atom(a.output/"STATUS.json",status)
            if len(locations)==2 and len(local)==9:
                atom(a.output/"ALL_39_INPUTS_READY.json",dict(returns=locations,local=local))
                return
            if a.once:
                return
            time.sleep(60)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    for n in ("owners","release","bench","run","sync","output"):
        p.add_argument(n,type=Path)
    p.add_argument("--once",action="store_true")
    main(p.parse_args())
