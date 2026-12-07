"""Finish the frozen study from authenticated returned artifacts, without refitting."""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen
import zipfile

from capture_runtime import dump, read_json, sha
from collect_three import expected_files
from coord_cutover import acquire_exclusive

PUBLIC = "https://github.com/hase62/stability-label-curation"
EXPERIMENT = "experiments/el20_im30_followup"
TAG = "el20-im30-all-interventions-v1.0.0"


def run(*args, capture=False):
    return subprocess.run([str(s) for s in args], check=True,
                          text=True,capture_output=capture)


def csv_rows(path, delimiter=","):
    with path.open(newline="",encoding="utf-8-sig") as stream:
        return list(csv.DictReader(stream,delimiter=delimiter))


def write_scores(path, rows, expected_ids, aliases=None):
    if [r["source_id"] for r in rows]!=expected_ids or not all(
        math.isfinite(r["native_logit"]) and 0 <= r["positive_probability"] <= 1 for r in rows
    ):
        raise ValueError("Expected exact original score order")
    with path.open("x") as stream:
        for i,r in enumerate(rows):
            if aliases is not None:
                r={**r,"source_id":aliases[i]}
            stream.write(json.dumps(r,sort_keys=True,allow_nan=False)+"\n")
    return sha(path)


def records(p):
    return [json.loads(r) for r in p.read_text().splitlines()]


def stage(original, collector, target, aliases, owners):
    ready=read_json(collector/"ALL_39_INPUTS_READY.json")
    seal=read_json(original/"preflight/PRETRAINING_PROTOCOL_SEAL.json")
    root=target/"evaluation"
    root.mkdir(parents=True)
    fusion_run="task-2_40-frozen-el-stability-im-evaluation"
    fusion_copy=root.parent/fusion_run
    fusion_copy.mkdir()
    for name in ("prediction_freeze.json","spearmint_native.jsonl","rank_scores.jsonl",
                 "mix_native.jsonl","fusion_scores.jsonl"):
        shutil.copyfile(original.parent/fusion_run/name,fusion_copy/name)
    for path in list(seal["source_hashes"])+list(seal["input_hashes"]):
        p=root/path
        p.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(original/path,p)
    for name in ("cohorts","config","preflight","metrics/historical","metrics/old","reports","logs","scripts"):
        for f in (original/name).iterdir():
            p=root/name/f.name
            p.parent.mkdir(parents=True,exist_ok=True)
            if (p.exists() or not f.is_file() or f.name=="supervisor_status.json" or
                name=="logs" and f.name not in ("contract_tests.log","resume_sentinel.log","s13_recheck_with_path.log")):
                continue
            shutil.copyfile(f,p)
    for name in ("DATA_AND_CHECKPOINT_AUDIT.csv","REPLICATION_MATRIX.csv"):
        shutil.copyfile(original/"metrics"/name,root/"metrics"/name)
    (root/"handoff").mkdir()
    (root/"cache").mkdir()
    (root/"receipts").mkdir()
    epochs=root/"metrics/epochs"; epochs.mkdir()
    pred=root/"private/predictions"; pred.mkdir(parents=True)
    contrib=target/"common_draws"; contrib.mkdir()
    for host,metadata in ready["returns"].items():
        (contrib/host).symlink_to(Path(metadata["branch"])/"fits",target_is_directory=True)
    own=contrib/"COORD_WSL2"; own.mkdir()
    for r in owners:
        host=r["owner"]; key=f"{r['arm']}_{r['seed']}"
        if host=="COORD_WSL2":
            source=original/"private/predictions"
            cp=original/"receipts"
            epoch_dir=original/"metrics/epochs"
        else:
            received=Path(ready["returns"][host]["return"])
            source=received/"private/predictions"
            cp=received/"lineage"
            epoch_dir=received/"epoch_metrics"
        artifact=cp/f"{key}_predictions_frozen.json"
        receipt=read_json(artifact)
        if set(receipt)!=expected_files(key):
            raise ValueError("Expected all four prediction members")
        out={}
        for n,entry in receipt.items():
            cohort=n.removesuffix(".jsonl").rsplit("_",1)[1]
            mapping=aliases[cohort]
            if cohort=="IMPROVE" and entry["n"]!=7788 or cohort=="Neo" and entry["n"]!=267:
                raise ValueError("Unexpected cohort size")
            p=source/n
            if sha(p)!=entry["sha256"]:
                raise ValueError("Raw frozen prediction hash changed")
            if host=="COORD_WSL2":
                if [x["source_id"] for x in records(p)]!=mapping["original"]:
                    raise ValueError("Existing coordinator row order differs")
                shutil.copyfile(p,pred/n)
                out[n]=entry
            else:
                h=write_scores(pred/n,records(p),mapping["aliases"],mapping["original"])
                values=mapping["original"]
                compact=json.dumps(values,sort_keys=True,separators=(",",":"),allow_nan=False)
                out[n]={**entry,"sha256":h,"ordered_source_ID_hash":hashlib.sha256(compact.encode()).hexdigest()}
        dump(root/"receipts"/artifact.name,out)
        done=cp/f"{key}_completed.json"
        if not done.is_file():
            raise ValueError("No endpoint completion receipt")
        shutil.copyfile(done,root/"receipts"/done.name)
        for p in epoch_dir.glob(f"{key}_*.json"):
            dest=epochs/p.name
            if dest.exists():
                raise ValueError("Duplicated epoch artifact")
            shutil.copyfile(p,dest)
    dump(root/"reports/supervisor_status.json",dict(fit_complete=39,last_completed_epoch="All planned endpoints certified",failed=[]))
    return root,contrib


