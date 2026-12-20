"""Reconstruct and authenticate training populations without reading earlier models or predictions."""
from __future__ import annotations

from collections import Counter, defaultdict
from fractions import Fraction
from functools import cache
import csv
import gzip
import hashlib
import io
import math
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import zipfile

import numpy as np
from protocol import ARMS, COHORTS, EXPECTED, PLAN, REPO, digest, need, put, read, roots, sha, table, vendor
from stability_label_curation import bigmhc_v4_audit as bigmhc, el_positive_weighting_design as design
from stability_label_curation import low_stability_hard_filter as hard, pseudolabel_pilot as pilot
from stability_label_curation.stability_teacher import ALPHABET, load_model

RAW = {"el_train.csv": (15324585, 259298), "im_train.csv": (6185, None)}
OLD_COUNTS = {"EL_train": (1308196, 63053), "EL_validation": (145371, 7006), "IM_train": (3428, 955)}
DTYPE = np.dtype([("row", "<i4"), ("pep", "<i4"), ("hla", "<i2"), ("y", "u1")])
ENV = {k: "1" for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
       "BLIS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS")}


def jsonl(path):
    import json
    with path.open() as f:
        return [json.loads(line) for line in f]


def gzrows(path):
    with gzip.open(path, "rt", newline="") as f:
        return list(csv.DictReader(f))


def uncompressed_sha(path):
    with gzip.open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def raw_inputs(data):
    manifest = read(REPO/"configs/hla_reproduction/sources.json")
    files = vendor(data)
    for name in ("bigmhc_v4", "dtu", "improve", "improve_crosscheck"):
        spec = manifest[name]
        path = data/spec["path"]
        if name == "dtu" and not path.is_file():
            path = data/"teacher-v0-recovered/provenance/source/Stability.txt"
        need(sha(path) == spec["sha256"], f"Unexpected raw source {name}")
        files[name] = path
    return files


def rebuild_legacy(run, files, cpu):
    out = run/"legacy_reconstruction"
    expected = read(EXPECTED)
    for name in ("inputs", "cohorts", "preflight", "config", "scripts", "controls_private", "metrics"):
        (out/name).mkdir(parents=True, exist_ok=True)
    source = REPO/"scripts/hla_reproduction/stages"
    for path in source.glob("*.py"):
        shutil.copyfile(path, out/"scripts"/path.name)
    shutil.copyfile(EXPECTED, out/"config/expected.json")
    put(out/"preflight/raw_inputs.json", {k: {"path":str(v), "sha256":sha(v)} for k,v in files.items()})
    env = {**os.environ, **ENV, "PYTHONPATH":str(REPO/"src"), "PYTHONDONTWRITEBYTECODE":"1",
           "HLA_REPRO_REPOSITORY":str(roots().repository_root)}
    # The preserved public stage has exclusive outputs. Each completed stage has a receipt.
    for command, receipt in (("teacher","teacher_generated"), ("prepare","training_inputs_generated"),
                             ("cohorts","cohorts_generated"), ("controls","control_preparation_audit")):
        if not (out/"preflight"/f"{receipt}.json").is_file():
            print(f"Reconstructing authenticated historical {command}",flush=True)
            # Resolve storage against the primary repository. The recipe itself
            # still reads configuration exclusively from the frozen snapshot.
            entry = (
                "import sys,runpy; from dataclasses import replace; from pathlib import Path; "
                "source,snapshot,stage=sys.argv[1:]; sys.path.insert(0,str(Path(source).parent)); "
                "import common; common.P=replace(common.P,repository_root=Path(snapshot)); "
                "sys.argv=[source,stage]; runpy.run_path(source,run_name='__main__')"
            )
            subprocess.run([cpu,"-c",entry,str(out/"scripts/prepare.py"),str(REPO),command],
                           env=env,cwd=out,check=True)
    need(sha(out/"inputs/teacher_partition.json")==expected["teacher_split"]["partition_sha256"],
         "Historical Teacher partition differs")
    return out


