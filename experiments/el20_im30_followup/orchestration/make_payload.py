"""Create private machine payloads from the checked source locations.

The inputs are prepared study material. This program does not download,
train, select rows, alter labels or recalculate historical score assignments.
It projects a scoring-only view and opaque row-key index for worker returns.
"""
import argparse
from collections import Counter
import csv
import json
import os
from pathlib import Path
import shutil

from capture_runtime import sha, read_json, dump
from distributed_metrics import component_counts, receipt_id


def copy(path, dest, digest=None, link=False):
    if digest is not None and sha(path)!=digest:
        raise ValueError(f"Frozen bytes differ: {path}")
    dest.parent.mkdir(parents=True,exist_ok=True)
    if dest.exists():
        raise FileExistsError(dest)
    if link:
        os.link(path,dest)
    else:
        shutil.copyfile(path,dest)
    return dest


def private_eval(run, dest):
    dest.mkdir()
    cfg=read_json(run/"preflight/authenticated_context.json")
    all_bench={}
    rows_to_orig={}
    for label,count in (("IMPROVE",7788),("Neo",267)):
        ip=run/"cohorts"/f"{label}_identities.jsonl"
        op=run/"cohorts"/f"{label}_outcomes.jsonl"
        claim=cfg["cohorts"][label]
        assert sha(ip)==claim["identity_sha256"] and sha(op)==claim["outcome_sha256"]
        ids=[json.loads(z) for z in ip.read_text().splitlines()]
        out=[json.loads(z) for z in op.read_text().splitlines()]
        assert len(ids)==len(out)==count
        original=[x["source_id"] for x in ids]
        assert [r["source_id"] for r in out]==original and len(set(original))==count
        aliases=[f"{label}_{i:07d}" for i in range(count)]
        rows_to_orig[label]=dict(aliases=aliases,original=original,identity_sha256=sha(ip))
        ordered_path=dest/f"{label}_identities.jsonl"
        with ordered_path.open("x") as f:
            for alias,r in zip(aliases,ids,strict=True):
                f.write(json.dumps(dict(source_id=alias,peptide=r["peptide"],hla=r["hla"]),sort_keys=True)+"\n")
        field="patient_peptide_component" if label=="IMPROVE" else "cluster_id"
        raw=[r[field] for r in ids]
        counts=Counter(raw)
        ix={"full":list(range(count))}
        if label=="IMPROVE":
            largest=sorted(counts,key=lambda k:(-counts[k],k))[0]
            assert counts[largest]==2475 and len(counts)==38
            ix["largest_component_excluded"]=[i for i,k in enumerate(raw) if k!=largest]
            ix["A0201"]=[i for i,r in enumerate(ids) if r["hla"]=="HLA-A*02:01"]
            assert len(ix["A0201"])==616
        subsets={}
        for key,indices in ix.items():
            groups=[raw[i] for i in indices]
            ordinals={v:f"{i:05}" for i,v in enumerate(sorted(set(groups)))}
            groups=[ordinals[v] for v in groups]
            _, draws=component_counts(groups)
            subsets[key]=dict(indices=indices,components=groups,draws_sha256=receipt_id(draws.tolist()))
        all_bench[label]=dict(ids=aliases,labels=[int(r["label"]) for r in out],populations=subsets,
                              frozen_identity_sha256=sha(ip))
    dump(dest/"bench.json",all_bench)
    paths=list(dest.iterdir())
    dump(dest/"manifest.json",dict(artifacts={p.name:sha(p) for p in paths},
                   handling="Private worker payload; no original IDs or patient/study fields."))
    return rows_to_orig


def payload(args):
    out=args.out
    out.mkdir()
    root=Path(args.public)
    code=root/"experiments/el20_im30_followup/orchestration"
    from subprocess import check_output
    commit=check_output(["git","-C",str(root),"rev-parse","HEAD"],text=True).strip()
    config_dir=args.shared
    cut=read_json(args.cut/"FENCE_ACTIVE.json")["cutover_id"]
    for path in args.shared.glob("*"):
        if path.is_file():copy(path,out/path.name,link=True)
    for script in code.glob("*.py"):
        copy(script,out/"code"/script.name)
    for n in ("start","codex-setup","publish_worker_results","install_environment"):
        copy(code/f"{n}.sh",out/f"{n}.sh")
    copy(root/"experiments/el20_im30_followup/requirements.lock",out/"requirements.lock")
    for path in args.assets.iterdir():
        if path.is_file():
            copy(path,out/"assets"/path.name,link=True)
    for path in args.wheels.glob("*.whl"):
        copy(path,out/"assets/wheels"/path.name,link=True)
    identity=args.machine
    hostdir=args.cut/identity
    data=hostdir/f"INPUTS.{identity}.{cut}.json"
    manifest=read_json(data)
    assets=read_json(hostdir/"SOURCE_FILE_LOCATIONS.json")
    for dest,m in manifest["files"].items():
        copy(Path(assets[dest]),out/"training_preview"/dest,m["sha256"])
    for src in args.eval.iterdir():
        if src.is_file():
            copy(src,out/"evaluation"/src.name,link=True)
    assignment=f"ASSIGN.{identity}.{cut}.tsv"
    copy(args.handoff/assignment,out/assignment)
    copy(data,out/data.name,sha(args.handoff/data.name))
    release=f"DISPATCH_RELEASE.{cut}.json"
    copy(args.handoff/release,out/release)
    host_ready=read_json(out/release)
    for item in (host_ready["fence"],):
        copy(args.handoff/item["file"],out/item["file"],item["sha256"])
    copy(args.guide,out/"THREE_HOST_INSTRUCTIONS.md")
    copy(args.route,out/"ReturnRoute.202612070056.id")
    dump(out/"study.json",dict(batch="202612062305",machine=identity,short="WIN" if identity=="WIN_WSL2" else "SSH",
         assignment=assignment,release=release,release_sha256=sha(out/release),
         runtime="RUNTIME_LOCK.json",runtime_sha256=sha(out/"RUNTIME_LOCK.json"),evaluation_manifest=sha(out/"evaluation/manifest.json"),
         protocol_sha256=host_ready["protocol_sha256"],owner_matrix_sha256=host_ready["ownership_matrix"]["sha256"],
         orchestration_commit=commit,frozen_trainer_commit=host_ready["frozen_source_commit"],
         execution_source_digest=sha(root/"experiments/el20_im30_followup/FROZEN_SOURCE_SHA256.json")))
    checks=out/"PAYLOAD_SHA256SUMS.txt"
    with checks.open("x") as f:
        for p in sorted(out.rglob("*")):
            if p.is_file() and p!=checks:
                f.write(f"{sha(p)}  {p.relative_to(out)}\n")

if __name__=="__main__":
    p=argparse.ArgumentParser()
    sub=p.add_subparsers(dest="mode",required=True)
    e=sub.add_parser("evaluation")
    for name in ("run","dest","private_map"):
        e.add_argument(name,type=Path)
    a=sub.add_parser("worker")
    a.add_argument("machine",choices=("WIN_WSL2","SSH_LINUX"))
    for name in ("out","public","shared","cut","handoff","assets","wheels","eval","guide","route"):
        a.add_argument(name,type=Path)
    args=p.parse_args()
    os.umask(0o077)
    if args.mode=="worker":
        payload(args)
    else:
        dump(args.private_map,private_eval(args.run,args.dest))