def compare_independent(root, target, mapping, bench, manifest, public_source, python):
    # Run per-fit metrics on the same projected row identifiers as the worker code.
    code=Path(__file__).parent
    from distributed_metrics import summarize
    native=Path(read_json(root/"config/workspace.json")["parent_run"])
    own=target/"common_draws/COORD_WSL2"
    for row in manifest:
        if row["owner"]!="COORD_WSL2":
            continue
        a,s=row["arm"],int(row["seed"])
        key=f"{a}_{s}"
        with tempfile.TemporaryDirectory(dir=target) as t:
            b=Path(t)
            for n in expected_files(key):
                cohort=n.removesuffix(".jsonl").rsplit("_",1)[1]
                alias=mapping[cohort]
                write_scores(b/n,records(root/"private/predictions"/n),alias["original"],alias["aliases"])
            summarize(bench,b,a,s,own/key)
    for seed in (42,123,456):
        with tempfile.TemporaryDirectory(dir=target) as t:
            b=Path(t)
            for r in csv_rows(native/"metrics/FINAL_PREDICTION_MANIFEST.csv"):
                if r["arm"]!="A" or int(r["seed"])!=seed:
                    continue
                p=native/r["path_reference"]
                if sha(p)!=r["SHA256"]:
                    raise ValueError("Baseline reference bytes changed")
                alias=mapping[r["cohort"]]
                n=f"A_{seed}_{r['stage']}_{r['cohort']}.jsonl"
                write_scores(b/n,records(p),alias["original"],alias["aliases"])
            summarize(bench,b,"A",seed,own/f"A_{seed}")
    other=target/"CROSS_HOST_PAIRED_BOOTSTRAP.csv"
    run(python,"-B",code/"merge_draws.py",target/"common_draws",public_source/"FROZEN_CONTRACT.json",
        public_source/"OWNERSHIP.tsv",other)
    central={(r["cohort"],r["population"],r["stage"],r["contrast"],r["metric"]):r
             for r in csv_rows(root/"metrics/new/PAIRED_BOOTSTRAP.csv")}
    differences=[]
    for r in csv_rows(other):
        cohort,pop,stage=r["population"].split("__")
        c=central[cohort,pop,stage,r["contrast"],r["metric"]]
        if c["valid_draws"]!=r["valid_draws"] or c["attempts"]!=r["attempts"]:
            raise ValueError("Draw validity differs in independent CPU checks")
        for new,old in (("delta","mean_delta"),("lower_95","lower_95"),("upper_95","upper_95")):
            error=abs(float(c[old])-float(r[new]))
            differences.append(error)
            if error>1e-12:
                raise ValueError("Distributed intervals disagree with frozen score-level implementation")
    dump(target/"PAIRED_CROSSCHECK.json",dict(status="PASS",values=len(differences),max_abs=max(differences)))


def archive(path, inventory):
    digest={n:sha(p) for n,p in inventory.items()}
    with zipfile.ZipFile(path,"x",zipfile.ZIP_DEFLATED,compresslevel=6) as bundle:
        for name,p in sorted(inventory.items()):
            bundle.write(p,name)
        bundle.writestr("SHA256SUMS.txt","".join(f"{h}  {n}\n" for n,h in sorted(digest.items())))
    with tempfile.TemporaryDirectory(dir=path.parent) as t,zipfile.ZipFile(path) as bundle:
        assert bundle.testzip() is None and set(bundle.namelist())==set(digest)|{"SHA256SUMS.txt"}
        bundle.extractall(t)
        if any(sha(Path(t)/n)!=h for n,h in digest.items()):
            raise ValueError("Archive verification failed")
    return {"bytes":path.stat().st_size,"sha256":sha(path),"files":len(inventory)+1}