def archived_legacy(run, source, rank_path, mask_dir):
    """Optional authenticated cache import. Normal preparation has an independent rebuild path."""
    data = roots().project_data_dir/"full-el-im-20261220-v1"/"legacy"
    receipt = read(source/"preflight/teacher_generated.json")
    generated = read(source/"preflight/training_inputs_generated.json")["generated_sha256"]
    expected = read(EXPECTED)
    for name in ("teacher", "teacher_partition"):
        path = source/"inputs"/f"{name}.json"
        key = "teacher_sha256" if name == "teacher" else "partition_sha256"
        need(sha(path)==receipt[key], f"Historical Teacher {name} differs")
    need(set(generated) >= {"historical_IM_development.csv","historical_IM_selection.txt"}, "Missing history receipts")
    targets = {}
    for name in list(OLD_COUNTS)+["teacher","teacher_partition","historical_IM_development","historical_IM_selection",
                                 "teacher_identities","training_only_weights"]:
        extension = ".csv.gz" if name in OLD_COUNTS or name=="training_only_weights" else {
            "teacher":".json","teacher_partition":".json","historical_IM_development":".csv",
            "historical_IM_selection":".txt","teacher_identities":".jsonl"}[name]
        leaf = name+extension
        path = rank_path if name=="training_only_weights" else source/"inputs"/leaf
        if name in OLD_COUNTS or name=="training_only_weights":
            need(uncompressed_sha(path)==expected["decoded_training_sha256"][name], f"History mismatch {name}")
        if leaf in generated:
            need(sha(path)==generated[leaf],f"Historical input mismatch {name}")
        targets[f"inputs/{leaf}"] = path
    for cohort in COHORTS:
        for category,prefix in (("identities","identity"),("outcomes","outcome")):
            name = f"{cohort}_{category}.jsonl"
            path = source/"cohorts"/name
            need(sha(path)==expected["cohorts"][cohort][f"{prefix}_sha256"], f"Cohort changed {name}")
            targets[f"cohorts/{name}"] = path
    for arm in ARMS[1:]:
        name = f"{arm}_excluded_ids.json"
        targets[f"masks/{name}"] = mask_dir/name
    for rel,path in targets.items():
        dest = data/rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            with dest.open("xb") as f, path.open("rb") as original:
                shutil.copyfileobj(original, f)
        need(sha(dest)==sha(path), f"Import differs for {rel}")
    put(run/"preflight/imported_history.json",{k:{"source":str(v),"sha256":sha(v)} for k,v in targets.items()})


class Proximity:
    """Exact same-length Hamming predicate with two position deletions."""
    def __init__(self, peptides, radius):
        from itertools import combinations
        self.exact = set(peptides)
        self.index = {}
        for size in {len(p) for p in self.exact}:
            indexes = tuple(combinations(range(size), radius))
            group = [p for p in self.exact if len(p)==size]
            masks = tuple({self.signature(p, mask) for p in group} for mask in indexes)
            self.index[size] = tuple(zip(indexes, masks, strict=True))

    @staticmethod
    def signature(pep, mask):
        if len(mask)==1:
            i, = mask
            return pep[:i]+pep[i+1:]
        i,j = mask
        return pep[:i]+pep[i+1:j]+pep[j+1:]

    @cache
    def __call__(self, pep):
        return any(self.signature(pep, positions) in keys for positions, keys in self.index.get(len(pep), ()))


def cohort_data(history):
    expected = read(EXPECTED)["cohorts"]
    result = {}
    for name,(n, pos, components, column) in COHORTS.items():
        ip,op = [history/"cohorts"/f"{name}_{x}.jsonl" for x in ("identities", "outcomes")]
        need(sha(ip)==expected[name]["identity_sha256"] and sha(op)==expected[name]["outcome_sha256"],
             f"{name} frozen cohort differs")
        identity,outcomes = jsonl(ip),jsonl(op)
        ids = [r["source_id"] for r in identity]
        groups = [r[column] for r in identity]
        labels = [r["label"] for r in outcomes]
        need(ids==[r["source_id"] for r in outcomes] and len(set(ids))==n and sum(labels)==pos
             and len(set(groups))==components and set(labels)=={0,1} and all(len(r["peptide"])==9 for r in identity),
             f"Invalid fixed cohort {name}")
        locations = {c:i for i,c in enumerate(sorted(set(groups)))}
        rng = random.Random(PLAN["bootstrap_seed"])
        draws = np.array([np.bincount([rng.randrange(components) for _ in locations], minlength=components)
                          for _ in range(PLAN["draws"])], dtype="<i4")
        result[name] = {"rows":identity, "labels":labels, "groups":[locations[c] for c in groups],
                        "draws":draws, "hashes":{"ids":digest(ids), "groups":digest(groups),
                        "draws":digest(draws.tolist()), "identity":sha(ip), "outcomes":sha(op)}}
    return result


