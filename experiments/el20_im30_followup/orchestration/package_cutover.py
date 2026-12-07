"""Assemble only the original frozen inputs required by each fixed owner."""
import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import tarfile

from capture_runtime import dump, read_json, sha
from coord_dispatch import table
from prepare_worker import scope_for
from stage_inputs import FILTERS, TM

HOSTS=("WIN_WSL2","SSH_LINUX")

def serialize(value):
    return (json.dumps(value,ensure_ascii=False,indent=2,sort_keys=True)+"\n").encode()

def add_tar(path, files, texts):
    expected={}
    with tarfile.open(path,"x",format=tarfile.PAX_FORMAT) as handle:
        for name, source, digest in sorted(files):
            if source.is_symlink() or sha(source)!=digest:
                raise ValueError(f"Frozen source changed: {name}")
            info=tarfile.TarInfo(name)
            info.mode=0o600
            info.size=source.stat().st_size
            with source.open("rb") as stream:
                handle.addfile(info,stream)
            expected[name]=digest
        for name, content in sorted(texts.items()):
            info=tarfile.TarInfo(name)
            info.mode=0o600
            info.size=len(content)
            handle.addfile(info,io.BytesIO(content))
            expected[name]=hashlib.sha256(content).hexdigest()
        sums="".join(f"{h}  {n}\n" for n,h in sorted(expected.items())).encode()
        info=tarfile.TarInfo("SUPPLEMENT_SHA256SUMS.txt")
        info.mode=0o600
        info.size=len(sums)
        handle.addfile(info,io.BytesIO(sums))
        expected[info.name]=hashlib.sha256(sums).hexdigest()
    with tarfile.open(path) as handle:
        assert len(handle.getmembers())==len(expected) and set(handle.getnames())==set(expected)
        for item in handle:
            assert item.isfile() and not PurePosixPath(item.name).is_absolute() and ".." not in PurePosixPath(item.name).parts
            with handle.extractfile(item) as stream:
                assert hashlib.file_digest(stream,"sha256").hexdigest()==expected[item.name]
    h=sha(path)
    path.with_name(path.name+".sha256").write_text(f"{h}  {path.name}\n")
    return dict(filename=path.name,bytes=path.stat().st_size,sha256=h,members=len(expected),wsl_path=str(path))

def make_lookup(run, prior, projections, needed_tm):
    by={}
    texts={}
    index=read_json(prior/"private/SOURCE_INPUT_LOCATIONS.json")
    gate=read_json(run/"preflight/TM_FINAL_GATE.json")
    if gate["status"]!="PASS":
        raise ValueError("Tm provenance status is no longer PASS")
    seed_mapping={int(k):v for k,v in gate["seed_map"].items()}
    inverse={v:k for k,v in seed_mapping.items()}
    for row in index:
        s,r=row["scope"],row["destination"]
        if s.startswith("assigned_Tm_only"):
            if s.startswith("assigned_Tm_only:"):
                armseed=int(s.split(":")[1])
                if armseed not in needed_tm:
                    continue
                dest=f"conditional/tm_{armseed}/{r}"
                group=f"tm:{armseed}"
            else:
                name=Path(r).name
                if name.startswith(("targets_","orders_")):
                    armseed=inverse[int(name.rsplit("_",1)[1].split(".")[0])]
                    if armseed not in needed_tm:
                        continue
                    dest=f"conditional/tm_{armseed}/tm/inputs/{name}"
                    group=f"tm:{armseed}"
                    if name.startswith("targets_"):
                        src=Path(row["source"])
                        assert sha(src)==row["sha256"]
                        original=read_json(src)
                        subset={k:original[k] for k in sorted(needed_tm[armseed])}
                        blob=serialize(subset)
                        projection=projections/(str(armseed)+"_"+name)
                        projection.write_bytes(blob)
                        assert read_json(projection)==subset
                        by[dest]=dict(scope=group,root_path=dest,sha256=sha(projection),bytes=len(blob),
                            source=str(projection),original_sha256=row["sha256"],delivery="HOLD_TM",
                            role="projected_Tm_target_subset")
                        continue
                else:
                    mid="inputs/" if name=="training.jsonl" else ""
                    dest=f"conditional/tm_common/tm/{mid}{name}"
                    group="tm:common"
            delivery="HOLD_TM"
        else:
            group=s
            dest=("common/" if s=="common_training" else "conditional/"+s.replace(":","_")+"/")+r
            delivery="TEACHER" if s.startswith(("filter:","rank_seed:")) else "SAMPLER"
        path=Path(row["staged"] or row["source"])
        by[dest]=dict(scope=group,root_path=dest,sha256=row["sha256"],bytes=row["bytes"],source=str(path),
                      original_sha256=row["sha256"],delivery=delivery,role=row["role"])
    return by,{"optimizer":gate["optimizer"],"seed_map":seed_mapping,"parent_gate_sha256":sha(run/"preflight/TM_FINAL_GATE.json")}