def publish_and_deliver(a, root, target, public_source, owners):
    bundles=root/"handoff/final"
    excel=target/"public_release"
    excel.mkdir()
    for folder in ("metrics","figures","historical"):
        dest=excel/folder
        dest.mkdir()
        for p in (bundles/folder).iterdir():
            if p.suffix in (".csv",".pdf"):
                if p.suffix==".csv":
                    with p.open(newline="",encoding="utf-8-sig") as f:
                        header=set(next(csv.reader(f)))
                    if header&{"peptide","patient","sample","source_id","label","positive_probability"}:
                        raise ValueError("Private columns detected in publication")
                shutil.copyfile(p,dest/p.name)
    for n in ("REPLICATION_FINAL_STATUS.csv","BLOCKS_AND_DEVIATIONS.csv","MANUSCRIPT_MATERIALS_EN.md","REPORT_JA.md"):
        shutil.copyfile(bundles/n,excel/n)
    for n in ("CROSS_HOST_PAIRED_BOOTSTRAP.csv","PAIRED_CROSSCHECK.json"):
        shutil.copyfile(target/n,excel/n)
    index=[]
    for p in sorted((excel/"figures").glob("*.pdf")):
        src="FOREST_AP_SOURCE.csv" if p.name.startswith("FOREST") else "LEARNING_CURVES_SOURCE.csv"
        index.append((p.name,src))
    with (excel/"FIGURES.tsv").open("x") as stream:
        stream.write("figure\tsource_csv\n"+"".join(f"figures/{p}\tfigures/{s}\n" for p,s in index))
    checkout=target/"public_main"
    run("git","clone","--quiet",PUBLIC+".git",checkout)
    work=checkout/EXPERIMENT/"results"
    shutil.copytree(excel,work)
    readme=checkout/EXPERIMENT/"README.md"
    with readme.open("a") as f:
        f.write("\n## Completed results\n\n[Aggregate tables and intervals](results/metrics/PAIRED_BOOTSTRAP.csv), "
                "[figure index and source tables](results/FIGURES.tsv), and "
                "[independent paired CPU reconciliation](results/PAIRED_CROSSCHECK.json).\n")
    uid=run("gh","api","user","--jq",".id",capture=True).stdout.strip()
    cmd=["git","-C",checkout,"-c","user.name=hase62","-c",f"user.email={uid}+hase62@users.noreply.github.com"]
    run(*cmd,"add","-f",work)
    run(*cmd,"add",readme)
    run(*cmd,"diff","--cached","--check")
    run(*cmd,"commit","-m","Publish integrated EL20 IM30 intervention results")
    commit=run(*cmd,"rev-parse","HEAD",capture=True).stdout.strip()
    tag=TAG
    for revision in range(20):
        tag=TAG if not revision else f"el20-im30-all-interventions-v1.0.{revision}"
        if not run(*cmd,"ls-remote","origin",f"refs/tags/{tag}",capture=True).stdout:
            break
    else:
        raise ValueError("No unused publication tag")
    run(*cmd,"tag","-a",tag,"-m","Frozen three-host EL20 IM30 comparison")
    run(*cmd,"-c","credential.helper=","-c","credential.helper=!gh auth git-credential",
        "push","--atomic","origin","HEAD:refs/heads/main",f"refs/tags/{tag}")
    ref=run(*cmd,"ls-remote","origin",f"refs/tags/{tag}^{{}}",capture=True).stdout.split()
    if ref[0]!=commit:
        raise ValueError("The public Git tag does not resolve to the final commit")
    base=f"https://raw.githubusercontent.com/hase62/stability-label-curation/{commit}/{EXPERIMENT}"
    for p in (readme,work/"FIGURES.tsv",work/"metrics/PAIRED_BOOTSTRAP.csv"):
        url=f"{base}/{p.relative_to(checkout/EXPERIMENT).as_posix()}"
        with urlopen(url,timeout=40) as response:
            if hashlib.sha256(response.read()).hexdigest()!=sha(p):
                raise ValueError("Anonymous public artifact differs")
    release_asset=target/"EL20_IM30_Results_and_Recheck.zip"
    public_inventory={p.relative_to(excel).as_posix():p for p in excel.rglob("*") if p.is_file()}
    for directory,names in ((public_source/"orchestration",("distributed_metrics.py","merge_draws.py")),
                            (public_source,("README.md","OWNERSHIP.tsv","FROZEN_CONTRACT.json"))):
        for n in names:
            public_inventory["reproduction/"+n]=directory/n
    for host in ("WIN_WSL2","SSH_LINUX","COORD_WSL2"):
        for p in (target/"common_draws"/host).glob("*/*"):
            if p.name in ("metrics.json","draw_metrics.npz"):
                public_inventory[f"returns/{host}/{p.parent.name}/{p.name}"]=p
    proof=archive(release_asset,public_inventory)
    tag_url=f"{PUBLIC}/tree/{tag}"
    release_url=f"{PUBLIC}/releases/tag/{tag}"
    direct=f"{PUBLIC}/releases/download/{tag}/{release_asset.name}"
    run("gh","release","create",tag,release_asset,"--repo","hase62/stability-label-curation",
        "--verify-tag","--title",f"EL20→IM30 follow-up {tag}","--notes",
        f"Frozen commit: {commit}\n\nAsset SHA-256: {proof['sha256']}\n\nThe asset contains aggregates, per-fit metric draws, and a paired recheck procedure. See the versioned reproduction guide for controlled inputs.")
    with urlopen(direct,timeout=120) as response:
        release_hash=hashlib.file_digest(response,"sha256").hexdigest()
    if release_hash!=proof["sha256"]:
        raise ValueError("Anonymous release asset differs")
    stamp=datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d%H%M")
    result=a.downloads/f"Paper_Result.{stamp}"
    result.mkdir()
    url_file=target/"PUBLIC_TAG.md"
    url_file.write_text(f"# Frozen published follow-up\n\n- Commit: `{commit}`\n- Tag: {tag_url}\n"
                        f"- Release: {release_url}\n- Asset SHA-256: `{proof['sha256']}`\n")
    delivered={}
    for host,short in (("COORD_WSL2","COORD"),("WIN_WSL2","WIN"),("SSH_LINUX","SSH")):
        path=target/f"Paper_{short}.{stamp}.zip"
        inventory={"PUBLIC_TAG.md":url_file}
        if short=="COORD":
            inventory.update({p.relative_to(excel).as_posix():p for p in excel.rglob("*") if p.is_file()})
            inventory["author_original/"+a.manuscript.name]=a.manuscript
        else:
            branch=Path(read_json(a.collector/"ALL_39_INPUTS_READY.json")["returns"][host]["branch"])
            inventory["FETCHED_RESULT_MANIFEST.json"]=branch/"FETCHED.json"
        inventory["OWNERSHIP.tsv"]=public_source/"OWNERSHIP.tsv"
        select=target/f"{short}_METRICS_BY_SEED.csv"
        keys={(r["arm"],r["seed"]) for r in owners if r["owner"]==host}
        rows=[r for r in csv_rows(root/"metrics/new/MATCHED_METRICS_BY_SEED.csv") if (r["arm"],r["seed"]) in keys]
        with select.open("x",newline="") as f:
            w=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator="\n")
            w.writeheader();w.writerows(rows)
        inventory["HOST_METRICS_BY_SEED.csv"]=select
        item=archive(path,inventory)
        dest=result/path.name
        shutil.copyfile(path,dest)
        assert sha(dest)==item["sha256"]
        with zipfile.ZipFile(dest) as z:
            assert z.testzip() is None
        delivered[short]={**item,"name":dest.name}
    dump(target/"PUBLICATION_AND_PAPER_VERIFICATION.json",dict(commit=commit,tag=tag,tag_url=tag_url,
        release_url=release_url,asset_url=direct,release_sha256=release_hash,downloads=str(result),papers=delivered))