def partition(el, peptides, old_groups, lengths):
    """Extend the frozen historical membership with the original class-wise greedy rule."""
    size = len(peptides)
    total = np.zeros((size,2), np.int64)
    np.add.at(total, (el["pep"],el["y"]),1)
    partition = np.zeros(size, dtype=np.bool_)
    locked = np.zeros(size, dtype=np.bool_)
    peptide_index = {p:i for i,p in enumerate(peptides)}
    for p, is_val in old_groups.items():
        if p in peptide_index:
            idx = peptide_index[p]
            locked[idx] = True
            partition[idx] = is_val
    reserved = set()
    for hla in np.unique(el["hla"]):
        group = el[el["hla"]==hla]
        for nodes in (group, group[group["y"]==1]):
            eligible = nodes["pep"][~partition[nodes["pep"]]]
            if len(nodes):
                need(len(eligible)>0, "Legacy assignments leave no training HLA anchor")
                reserved.add(min((int(i) for i in set(eligible)), key=peptides.__getitem__))
    candidates = sorted((i for i in range(size) if not locked[i] and i not in reserved),
                        key=peptides.__getitem__)
    random.Random(PLAN["split_seed"]).shuffle(candidates)
    targets = tuple(float(x)*.1 for x in total.sum(axis=0))
    need(min(targets)>0, "EL split requires both labels")
    def cost(a,b):
        return ((a-targets[0])/targets[0])**2+((b-targets[1])/targets[1])**2
    a,b = map(int,total[partition].sum(axis=0))
    current = cost(a,b)
    for i in candidates:
        n0,n1 = total[i]
        if n0 or n1:
            new = cost(a+int(n0),b+int(n1))
            if new < current:
                a,b,current = a+int(n0),b+int(n1),new
                partition[i] = True
    is_val = partition[el["pep"]]
    return el[~is_val], el[is_val]


def matrix(archive, member, sha_archive, model, reference, historical, old_dev, old_selection, improve, neo,
           peptides, pep_map, alleles):
    n, positives = RAW[member]
    hla_codes = {h:i for i,h in enumerate(alleles)}
    output = np.empty(n, dtype=DTYPE)
    counter, proximity, raw_proximity, exclusion = Counter(), Counter(), Counter(), Counter()
    old_im = []
    legacy_hits = Counter()
    old_map = historical.get(member,{})
    hla_lookup = cache(bigmhc.canonical_hla)
    improve1 = Proximity(improve.exact,1)

    @cache
    def overlap(p):
        distance = 0 if p in improve.exact else 1 if improve1(p) else 2 if improve(p) else None
        return distance, p in neo

    def count_overlap(counter, distance, exact, label):
        if distance is not None:
            counter[(f"improve_distance_{distance}",label)] += 1
        if exact:
            counter[("neo_exact",label)] += 1

    written = 0
    with archive.open(bigmhc.archive_inventory(archive)[0][member]) as raw, io.TextIOWrapper(raw,newline="") as stream:
        reader = csv.reader(stream)
        expected = ["mhc","pep","tgt"] + (["rand"] if member=="im_train.csv" else [])
        need(next(reader)==expected,f"Unexpected CSV schema {member}")
        for row_number, fields in enumerate(reader,1):
            need(len(fields)==len(expected) and fields[2] in ("0","1"), f"Malformed training row {member}/{row_number}")
            h,p,y = fields[:3]
            a = hla_lookup(h)
            y = int(y)
            counter[y] += 1
            if not (8 <= len(p) <= 127 and p.isascii() and set(p) <= set(ALPHABET)):
                exclusion[("invalid_peptide",y)] += 1
                continue
            if a not in hla_codes:
                exclusion[("unverified_HLA",y)] += 1
                continue
            distance, exact = overlap(p)
            count_overlap(raw_proximity,distance,exact,y)
            trained = len(p)==9 and a in model
            old_scope = trained and a.startswith(("HLA-A*","HLA-B*"))
            if old_scope and old_dev(p):
                exclusion[("historical_IM_development", y)] += 1
                continue
            if old_scope:
                if member=="im_train.csv":
                    old_im.append((a,p,str(y)))
                else:
                    identity = pilot.row_id(sha_archive,member,row_number)
                    if identity in old_map:
                        prior, ha, pep, label = old_map[identity]
                        need((a,p,y)==(ha,pep,label),"Historical EL identity mismatch")
                        legacy_hits[(prior,y)] += 1
            if member=="el_train.csv" and old_scope and p in old_selection:
                exclusion[("historical_IM_selection", y)] += 1
                continue
            count_overlap(proximity,distance,exact,y)
            near = distance is not None
            if near or exact:
                exclusion[("both_evaluation_cohorts" if near and exact else "improve_0_2" if near else "neo_exact",y)] += 1
                continue
            if p not in pep_map:
                pep_map[p] = len(peptides)
                peptides.append(p)
            output[written] = (row_number,pep_map[p],hla_codes[a],y)
            written += 1
    need(sum(counter.values())==n and (positives is None or counter[1]==positives), f"Raw population differs: {member}")
    need(written+sum(exclusion.values())==n,"Incomplete source accounting")
    array = output[:written]
    need(not any(improve(peptides[i]) or peptides[i] in neo for i in np.unique(array["pep"])),
         f"Final proximity exclusion failed for {member}")
    return array, old_im, legacy_hits, {"n":n,"positive":counter[1],"eligible":written,
        "exclusions": [dict(reason=k,label=y,n=v) for (k,y),v in sorted(exclusion.items())],
        "overlap_before":[dict(predicate=k,label=y,n=v) for (k,y),v in sorted(raw_proximity.items())],
        "overlap_after_historical_exclusions":[dict(predicate=k,label=y,n=v) for (k,y),v in sorted(proximity.items())],
        "after":{"improve_0_2":0,"neo_exact":0}}


