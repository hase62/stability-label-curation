"""Integrate the public per-fit metric arrays and local COORD predictions."""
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
import tempfile
import time

from capture_runtime import dump, read_json, sha
from collect_three import PUBLIC, ROLES, branch_checkout, expected_files, remote_sha
from coord_cutover import acquire_exclusive
from distributed_metrics import receipt_id, summarize
from merge_draws import evaluate, read_fit
from local_worker_handoff import author_zip, copy_checked

RESULTS = "experiments/el20_im30_followup/results"
COORD = "COORD_WSL2"


def csv_rows(path, delimiter=","):
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f, delimiter=delimiter))


def table(path, rows):
    with path.open("x", newline="") as f:
        keys = list(dict.fromkeys(k for r in rows for k in r))
        writer = csv.DictWriter(f, fieldnames=keys, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def status(path, obj):
    p = path.with_suffix(".pending")
    p.write_text(json.dumps(obj, sort_keys=True, indent=2)+"\n")
    p.replace(path)


def validate_benchmark(bench, contract):
    expected = {}
    for name, values in bench.items():
        cohort = contract["cohorts"][name]
        assert len(values["ids"]) == len(values["labels"]) == cohort["n"]
        assert sum(values["labels"]) == cohort["positives"]
        assert values["frozen_identity_sha256"] == cohort["identity_sha256"]
        required = {"full", "largest_component_excluded", "A0201"} if name == "IMPROVE" else {"full"}
        assert set(values["populations"]) == required
        for pop, scope in values["populations"].items():
            indices = scope["indices"]
            assert len(indices) == len(scope["components"]) == len(set(indices))
            assert all(0 <= i < cohort["n"] for i in indices)
            for stage in ("EL20", "IM30"):
                key = f"{name}__{pop}__{stage}"
                expected[key] = dict(cohort=name, population=pop, stage=stage, n=len(indices),
                    positive=sum(values["labels"][i] for i in indices), columns=["AP","AUROC"],
                    ordered_cohort_sha256=cohort["identity_sha256"], draws_sha256=scope["draws_sha256"])
    return expected


def validate_result_fits(fits, expected, assignments):
    for key, (host, rows, arrays) in fits.items():
        if assignments.get(key) != host or set(rows) != set(expected):
            raise ValueError(f"Incorrect owner or population coverage for {key}")
        for name, wanted in expected.items():
            row = rows[name]
            if any(row[field] != v for field, v in wanted.items()):
                raise ValueError(f"Frozen cohort or draw signature differs for {key}, {name}")
            if set(row["point"]) != {"AP", "AUROC", "PPV10", "PPV20"}:
                raise ValueError(f"Point metric columns differ for {key}")
            if any(v is None or not math.isfinite(v) or not 0 <= v <= 1 for v in row["point"].values()):
                raise ValueError(f"Invalid point statistic for {key}")
            vec = arrays[name]
            if ((vec < -1e-12) | (vec > 1+1e-12)).any():
                raise ValueError(f"Invalid saved draws for {key}")


def local_predictions(run, parent, arm, seed):
    prefix = f"{arm}_{seed}"
    if arm == "A":
        entries = {f"A_{seed}_{r['stage']}_{r['cohort']}.jsonl":
                   (parent/r["path_reference"], r["SHA256"], None)
                   for r in csv_rows(parent/"metrics/FINAL_PREDICTION_MANIFEST.csv")
                   if r["arm"] == "A" and int(r["seed"]) == seed}
    else:
        receipt = read_json(run/"receipts"/f"{prefix}_predictions_frozen.json")
        entries = {name:(run/"private/predictions"/name, row["sha256"], row) for name,row in receipt.items()}
    if set(entries) != expected_files(prefix):
        raise ValueError(f"Missing/extra local score output for {prefix}")
    return entries


def local_summary(run, parent, arm, seed, bench, mapping, out):
    entries = local_predictions(run, parent, arm, seed)
    if (out/"SOURCE_HASHES.json").is_file():
        if read_json(out/"SOURCE_HASHES.json") != {name:h for name,(_,h,_) in entries.items()}:
            raise ValueError(f"Local frozen score receipt changed for {arm} {seed}")
        return
    with tempfile.TemporaryDirectory(prefix=".local-", dir=out.parent) as tmp:
        root = Path(tmp)
        for name, (src, digest, record) in entries.items():
            key = name.removesuffix(".jsonl").rsplit("_",1)[1]
            m = mapping[key]
            if sha(src) != digest:
                raise ValueError(f"Existing score hash differs for {name}")
            if record and (record["ordered_source_ID_hash"] != receipt_id(m["original"]) or record["outcomes_accessed"]):
                raise ValueError(f"Existing score receipt row order or boundary differs for {name}")
            rows = [json.loads(r) for r in src.read_text().splitlines()]
            if [r["source_id"] for r in rows] != m["original"] or len(m["aliases"]) != len(rows):
                raise ValueError(f"Local row order differs for {name}")
            with (root/name).open("x") as stream:
                for row, alias in zip(rows, m["aliases"], strict=True):
                    stream.write(json.dumps({**row,"source_id":alias}, sort_keys=True, allow_nan=False)+"\n")
        summarizes = root/"summaries"
        summarize(bench, root, arm, seed, summarizes)
        dump(summarizes/"SOURCE_HASHES.json", {name:h for name,(_,h,_) in entries.items()})
        summarizes.rename(out)


def evaluate_and_render(code, target, artifacts, fits, provenance, renderer):
    folder = target/"REPORT"
    folder.mkdir()
    evaluate(artifacts, code/"FROZEN_CONTRACT.json", code/"OWNERSHIP.tsv", folder/"PAIRED_BOOTSTRAP.csv")
    rows = []
    for (arm, seed), (host, populations, _) in sorted(fits.items()):
        for p in populations.values():
            rows.append(dict(arm=arm, seed=seed, host=host, cohort=p["cohort"],
                        population=p["population"], stage=p["stage"], n=p["n"], positive=p["positive"], **p["point"]))
    table(folder/"MATCHED_METRICS_BY_SEED.csv", rows)
    table(folder/"SELECTED_EXECUTION_SOURCES.csv", provenance["selected_keys"])
    table(folder/"DUPLICATE_COMPARISON.csv", provenance["duplicates"] or [
          {"status":"NO_DUPLICATES_AVAILABLE_AT_SELECTION"}])
    shutil.copyfile(code/"OWNERSHIP.tsv", folder/"OWNERSHIP.tsv")
    dump(folder/"VERIFIED_BRANCH_INPUTS.json", provenance)
    p = csv_rows(folder/"PAIRED_BOOTSTRAP.csv")
    source = []
    for r in p:
        cohort, population, stage = r["population"].split("__")
        if r["metric"] == "AP" and (population == "full" or (population == "A0201" and r["contrast"] == "T-P")):
            source.append({**r, "cohort":cohort, "population":population, "stage":stage})
    table(folder/"FOREST_AP_SOURCE.csv",source)
    curve_rows = []
    for host, entry in provenance["branches"].items():
        branch = "WIN" if host == "WIN_WSL2" else "SSH"
        path = target/"remote"/branch/entry["commit"]/"LEARNING_CURVES.csv"
        if path.is_file():
            allowed = {(r["arm"],str(r["seed"])) for r in csv_rows(code/"OWNERSHIP.tsv","\t") if r["owner"]==host}
            for r in csv_rows(path):
                if set(r)!={"arm","seed","stage","epoch","train_update_BCE","validation_AP",
                   "validation_AUROC","macro_HLA_AP","IM_full_fit_BCE","weighted_BCE","wall_seconds"}:
                    raise ValueError(f"Unexpected public epoch fields from {host}")
                if (r["arm"],r["seed"]) not in allowed:
                    raise ValueError(f"Unexpected public epoch key from {host}")
                for key,value in r.items():
                    if key not in {"arm","stage"} and value and not math.isfinite(float(value)):
                        raise ValueError(f"Unexpected public epoch value from {host}")
                if r["stage"] not in {"EL","IM","TM","Tm"}:
                    raise ValueError(f"Unexpected public epoch stage from {host}")
                curve_rows.append({"host":host,**r})
    if curve_rows:
        table(folder/"WORKER_LEARNING_CURVES_SOURCE.csv",curve_rows)
    if renderer is not None:
        subprocess.run([str(renderer),"-B",str(Path(__file__).with_name("plot_light_results.py")),str(folder)],
                       check=True,env=dict(os.environ,MPLBACKEND="Agg"))
    links = ["# Three-host aggregate results", "",
             "AP and AUROC contrasts pair seeds and use 10,000 common component draws.",
             "The intervals are conditional on these trained fits and the frozen evaluation cohorts.",
             "", "- `MATCHED_METRICS_BY_SEED.csv` contains the point estimates.",
             "- `PAIRED_BOOTSTRAP.csv` contains the paired mean contrasts and intervals.",
             "- `FOREST_AP_SOURCE.csv` is the figure source.",
             "- `VERIFIED_BRANCH_INPUTS.json` pins both result branches and their metric artifact hashes.",
             "", "Row-level scores, checkpoints and local author archives remain in the originating machines."]
    (folder/"README.md").write_text("\n".join(links)+"\n")
    return folder


def git_command(*args, cwd=None, output=False):
    return subprocess.run(["git",*map(str,args)], cwd=cwd, check=True, text=True, capture_output=output).stdout


def publish(folder, target, provenance, url):
    checkout = target/"public_main"
    if not checkout.exists():
        git_command("clone","--quiet","--depth","1","--branch","main",url,checkout)
    dest = checkout/RESULTS
    if not dest.exists():
        shutil.copytree(folder, dest)
    for p in folder.iterdir():
        if sha(p) != sha(dest/p.name):
            raise ValueError("Staged publication differs from validated results")
    for role, rec in provenance["branches"].items():
        if remote_sha(url,rec["ref"]) != rec["commit"]:
            raise ValueError(f"{role} advanced after validation. Rebind the result snapshot before publication.")
    uid = subprocess.check_output(["gh","api","user","--jq",".id"], text=True).strip()
    identity = ["-c","user.name=hase62","-c",f"user.email={uid}+hase62@users.noreply.github.com"]
    git_command("add","-f","--",RESULTS,cwd=checkout)
    git_command("diff","--cached","--check",cwd=checkout)
    if git_command("diff","--cached","--name-only",cwd=checkout,output=True).strip():
        git_command(*identity,"commit","-m","Integrate three-host common-draw EL20 IM30 results",cwd=checkout)
    commit = git_command("rev-parse","HEAD",cwd=checkout,output=True).strip()
    target_tag = "el20-im30-all-interventions-v1.0.0"
    existing = remote_sha(url,f"refs/tags/{target_tag}^{{}}")
    if existing not in (None,commit):
        raise ValueError("The proposed publication tag already points to another result")
    args = ["push","--atomic","origin","HEAD:refs/heads/main"]
    if existing is None:
        git_command(*identity,"tag","-a",target_tag,"-m","Three-host matched EL20 IM30 results",cwd=checkout)
        args.append(f"refs/tags/{target_tag}")
    git_command("-c","credential.helper=","-c","credential.helper=!gh auth git-credential",*args,cwd=checkout)
    if remote_sha(url,f"refs/tags/{target_tag}^{{}}") != commit:
        raise ValueError("Publication tag does not resolve to the checked results")
    if remote_sha(url,"refs/heads/main") != commit:
        raise ValueError("Published main SHA differs")
    return commit


def safe_inventory(path, host):
    import re
    data = read_json(path)
    if data["machine"] != host:
        raise ValueError("Worker archive inventory owner differs")
    files = []
    role = "WIN" if host == "WIN_WSL2" else "SSH"
    for record in data["files"]:
        name, n, digest = (record[k] for k in ("downloads_relative_path","bytes","sha256"))
        pattern = rf"Paper_Result\.(\d{{12}})/(?:Paper|Return)_{role}\.\1\.zip"
        if (not re.fullmatch(pattern,name) or not re.fullmatch("[0-9a-f]{64}",digest)
                or not isinstance(n,int) or n <= 0):
            raise ValueError("Unexpected private archive inventory form")
        files.append(dict(downloads_relative_path=name,bytes=n,sha256=digest))
    return files


def save_author(destination, folder, manuscript, commit):
    date = datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d%H%M")
    place = destination/f"Paper_Result.{date}"
    place.mkdir(parents=True,exist_ok=False)
    origin = folder.parent/"PUBLIC_RESULT.md"
    origin.write_text(f"# Public aggregate result\n\nhttps://github.com/hase62/stability-label-curation/tree/{commit}/{RESULTS}\n"
                      "\nhttps://github.com/hase62/stability-label-curation/tree/el20-im30-all-interventions-v1.0.0\n")
    items = {p.name:p for p in folder.iterdir() if p.is_file()}
    items[origin.name]=origin
    if manuscript is not None:
        if sha(manuscript)!="390237974c0795e32474d4c6fa7231535da4eae0998ccfbb06e01ae7cce564e6":
            raise ValueError("Original author manuscript hash differs")
        items["author_original/"+manuscript.name]=manuscript
    artifact = folder.parent/f"Paper_COORD.{date}.zip"
    author_zip(artifact,items)
    digest = sha(artifact)
    copy_checked(artifact,place/artifact.name,digest)
    dump(place/"LOCAL_ARTIFACT_INVENTORY.json",dict(name=artifact.name,bytes=artifact.stat().st_size,sha256=digest))
    return place/artifact.name


def assign_candidate(candidates, key, host, path, commit, expected):
    read_key, rows, draws = read_fit(path/"metrics.json")
    if read_key != key:
        raise ValueError("Candidate content does not match its execution key")
    result = (host, rows, draws)
    validate_result_fits({key:result}, expected, {key:host})
    record = dict(host=host,commit=commit,metrics_sha256=sha(path/"metrics.json"),
                  draws_sha256=sha(path/"draw_metrics.npz"))
    candidates.setdefault(key,[]).append((result, path, record))


def select(candidates, ownership):
    import numpy as np
    winners, selected, duplicates = {}, [], []
    host_order = {COORD:0,"WIN_WSL2":1,"SSH_LINUX":2}
    for key, assigned in ownership.items():
        if key not in candidates:
            continue
        pool=sorted(candidates[key],key=lambda v:(v[2]["host"]!=assigned,host_order[v[2]["host"]],v[2]["commit"]))
        first=pool[0]
        best, path, main=first
        name={"arm":key[0],"seed":key[1],"original_owner":assigned}
        selected.append(dict(name,**main))
        winners[key]=first
        for other,_,record in pool[1:]:
            first_rows, other_rows = best[1], other[1]
            score = all(x.get("saved_score_sha256")==other_rows[n].get("saved_score_sha256")
                        for n,x in first_rows.items())
            point = all(x["point"]==other_rows[n]["point"] for n,x in first_rows.items())
            same_draws = all(np.array_equal(x,other[2][n],equal_nan=True) for n,x in best[2].items())
            duplicates.append(dict(name,selected_host=main["host"],selected_sha=main["commit"],
                              alternative_host=record["host"],alternative_sha=record["commit"],
                              alternative_draws_sha256=record["draws_sha256"],
                              score_hashes_equal=score,point_estimates_equal=point,per_draw_metrics_equal=same_draws,
                              status="MATCH" if score and point and same_draws else "DIFFERENCE_RECORDED",
                              policy="ORIGINAL_OWNER_THEN_FIXED_HOST_ORDER"))
    return winners,selected,duplicates


def cycle(a, contract, ownership, release, mapping, expected, work, amendment):
    provenance = {"branches":{}, "missing":{}, "local_complete":[],
                  "checked_utc":datetime.now(timezone.utc).isoformat()}
    combined = work/"fits"
    combined.mkdir(exist_ok=True)
    coord = combined/COORD
    coord.mkdir(exist_ok=True)
    extra_coord = {(r["arm"], r["seed"]) for r in amendment["coord_keys"]}
    candidates={}
    native=read_json(a.run/"config/workspace.json")["native_commit"]
    for key, host in ownership.items():
        if host != COORD and key not in extra_coord:
            continue
        arm, seed = key
        prefix = f"{arm}_{seed}"
        if arm != "A" and not all(
            (a.run/"receipts"/f"{prefix}_{suffix}.json").is_file()
            for suffix in ("completed","predictions_frozen")
        ):
            continue
        local_summary(a.run,a.parent,arm,seed,a.bench,mapping,coord/prefix)
        assign_candidate(candidates,key,COORD,coord/prefix,native,expected)
        provenance["local_complete"].append(prefix)
    for role, host in ROLES.items():
        names = {f"{arm}_{seed}" for (arm,seed), machine in ownership.items() if machine==host}
        try:
            extras=None
            if host=="WIN_WSL2" and amendment["win_keys"]:
                extras=dict(authorization_sha256=amendment["win_extra_authorization_sha256"],
                            keys={f"{r['arm']}_{r['seed']}":r["input_sha256"] for r in amendment["win_keys"]})
            cached = branch_checkout(work/"remote",role,names,release["protocol_sha256"],
                release["ownership_matrix"]["sha256"],sha(a.release),url=a.origin,extras=extras)
            if cached is None:
                provenance.setdefault("branch_status",{})[host]="NO_REMOTE_REF"
                continue
            receipt = read_json(cached/"FETCHED.json")
            rec = dict(commit=receipt["commit"],ref=receipt["ref"],artifacts=receipt["artifacts"],
                       rejected=receipt.get("rejected",{}))
            for optional in ("LOCAL_ARTIFACT_INVENTORY.json","LEARNING_CURVES.csv"):
                if (cached/optional).is_file() and sha(cached/optional)!=receipt["artifacts"][optional]["sha256"]:
                    raise ValueError(f"Cached {optional} differs")
            if (cached/"LOCAL_ARTIFACT_INVENTORY.json").is_file():
                rec["local_artifacts"] = safe_inventory(cached/"LOCAL_ARTIFACT_INVENTORY.json",host)
            provenance["branches"][host]=rec
            for path in sorted((cached/"fits").glob("*")):
                cached_hashes=[(p,receipt["artifacts"][f"fits/{path.name}/{p.name}"]["sha256"])
                               for p in (path/"metrics.json",path/"draw_metrics.npz")]
                arm, seed=path.name.rsplit("_",1)
                key=arm,int(seed)
                if ownership.get(key)!=host and not (extras and path.name in extras["keys"]):
                    raise ValueError(f"Unallocated remote key {path.name}")
                try:
                    if any(sha(p)!=h for p,h in cached_hashes):
                        raise ValueError("Cached result artifacts do not match fetched SHA")
                    assign_candidate(candidates,key,host,path,receipt["commit"],expected)
                except (ValueError,KeyError,OSError) as e:
                    rec["rejected"][path.name]=str(e)
        except (ValueError, KeyError, OSError, subprocess.SubprocessError) as e:
            provenance.setdefault("blockers",{})[host] = str(e)
    for key, original in ownership.items():
        if key not in candidates:
            provenance["missing"].setdefault(original,[]).append(f"{key[0]}_{key[1]}")
    winners,selected,duplicates=select(candidates,ownership)
    provenance["selected_keys"]=selected
    provenance["duplicates"]=duplicates
    provenance["verified_study_keys"]=sum(arm!="A" for arm,_ in winners)
    status(work/"STATUS.json",provenance)
    if provenance["missing"]:
        return None

    # The statistical roster stays immutable. Physical execution host is
    # tracked separately in the provenance, including substitute candidates.
    from tempfile import mkdtemp
    selected_root=Path(mkdtemp(prefix="selected-",dir=work))
    for key, (_, path, _) in winners.items():
        host=selected_root/ownership[key]
        host.mkdir(exist_ok=True)
        (host/path.name).symlink_to(path,target_is_directory=True)
    return selected_root,{key:v[0] for key,v in winners.items()},provenance

def main(a):
    contract = read_json(a.code/"FROZEN_CONTRACT.json")
    release = read_json(a.release)
    if (sha(a.code/"OWNERSHIP.tsv") != release["ownership_matrix"]["sha256"] or
            sha(a.code/"FROZEN_CONTRACT.json") != release["protocol_sha256"]):
        raise ValueError("Frozen dispatch code differs from authoritative SHA")
    rows = csv_rows(a.code/"OWNERSHIP.tsv","\t")
    ownership = {(r["arm"],int(r["seed"])):r["owner"] for r in rows}
    if len(rows)!=39 or len(ownership)!=39 or set(ownership)!={tuple(row) for row in contract["queue"]}:
        raise ValueError("Expected 39 unique assigned keys")
    for host, count in ((COORD,9),("WIN_WSL2",15),("SSH_LINUX",15)):
        if list(ownership.values()).count(host)!=count:
            raise ValueError(f"Wrong assignment count for {host}")
    ownership.update({("A",s):COORD for s in contract["seeds"]})
    amendment_file=a.code/"SUPPLEMENTAL_EXECUTION.json"
    amendment=read_json(amendment_file) if amendment_file.is_file() else {"coord_keys":[],"win_keys":[]}
    for k in ("coord_keys","win_keys"):
        entries=[(r["arm"],r["seed"]) for r in amendment[k]]
        if len(entries)!=len(set(entries)) or not set(entries)<=set(ownership):
            raise ValueError("Supplemental allocation differs from original fixed keys")
    mapping = read_json(a.aliases)
    bench = read_json(a.bench)
    expected = validate_benchmark(bench,contract)
    a.work.mkdir(parents=True,exist_ok=True)
    with acquire_exclusive(a.work/"github-only.lock"):
        while True:
            response = cycle(a,contract,ownership,release,mapping,expected,a.work,amendment)
            if response is not None:
                matrices, fits, provenance = response
                folder = evaluate_and_render(a.code,a.work,matrices,fits,provenance,a.renderer)
                if a.publish:
                    head = publish(folder,a.work,provenance,a.origin)
                    author = save_author(a.downloads,folder,a.manuscript,head) if a.downloads else None
                    status(a.work/"PUBLICATION.json",dict(main_sha=head,path=RESULTS,
                        author_zip=str(author) if author else None, bytes=author.stat().st_size if author else None,
                        sha256=sha(author) if author else None))
                return
            if a.once:
                return
            time.sleep(60)


if __name__=="__main__":
    p = argparse.ArgumentParser()
    for name in ("run","parent","code","release","aliases","bench","work"):
        p.add_argument(name,type=lambda v:Path(v).resolve())
    p.add_argument("--origin",default=PUBLIC)
    for name in ("renderer","downloads","manuscript"):
        p.add_argument(f"--{name}",type=Path)
    p.add_argument("--once",action="store_true")
    p.add_argument("--publish",action="store_true")
    main(p.parse_args())
