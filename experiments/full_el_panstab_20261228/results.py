"""Private-vector evaluation, public packet validation and paired integration."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import csv
import gzip
import io
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

import numpy as np
from protocol import (ARMS, COHORTS, EXPERIMENT, HERE, JST, KEYS, PLAN, REPO, ROLES, SEEDS,
                      assigned, digest, git, need, put, read, rows, sha, stamp, table, text)
from stability_label_curation.third_party_evaluation import WeightedRanking

STAGES = ("EL20","IM30")
STRATA = {(c,s) for c in COHORTS for s in STAGES}
RANK_METRICS = ("AP","AUROC")
METRICS = (*RANK_METRICS,"PPV10","PPV20")
CONTRASTS = (*PLAN["contrasts"],*(f"H_minus_{arm}" for arm in ARMS[2:]))
RESULT_PATH = HERE.relative_to(REPO)/"results"


def kernel(labels,scores):
    values = [{"scores":{"score":float(s)},"label":int(y),"peptide":"","hla":"","study_DOI":"",
               "patient":"","source_id":str(i)} for i,(s,y) in enumerate(zip(scores,labels,strict=True))]
    return WeightedRanking(values,"score")


def ppv(labels,scores,k):
    need(len(labels)>=k,"Cohort shorter than precision cutoff")
    cutoff = np.partition(scores,-k)[-k]
    above,tied = scores>cutoff,scores==cutoff
    return float((labels[above].sum()+(k-above.sum())*labels[tied].mean())/k)


def weighted_precision(ranked, weights):
    ordered = weights[ranked.order]
    group_n = np.add.reduceat(ordered,ranked.starts)
    group_p = np.add.reduceat(ordered*ranked.labels,ranked.starts)
    seen = np.cumsum(group_n)
    tp = np.cumsum(group_p)
    result = {}
    for k in (10,20):
        value = None
        if seen[-1]>=k:
            group = int(np.searchsorted(seen,k))
            before = int(seen[group-1]) if group else 0
            hits = int(tp[group-1]) if group else 0
            value = float((hits+(k-before)*group_p[group]/group_n[group])/k)
        result[f"PPV{k}"] = value
    return result


def public_gzip(path, records):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp = path.with_name("."+path.name+".part")
    with temp.open("wb") as raw, gzip.GzipFile(fileobj=raw,filename="",mode="wb",mtime=0,compresslevel=6) as gz:
        with io.TextIOWrapper(gz,encoding="utf-8",newline="") as stream:
            writer = csv.DictWriter(stream,fieldnames=("experiment","arm","seed","cohort","stage","draw",
                                                       *METRICS,"invalid_reason"),lineterminator="\n")
            writer.writeheader()
            writer.writerows(records)
    temp.replace(path)


def fit_marker(marker,key):
    override = marker.get("fit_implementations",{}).get(key)
    return {**marker,"implementation_commit":override} if override else marker


def evaluate(run,key,role,marker,lock):
    from inputs import jsonl
    from training import boundary_for, checkpoint
    arm,seed = key.split("_")
    boundary = boundary_for(run,key,lock,fit_marker(marker,key))
    pred = read(run/"workers"/key/"predictions_complete.json")
    need(pred["strict_reload"] and pred["boundary"]==boundary and set(pred["vectors"])=={
         f"{s}_{c}" for c,s in STRATA},"Missing/incompatible strict inference receipt")
    output = run/"packets"/ROLES[role]/key
    output.mkdir(parents=True,exist_ok=True)
    point,draws,invalid_counts = [],[],{}
    for cohort in COHORTS:
        bundle = read(run/"prepared"/f"{cohort}.json")
        counts = np.load(run/"prepared"/f"{cohort}_draws.npy",allow_pickle=False)
        groups = np.array(bundle["groups"])
        ids = [r["source_id"] for r in bundle["rows"]]
        labels = np.array(bundle["labels"],dtype=np.int64)
        ids_hash = digest(ids)
        need(ids_hash==lock["cohorts"][cohort]["ids"] and digest(counts.tolist())==lock["cohorts"][cohort]["draws"],
             "Cohort inputs differ from frozen lock")
        for stage in STAGES:
            name = f"{stage}_{cohort}"
            path = run/"predictions_private"/key/f"{name}.jsonl"
            info = pred["vectors"][name]
            need(sha(path)==info["sha256"] and info["ids"]==ids_hash,"Prediction receipt differs")
            scores = jsonl(path)
            need([r["source_id"] for r in scores]==ids,"Prediction order/key mismatch")
            values = np.array([r["positive_probability"] for r in scores])
            need(np.isfinite(values).all() and (values>=0).all() and (values<=1).all(),"Invalid positive probabilities")
            ranked = kernel(labels,values)
            m = ranked.metrics(np.ones(len(values),dtype=np.int64),top_k=False)
            tag = {"experiment":EXPERIMENT,"arm":arm,"seed":int(seed),"cohort":cohort,"stage":stage}
            point.append({**tag,"n":len(ids),"positive":int(labels.sum()),"AP":m["AP"],"AUROC":m["AUROC"],
                          "PPV10":ppv(labels,values,10),"PPV20":ppv(labels,values,20)})
            invalid = CounterReasons()
            for i,count in enumerate(counts):
                w = count[groups]
                result = ranked.metrics(w,top_k=False)
                reason = ""
                if result["AP"] is None:
                    reason = "no_positive" if not np.count_nonzero(w*labels) else "no_negative"
                    invalid.record(reason)
                draws.append({**tag,"draw":i,"AP":result["AP"],"AUROC":result["AUROC"],
                              **weighted_precision(ranked,w),"invalid_reason":reason})
            invalid_counts[name] = invalid.values
    table(output/"metrics.csv",point)
    public_gzip(output/"draw_metrics.csv.gz",draws)
    epochs = {}
    checkpoint_history = {}
    for stage,m in PLAN["epochs"].items():
        history = [read(checkpoint(run,key,stage,e).with_suffix(".json")) for e in range(1,m+1)]
        need(all(r["epoch"]==i and r["boundary"]==boundary and r["key"]==key
                 for i,r in enumerate(history,1)),"Epoch lineage differs")
        checkpoint_history[stage] = [{"epoch":r["epoch"],"file_sha256":r["file_sha256"],
            "state_sha256":r["state_sha256"],"receipt_sha256":sha(checkpoint(run,key,stage,r["epoch"]).with_suffix(".json"))}
            for r in history]
        endpoint = checkpoint(run,key,stage,m)
        need(endpoint.is_file() and sha(endpoint)==history[-1]["file_sha256"],"Final checkpoint SHA-256 differs")
        epochs[stage] = [{"epoch":r["epoch"],"steps":r["audit"]["optimization_steps"],
                          "sample_order":r["audit"]["sample_order"],"skip_mask":r["audit"]["skip_mask"],
                          "RNG_before":r["audit"]["RNG_before"],"RNG_after":r["audit"]["RNG_after"],
                          "sampled":r["audit"]["sampled_class_exposures"]} for r in history]
        need(all(v["checkpoint"]==history[-1]["state_sha256"] for name,v in pred["vectors"].items()
                 if name.startswith(stage)), "Endpoint prediction lineage differs")
    receipt = {"experiment":EXPERIMENT,"status":"PASS","role":role,"key":key,"boundary":boundary,
               "cohorts":lock["cohorts"],"point_rows":4,"draw_rows":len(draws),
               "predictions":pred["vectors"],"epochs":epochs,"checkpoint_history":checkpoint_history,
               "invalid_draws":invalid_counts,
               "files":{n:sha(output/n) for n in ("metrics.csv","draw_metrics.csv.gz")}}
    put(output/"receipt.json",receipt)
    validate_packet(output,role,key,marker,lock)
    return output


class CounterReasons:
    def __init__(self):
        self.values = {}
    def record(self,reason):
        self.values[reason] = self.values.get(reason,0)+1


def validate_packet(path,role,key,marker,lock, historical=False):
    experiment=EXPERIMENT
    allowed=key in assigned(role)
    if historical:
        from inputs import OLD, old_lock
        allowed=PLAN["legacy_a"].get(key)==ROLES[role]
        experiment="full-el-im-20261220-v1"
        marker=read(OLD/"launch.json")
        need(marker["implementation_commit"]==PLAN["old_implementation"],"Historical implementation differs")
        lock=old_lock()
    marker = fit_marker(marker,key)
    r = read(path/"receipt.json")
    arm,seed = key.split("_")
    expected = {"implementation":marker["implementation_commit"],"input_digest":digest(lock),
                "initial":lock["initial_state"][seed],"mask":lock["mask_ids"][arm],"plan":marker["plan_sha256"]}
    need(allowed and (r["experiment"],r["status"],r["role"],r["key"])==(experiment,"PASS",role,key),
         "Incorrect key/role/experiment")
    need(r["boundary"]==expected and r["cohorts"]==lock["cohorts"],"Incompatible common hashes")
    need(set(r["files"])=={"metrics.csv","draw_metrics.csv.gz"}
         and all(sha(path/f)==h for f,h in r["files"].items()),"Packet file authentication failed")
    need(set(r["predictions"])=={f"{stage}_{cohort}" for cohort,stage in STRATA},"Missing prediction condition")
    for name,pred in r["predictions"].items():
        name = name.split("_")[1]
        need(pred["n"]==COHORTS[name][0] and pred["ids"]==lock["cohorts"][name]["ids"],"Prediction coverage differs")
    m,d,u = {},defaultdict(dict),defaultdict(dict)
    def validate_record(record):
        need((record["experiment"],record["arm"],int(record["seed"]))==(experiment,arm,int(seed)),
             "Record key differs")
        tag = record["cohort"],record["stage"]
        need(tag in STRATA,"Unexpected cohort/stage")
        return tag
    for record in rows(path/"metrics.csv"):
        tag = validate_record(record)
        need(tag not in m and (int(record["n"]),int(record["positive"]))==COHORTS[tag[0]][:2],
             "Duplicate/malformed point estimate")
        point = {k:float(record[k]) for k in METRICS}
        need(all(0<=v<=1 for v in point.values()),"Point estimate out of bounds")
        m[tag] = point
    with gzip.open(path/"draw_metrics.csv.gz","rt",newline="") as f:
        reader=csv.DictReader(f)
        draw_metrics=RANK_METRICS if historical else METRICS
        need(set(draw_metrics)<=set(reader.fieldnames or []),"Draw metrics are missing")
        for record in reader:
            tag=validate_record(record)
            index=int(record["draw"])
            need(0<=index<PLAN["draws"] and index not in d[tag],"Invalid/duplicate draw index")
            reason=record["invalid_reason"]
            need(not reason or (reason in {"no_positive","no_negative"} and not any(record[k] for k in RANK_METRICS)),
                 "Invalid empty draw encoding")
            need(reason or all(record[k] for k in RANK_METRICS),"Unexplained missing rank metric")
            need(all(not record[k] or (math.isfinite(float(record[k])) and 0<=float(record[k])<=1)
                     for k in draw_metrics),"Draw metric out of bounds")
            estimate=tuple(float(record[k]) if record.get(k) else np.nan for k in METRICS)
            d[tag][index] = estimate
            if reason:
                u[tag][index]=reason
    need(set(m)==set(d)==STRATA and all(len(x)==PLAN["draws"] for x in d.values()),
         "Missing cohort/stage or draw")
    need(len(m)==r["point_rows"] and sum(map(len,d.values()))==r["draw_rows"],"Receipt record count differs")
    for cohort,stage in STRATA:
        from collections import Counter
        need(dict(Counter(u[(cohort,stage)].values()))==r["invalid_draws"][f"{stage}_{cohort}"],"Invalid draw totals differ")
    need(set(r["epochs"])==set(PLAN["epochs"]),"Missing training stage")
    for stage, count in PLAN["epochs"].items():
        need([v["epoch"] for v in r["epochs"][stage]]==list(range(1,count+1)),"Missing authenticated epoch")
        if not historical and marker.get("campaign_scope")=="all_18":
            history = r["checkpoint_history"][stage]
            need([v["epoch"] for v in history]==list(range(1,count+1))
                 and all(len(v[field])==64 for v in history for field in
                         ("file_sha256","state_sha256","receipt_sha256")),"Checkpoint history incomplete")
            need(all(v["checkpoint"]==history[-1]["state_sha256"] for name,v in r["predictions"].items()
                     if name.startswith(stage)),"Published checkpoint/prediction lineage differs")
    return m,{k:np.array([v[i] for i in range(PLAN["draws"])]) for k,v in d.items()},dict(u),r


def manifest(directory,role,marker,lock):
    members = {}
    for key in assigned(role):
        folder = directory/key
        if (folder/"receipt.json").is_file():
            validate_packet(folder,role,key,marker,lock)
            members[key] = sha(folder/"receipt.json")
    return {"experiment":EXPERIMENT,"role":role,"implementation":marker["implementation_commit"],"keys":members}


def collect_tree(tree, marker, lock):
    packets,bad = {},{}
    for role, slug in ROLES.items():
        directory = tree/RESULT_PATH/slug
        if not directory.is_dir():
            continue
        try:
            roster = read(directory/"manifest.json")
            need((roster["experiment"],roster["role"],roster["implementation"])==
                 (EXPERIMENT,role,marker["implementation_commit"]), "Machine manifest differs")
        except (ValueError,OSError,KeyError) as exc:
            bad[role] = str(exc)
            continue
        actual = {p.name for p in directory.iterdir() if p.is_dir() and p.name!="historical_precision"}
        for key in sorted(set(roster["keys"])|actual):
            path = directory/key
            try:
                need(key in roster["keys"] and sha(path/"receipt.json")==roster["keys"][key],
                     "Unregistered or mismatched packet")
                packet = validate_packet(path,role,key,marker,lock)
                need(key not in packets,"Duplicate key across machines")
                packets[key] = packet
            except (ValueError,OSError,KeyError,TypeError) as exc:
                bad[f"{role}/{key}"] = str(exc)
    return packets,bad


def contrast(a,h,rs):
    r = np.mean(rs,axis=0)
    diff = h-r,h-a,r-a
    need(np.allclose(diff[1],diff[0]+diff[2],atol=1e-13,rtol=0,equal_nan=True),"Paired contrast additivity failed")
    return diff


def verify_matching(packets):
    valid = [k for k in sorted(KEYS) if k in packets]
    if valid:
        first = packets[valid[0]][2]
        for key in valid:
            need(packets[key][2]==first,"Draw invalid positions differ across arms")
    for seed in SEEDS:
        subset = [packets[k][3]["epochs"]["IM"] for k in valid if k.endswith(f"_{seed}")]
        need(not subset or all(r==subset[0] for r in subset),"Matched IM RNG/sampler/update schedules differ")
    matched = [[x["steps"] for x in packets[k][3]["epochs"]["EL"]] for k in valid if not k.startswith("A_")]
    need(not matched or all(v==matched[0] for v in matched),"Matched hard/random updates differ")


def all_contrasts(a,h,random_arms):
    return (*contrast(a,h,random_arms),*(h-r for r in random_arms))


def integrated(run,packets,bad,remote_sha,precision_evidence=(),*,early=False):
    arms = ARMS[:2] if early else ARMS
    names = ("H_minus_A",) if early else CONTRASTS
    expected = {f"{arm}_{seed}" for arm in arms for seed in SEEDS}
    need(expected<=set(packets) and (early or set(packets)==expected) and not bad,
         "Integrated results require " + ("the six authenticated A/H keys" if early else
                                         "precisely the 21 authenticated keys"))
    packets = {k:packets[k] for k in expected}
    verify_matching(packets)
    folder = run/("h_vs_a" if early else "integrated")
    folder.mkdir(exist_ok=True)
    absolute, seeded, pooled, means = [],[],[],[]
    for cohort,stage in sorted(STRATA):
        tag = cohort,stage
        labels = {"cohort":cohort,"stage":stage}
        for seed_i,seed in enumerate(SEEDS,1):
            for arm in arms:
                metrics = packets[f"{arm}_{seed}"][0][tag]
                absolute.append({**labels,"arm":arm,"seed":seed,"figure_seed":seed_i,**metrics})
        for arm in arms:
            means.append({**labels,"arm":arm,**{m:float(np.mean([packets[f"{arm}_{seed}"][0][tag][m]
                                                             for seed in SEEDS])) for m in METRICS}})
        for j,metric in enumerate(METRICS):
            draws_by_seed, points_by_seed = [],[]
            for seed_i,seed in enumerate(SEEDS,1):
                def point(a):
                    return packets[f"{a}_{seed}"][0][tag][metric]
                def draws(a):
                    return packets[f"{a}_{seed}"][1][tag][:,j]
                if early:
                    p = (point("H")-point("A"),)
                    d = (draws("H")-draws("A"),)
                else:
                    p = all_contrasts(point("A"),point("H"),[point(a) for a in ARMS[2:]])
                    d = all_contrasts(draws("A"),draws("H"),[draws(a) for a in ARMS[2:]])
                points_by_seed.append(p)
                draws_by_seed.append(d)
                seeded.extend({**labels,"metric":metric,"seed":seed,"figure_seed":seed_i,
                               "contrast":name,"estimate":v} for name,v in zip(names,p,strict=True))
            avg=np.mean(points_by_seed,axis=0)
            draw_mean=np.mean(draws_by_seed,axis=0)
            for name,v,draw in zip(names,avg,draw_mean,strict=True):
                valid=np.isfinite(draw)
                lo,hi=np.quantile(draw[valid],[0.025,0.975],method="linear") if valid.any() else (None,None)
                reason = ""
                if not valid.any():
                    need(metric not in RANK_METRICS,"No valid paired rank-metric draws")
                    reason = ("historical_A_precision_draws_unavailable" if "A" in name
                              and len(precision_evidence)!=3 else "no_valid_precision_draws")
                pooled.append({**labels,"metric":metric,"contrast":name,"estimate":float(v),
                               "lower_95":lo,"upper_95":hi,"valid_draws":int(valid.sum()),
                               "invalid_draws":int((~valid).sum()),"interval_unavailable":reason})
    need((len(absolute),len(seeded),len(pooled)) == ((24,48,16) if early else (84,384,128)),
         "Unexpected pooled dimensions")
    table(folder/"ABSOLUTE_METRICS.csv",absolute)
    table(folder/"ABSOLUTE_METRICS_SEED_MEAN.csv",means)
    table(folder/"PAIRED_BY_SEED.csv",seeded)
    table(folder/"PAIRED_BOOTSTRAP.csv",pooled)
    table(folder/"FIGURE_ABSOLUTE_AP_SOURCE.csv",[{k:r[k] for k in
          ("cohort","stage","arm","seed","figure_seed","AP")} for r in absolute])
    for metric in METRICS:
        table(folder/f"FIGURE_PAIRED_{metric}_SOURCE.csv",[r for r in pooled if r["metric"]==metric])
    put(folder/"VERIFIED_REMOTE_INPUTS.json",{"main_commit":remote_sha,"keys":sorted(packets),"conditions":len(absolute),
         "rejected":bad,"historical_A_precision_draws":dict(precision_evidence),
         "receipt_digests":{k:digest(packets[k][3]) for k in sorted(packets)}})
    for name in ("population_by_stratum.csv","population_flow.json","sampler.json"):
        shutil.copyfile(run/"prepared"/name,folder/name)
    return folder


def git_command(args,cwd=REPO):
    return subprocess.run(["git","-c","credential.helper=","-c","credential.helper=!gh auth git-credential",
                           "-C",str(cwd),*args],text=True,capture_output=True,check=True,timeout=150).stdout.strip()


def published_tree(run):
    from remote_snapshot import fetch
    return fetch(run)


def publish(run, category, sources):
    """Add checked public files as a child of latest main using a separate temporary index."""
    import os
    from protocol import exclusive
    with exclusive(run/"publication.lock"):
        repo,base,_ = published_tree(run)
        with tempfile.TemporaryDirectory(dir=run) as isolated:
            env = {**os.environ,"GIT_INDEX_FILE":str(Path(isolated)/"index")}
            def g(*args,input=None):
                return subprocess.check_output(["git","-C",str(repo),*args],env=env,input=input,text=True).strip()
            g("read-tree",base)
            for dest,source in sorted(sources.items()):
                need(str(dest).startswith(str(RESULT_PATH/category)+"/") and ".." not in dest.parts and source.is_file(),
                     "Publication allowlist violated")
                blob=g("hash-object","-w",str(source))
                old=subprocess.run(["git","-C",str(repo),"rev-parse",f"{base}:{dest}"],capture_output=True,text=True)
                if old.returncode==0 and dest.name!="manifest.json":
                    need(old.stdout.strip()==blob,"An existing public result differs; preserve and report")
                g("update-index","--add","--cacheinfo",f"100644,{blob},{dest}")
            tree=g("write-tree")
            if tree==g("rev-parse",base+"^{tree}"):
                return base
            actor=subprocess.check_output(["gh","api","user","--jq",'.login+" "+(.id|tostring)'],text=True,timeout=45).split()
            commit=g("-c",f"user.name={actor[0]}","-c",f"user.email={actor[1]}+{actor[0]}@users.noreply.github.com",
                     "commit-tree",tree,"-p",base,"-m",f"Publish Full EL benchmark {category} results")
            git_command(["push","origin",f"{commit}:refs/heads/main"],repo)
        _,new,visible=published_tree(run)
        for dest,source in sources.items():
            need(sha(visible/dest)==sha(source), "Public copy failed SHA verification")
        return new


def tagged_result(run, commit):
    """Create the journal-neutral result tag once verified output is public."""
    repo,_,_=published_tree(run)
    tag="panstab-full-el-20261228-v1"
    ref=f"refs/tags/{tag}"
    remote=git_command(["ls-remote","--tags","origin",ref,ref+"^{}"],repo)
    if not remote:
        actor=subprocess.check_output(["gh","api","user","--jq",'.login+" "+(.id|tostring)'],
                                      text=True,timeout=45).split()
        local=subprocess.run(["git","-C",str(repo),"rev-parse","--verify",ref+"^{}"],
                             text=True,capture_output=True)
        if local.returncode==0:
            need(local.stdout.strip()==commit,"Local result tag already points elsewhere")
        else:
            git("-c",f"user.name={actor[0]}","-c",f"user.email={actor[1]}+{actor[0]}@users.noreply.github.com",
                "tag","-a",tag,commit,"-m","Authenticated PanStab Full EL follow-up results",cwd=repo)
        git_command(["push","origin",f"{ref}:{ref}"],repo)
        remote=git_command(["ls-remote","--tags","origin",ref,ref+"^{}"],repo)
    refs={name:h for h,name in (line.split() for line in remote.splitlines())}
    need(ref in refs and refs.get(ref+"^{}")==commit,"Existing remote tag points to a different result commit")
    return tag


def zip_report(folder,target,files):
    paths = sorted(set(files))
    need(paths and all(p.is_relative_to(folder) and p.is_file() for p in paths),"ZIP inputs absent")
    sums = folder/"SHA256SUMS.txt"
    text(sums,"".join(f"{sha(p)}  {p.relative_to(folder)}\n" for p in paths))
    with zipfile.ZipFile(target,"x",compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
        for p in [*paths,sums]:
            z.write(p,p.relative_to(folder))
    with zipfile.ZipFile(target) as z, tempfile.TemporaryDirectory(dir=folder) as temp:
        need(z.testzip() is None and len(z.namelist())==len(paths)+1,"ZIP CRC/member-count failure")
        z.extractall(temp)
        need(all(sha(Path(temp)/p.relative_to(folder))==sha(p) for p in [*paths,sums]),"ZIP readback differs")
    return {"filename":target.name,"sha256":sha(target),"bytes":target.stat().st_size,"members":len(paths)+1,
            "verified_at":stamp()}