def expected_sampler(rows, lens, stage):
    report = {}
    for length in sorted(set(lens)):
        group = rows[lens==length]
        pos = int(group["y"].sum())
        neg = len(group)-pos
        if stage=="IM":
            b = math.ceil(len(group)/PLAN["batch_size"])
            report[int(length)] = {"rows":len(group),"positive":pos,"negative":neg,"batches":b}
        elif pos:
            target = math.ceil(len(group)/PLAN["batch_size"])
            ppb = math.ceil(pos/target)
            npb = int(min(math.ceil(neg/target), ppb/(1-PLAN["EL_negfrac"])-ppb))
            b = math.ceil(pos/ppb)
            report[int(length)] = {"rows":len(group),"positive":pos,"negative":neg,"batches":b,
                                  "sampled_positive":pos,"sampled_negative":min(neg,npb*b)}
        else:
            report[int(length)] = {"rows":len(group),"positive":0,"negative":neg,"batches":0,
                                  "sampled_positive":0,"sampled_negative":0}
    return report


def masks(train, peptides, alleles, model, historical, archive_hash, cache_dir):
    positive = []
    ranks = {}
    positions = {}
    for idx in np.flatnonzero(train["y"]):
        row = train[idx]
        h,p = alleles[row["hla"]], peptides[row["pep"]]
        if len(p)==9 and model.document["alleles"].get(h,{}).get("status")=="trained":
            key = pilot.row_id(archive_hash,"el_train.csv",int(row["row"]))
            positions[key] = int(idx)
            positive.append({"source_row_id":key,"hla":h,"peptide":p,"original_label":"1"})
    fixed_ranks = {r["source_row_id"]:Fraction(r["rank_exact"]) for r in historical}
    need(len(fixed_ranks)==63053, "Original rank ledger has wrong coverage")
    mode = "restored_original_eligible_pool"
    if set(positions)==set(fixed_ranks):
        ranks = fixed_ranks
    else:
        mode = "regenerated_after_eligible_pool_change"
        grouped = defaultdict(list)
        for row in positive:
            grouped[row["hla"]].append(row)
        for group in grouped.values():
            predictions = [model.predict_stability(r["peptide"],r["hla"]) for r in group]
            need(all(r["model_status"]=="ok" for r in predictions),"Teacher rank failed")
            weights = design.midrank_weights(repr(r["predicted_half_life_hours"]) for r in predictions)
            ranks.update((row["source_row_id"],2*(w-1)+Fraction(1,2)) for row,w in zip(group,weights,strict=True))
    ids, audit = hard.select_exclusions(positive,ranks,PLAN["exclusion_seeds"])
    if mode=="restored_original_eligible_pool":
        need(all(len(x)==6279 for x in ids.values()),"Changed frozen historical quota")
        for arm in ARMS[1:]:
            prior = cache_dir/"masks"/f"{arm}_excluded_ids.json"
            if prior.is_file():
                need(sorted(read(prior))==ids[arm], f"Historical {arm} mask differs from frozen algorithm")
    need(len({tuple(ids[a]) for a in ARMS[2:]})==5,"Duplicate random masks")
    audit.update(mode=mode, rank_reference="EL fit positives, supported nine-mers", ranks_recomputed=mode.startswith("regenerated"),
                 historical_ids_removed=len(set(fixed_ranks)-set(positions)),
                 eligible_ids_added=len(set(positions)-set(fixed_ranks)),
                 eligible_historical=63053, full_fit_positive=int(train["y"].sum()))
    audit["excluded_fraction_of_all_positives"] = audit["excluded"]/audit["full_fit_positive"]
    ids["A"] = []
    return ids,{a:sorted(positions[i] for i in keys) for a,keys in ids.items()},audit