def main(a):
    seal=read_json(a.run/"preflight/PRETRAINING_PROTOCOL_SEAL.json")
    public_source=a.code
    if sha(a.manuscript)!="390237974c0795e32474d4c6fa7231535da4eae0998ccfbb06e01ae7cce564e6":
        raise ValueError("Unexpected original author manuscript")
    if sha(a.run/"config/02_EXPERIMENT_CONTRACT.json")!=seal["contract_sha256"]:
        raise ValueError("The run no longer matches the frozen scientific contract")
    a.target.mkdir(parents=True,exist_ok=True)
    with acquire_exclusive(a.target/"integration.lock"):
        owners=csv_rows(public_source/"OWNERSHIP.tsv","\t")
        mapped=read_json(a.aliases)
        root,contrib=stage(a.run,a.collector,a.target,mapped,owners)
        run(a.cpu,"-B","-u",root/"scripts/evaluate_followup.py","--mode","new")
        if read_json(root/"metrics/new/EVALUATION_RECEIPT.json")["new_fits_evaluated"]!=39:
            raise ValueError("Evaluation did not cover 39 exact keys")
        compare_independent(root,a.target,mapped,a.bench,owners,public_source,sys.executable)
        render_dump=a.target/"render_export"; render_dump.mkdir()
        run(a.renderer,"-B","-u","-c",
            "import sys;sys.path.insert(0,sys.argv[1]);import finalize_followup as f;"
            "f.W['windows_output_folder']=sys.argv[2];f.assemble('final')",
            root/"scripts",render_dump)
        publish_and_deliver(a,root,a.target,public_source,owners)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    for n in ("run","collector","code","aliases","bench","cpu","renderer","manuscript","downloads","target"):
        p.add_argument(n,type=Path)
    main(p.parse_args())