def read_core(handoff, short):
    name=f"Study_Worker_{short}.202612062305.tar"
    path=handoff/name
    href=path.with_name(path.name+".sha256").read_text().split()
    assert href==[sha(path),name]
    with tarfile.open(path) as handle:
        core={n.removeprefix("training_preview/") for n in handle.getnames() if n.startswith("training_preview/")}
    return core, href[0]

def run(args):
    out,run,prior,handoff=args.out,args.run,args.prior,args.handoff
    owners=table(out/"OWNER_MATRIX.tsv")
    fence=read_json(out/"FENCE_ACTIVE.json")
    assert sha(out/"OWNER_MATRIX.tsv")==fence["owners_sha256"]
    for host,short in zip(HOSTS,("WIN","SSH"),strict=True):
        host_out=out/host
        host_out.mkdir(exist_ok=False)
        assigned=[r for r in owners if r["owner"]==host]
        assert len(assigned)==15
        tm={}
        for r in assigned:
            if r["arm"] in TM:
                tm.setdefault(int(r["seed"]),set()).add(r["arm"])
        core,core_sha=read_core(handoff,short)
        pool, tm_meta=make_lookup(run,prior,host_out,tm)
        all_items={}
        keys={}
        for r in assigned:
            arm,seed=r["arm"],int(r["seed"])
            scopes=({"common_training","tm:common",f"tm:{seed}",f"schedule:{seed}:IM"}
                    if arm in TM else scope_for(arm,seed))
            selected=sorted((v for v in pool.values() if v["scope"] in scopes),key=lambda v:v["root_path"])
            assert {item["scope"] for item in selected}==scopes
            paths=[]
            for item in selected:
                name=item["root_path"]
                if name in core:
                    item=dict(item,delivery="CORE")
                all_items[name]=item
                paths.append(name)
            key=f"{arm}_{seed}"
            frozen=[{k:all_items[p][k] for k in ("root_path","sha256","bytes")} for p in paths]
            keys[key]=dict(arm=arm,seed=seed,queue_order=int(r["queue_order"]),scopes=sorted(scopes),
                           paths=paths,input_sha256=hashlib.sha256(serialize(frozen)).hexdigest())
        artifact_groups={}
        cut=fence["cutover_id"]
        info={
            "SAMPLER":"Pinned A receipts projected before this cutover. No external evaluation rows.",
            "TEACHER":"Internal staging. Verify derived Teacher/mask transfer terms before export.",
            "HOLD_TM":"Internal staging. Verify Jappe input terms and authorized recipient of the matched A EL20 parent before export.",
        }
        for category in info:
            subset=[v for v in all_items.values() if v["delivery"]==category]
            if not subset:
                continue
            archive=host_out/f"{category}.{host}.{cut}.tar"
            files=[("training_preview/"+v["root_path"],Path(v["source"]),v["sha256"]) for v in subset]
            text={f"INFO_{category}.txt":(info[category]+"\n").encode()}
            artifact_groups[category]=add_tar(archive,files,text)
        manifest=dict(host_id=host,cutover_id=cut,core_sha256=core_sha,keys=keys,tm=tm_meta,
                      files={p:{k:v for k,v in value.items() if k!="source"} for p,value in sorted(all_items.items())},
                      artifacts={k:{p:w for p,w in v.items() if p!="wsl_path"} for k,v in artifact_groups.items()})
        dump(host_out/f"INPUTS.{host}.{cut}.json",manifest)
        dump(host_out/"ARTIFACT_LOCATIONS.json",artifact_groups)
        dump(host_out/"SOURCE_FILE_LOCATIONS.json",{k:v["source"] for k,v in all_items.items()})
        print(host,len(assigned),{g:artifact_groups[g]["bytes"] for g in artifact_groups},flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    for field in ("run","out","prior","handoff"):
        p.add_argument(field,type=Path)
    args=p.parse_args()
    os.umask(0o077)
    run(args)