def prepare(run, cpu):
    data = roots().project_data_dir
    files = raw_inputs(data)
    need(all(sha(REPO/p)==h for p,h in read(EXPECTED)["native_scientific_hashes"].items()),"Historical science source differs")
    history = data/"full-el-im-20261220-v1"/"legacy"
    if not (history/"inputs/teacher_identities.jsonl").is_file():
        history = rebuild_legacy(run, files, cpu)
    inp = history/"inputs"
    for name in (*OLD_COUNTS,"training_only_weights"):
        need(uncompressed_sha(inp/f"{name}.csv.gz")==read(EXPECTED)["decoded_training_sha256"][name],
             f"Historical {name} digest differs")
    need(sha(inp/"teacher_partition.json")==read(EXPECTED)["teacher_split"]["partition_sha256"],"Teacher split differs")
    trained_model = load_model(inp/"teacher.json")
    trained = {h for h,r in trained_model.document["alleles"].items() if r["status"]=="trained"}
    need(len(trained)==67,"Historical Teacher support changed")
    cohorts = cohort_data(history)
    improve = Proximity((r["peptide"] for r in cohorts["IMPROVE"]["rows"]),2)
    neo = {r["peptide"] for r in cohorts["Neo"]["rows"]}
    with files["reference"].open(encoding="utf-8-sig",newline="") as f:
        report,_,mapping = bigmhc._reference(enumerate(csv.reader(f,strict=True),1))
    need(report["feature_count"]==414 and not report["invalid_one_hot_rows"],"Invalid receptor encoding")
    alleles = sorted(h for h,vals in mapping.items() if len(vals)==1)
    development = Proximity((r["pep"] for r in csv.DictReader((inp/"historical_IM_development.csv").open())),1)
    old_selection = set((inp/"historical_IM_selection.txt").read_text().splitlines())
    need(len(development.exact)<=383 and len(old_selection)==665,"Wrong protected development/selection inputs")
    old_groups, old_el = {}, {}
    for name in ("EL_train","EL_validation"):
        oldrows = gzrows(inp/f"{name}.csv.gz")
        need((len(oldrows),sum(r["original_label"]=="1" for r in oldrows))==OLD_COUNTS[name],"Wrong old EL population")
        for row in oldrows:
            key,h,p,y = (row[k] for k in ("source_row_id","hla","peptide","original_label"))
            need(key not in old_el and old_groups.setdefault(p,name=="EL_validation")== (name=="EL_validation"),
                 "Historical EL partition conflicts")
            old_el[key] = (name,h,p,int(y))
    peptides, index, audit = [], {}, {}
    archive_hash = sha(files["bigmhc_v4"])
    with zipfile.ZipFile(files["bigmhc_v4"]) as archive:
        el,_,hits,audit["EL"] = matrix(archive,"el_train.csv",archive_hash,trained,alleles,{"el_train.csv":old_el},
                                      development,old_selection,improve,neo,peptides,index,alleles)
        im,reconstructed,_,audit["IM"] = matrix(archive,"im_train.csv",archive_hash,trained,alleles,{},
                                               development,set(),improve,neo,peptides,index,alleles)
    for name in ("EL_train","EL_validation"):
        n,p = OLD_COUNTS[name]
        need((hits[(name,0)]+hits[(name,1)],hits[(name,1)])==(n,p),f"Historical raw identities fail: {name}")
    previous = gzrows(inp/"IM_train.csv.gz")
    need(reconstructed==[(r["hla"],r["peptide"],r["original_label"]) for r in previous]
         and (len(previous),sum(r["original_label"]=="1" for r in previous))==OLD_COUNTS["IM_train"],
         "Historical IM population differs in input order/identity")
    lengths = np.asarray(list(map(len,peptides)),dtype=np.uint8)
    el_fit, el_val = partition(el,peptides,old_groups,lengths)
    need(not np.intersect1d(el_fit["pep"],el_val["pep"]).size,"Split contains a peptide leak")
    ids, positions, mask_audit = masks(el_fit, peptides, alleles, trained_model,
        gzrows(inp/"training_only_weights.csv.gz"),archive_hash,history)
    out = run/"prepared"
    out.mkdir(parents=True,exist_ok=True)
    np.save(out/"peptides.npy", np.asarray(peptides,dtype=f"S{int(lengths.max())}"))
    put(out/"alleles.json",alleles)
    put(out/"masks.json",positions)
    put(out/"mask_id_hashes.json",{a:digest(v) for a,v in ids.items()})
    for name,array in (("EL_train",el_fit),("EL_validation",el_val),("IM_train",im)):
        np.save(out/f"{name}.npy",array)
    for name,v in cohorts.items():
        put(out/f"{name}.json",{k:x for k,x in v.items() if k!="draws"})
        np.save(out/f"{name}_draws.npy",v["draws"])
    stats = []
    for name,array in (("EL_train",el_fit),("EL_validation",el_val),("IM_train",im)):
        triplet = np.stack((array["hla"],lengths[array["pep"]],array["y"]),axis=1)
        unique, counts = np.unique(triplet,axis=0,return_counts=True)
        stats.extend({"partition":name,"hla":alleles[h],"length":int(l),"label":int(y),"n":int(n)}
                     for (h,l,y),n in zip(unique,counts,strict=True))
    table(out/"population_by_stratum.csv",stats)
    sampler = {}
    for a in ARMS:
        keep = np.ones(len(el_fit),dtype=bool)
        keep[positions[a]] = False
        sampler[a] = expected_sampler(el_fit[keep],lengths[el_fit["pep"][keep]],"EL")
    sampler["IM"] = expected_sampler(im,lengths[im["pep"]],"IM")
    need(all(sampler[a]==sampler["H"] for a in ARMS[1:]),"Matched EL update budgets differ")
    put(out/"sampler.json",sampler)
    membership = {r["observation_id"]:r["partition"] for r in read(inp/"teacher_partition.json")["assignments"]}
    overlaps = Counter()
    for row in jsonl(inp/"teacher_identities.jsonl"):
        for name,evaluation in (("IMPROVE",improve.exact),("Neo",neo)):
            if row["peptide"] in evaluation:
                overlaps[(membership[row["observation_id"]],name)] += 1
    audit.update(old_subsets={k:list(v) for k,v in OLD_COUNTS.items()}, teacher_exact=[
        {"partition":p,"cohort":c,"rows":overlaps[p,c]} for c in COHORTS for p in ("train","validation")],
        mask=mask_audit, partitions={name:[len(a),int(a["y"].sum())] for name,a in
        (("EL_train",el_fit),("EL_validation",el_val),("IM_train",im))})
    put(out/"population_flow.json",audit)
    lock = {"sources":{k:sha(v) for k,v in files.items()}, "prepared":{p.name:sha(p) for p in sorted(out.iterdir())},
        "cohorts":{k:v["hashes"] for k,v in cohorts.items()},"mask_ids":{a:digest(v) for a,v in ids.items()},
        "teacher_sha256":sha(inp/"teacher.json"),"historical_partition":sha(inp/"teacher_partition.json")}
    put(run/"preflight/prepared.json", lock)
    print(audit["partitions"], "mask",mask_audit["mode"],mask_audit["excluded"], flush=True)
    return lock
