"""Authenticated legacy inputs and new HLA-by-length matched masks."""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal
import importlib.util
from pathlib import Path
import shutil

import numpy as np
from protocol import ARMS, HERE, PLAN, REPO, digest, need, put, read, roots, sha, table
from stability_label_curation.low_stability_hard_filter import random_exclusions
from stability_label_curation.pseudolabel_pilot import row_id

OLD = REPO/"experiments/full_el_im_20261220"
SHARED = ("EL_train.npy","EL_validation.npy","IM_train.npy","peptides.npy","alleles.json",
          "IMPROVE.json","Neo.json","IMPROVE_draws.npy","Neo_draws.npy","population_by_stratum.csv")
OLD_INPUTS_SHA = "13e48fc8dc4c5d48d533f21774643c6928b21d6cb328e6bde91ed6bb61ccfda8"
MODULE = None


def reference_inputs():
    global MODULE
    if MODULE is None:
        need(sha(OLD/"inputs.py")==OLD_INPUTS_SHA,"Legacy sampler source changed")
        spec=importlib.util.spec_from_file_location("_pinned_full_el_input_functions",OLD/"inputs.py")
        MODULE=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(MODULE)
    return MODULE


def raw_inputs(data):
    return reference_inputs().raw_inputs(data)


def jsonl(path):
    return reference_inputs().jsonl(path)


def old_lock():
    need(sha(OLD/"inputs.lock.json")==PLAN["old_lock_sha256"],"Published baseline input lock differs")
    return read(OLD/"inputs.lock.json")


def authenticate_prior(prepared):
    frozen=old_lock()
    for name,h in frozen["prepared"].items():
        need(sha(prepared/name)==h,f"Authenticated legacy prepared bytes differ for {name}")
    for name,path in raw_inputs(roots().project_data_dir).items():
        need(sha(path)==frozen["sources"][name],f"Raw source hash mismatch: {name}")
    return frozen


def install_shared(run, prior, frozen):
    out=run/"prepared"
    out.mkdir(parents=True,exist_ok=True)
    for name in SHARED:
        if not (out/name).exists():
            with (prior/name).open("rb") as src,(out/name).open("xb") as dst:
                shutil.copyfileobj(src,dst)
        need(sha(out/name)==frozen["prepared"][name],f"Shared file does not match release: {name}")


def get_arrays(prepared):
    def arr(name):
        return np.load(prepared/f"{name}.npy",mmap_mode="r",allow_pickle=False)
    return arr("EL_train"),arr("EL_validation"),arr("IM_train"),arr("peptides"),read(prepared/"alleles.json")


def positive_rows(prepared, archive_sha):
    el, val, im, peptides, hlas=get_arrays(prepared)
    p=PLAN["population"]
    need(len(el)==p["train"] and len(val)==p["validation"] and len(im)==p["im"] and
         int(el["y"].sum())==p["positive"] and int(val["y"].sum())==25917 and int(im["y"].sum())==1372,
         "Legacy training or validation population differs")
    result=[]
    for idx in np.flatnonzero(el["y"]):
        a=el[idx]
        pep=peptides[int(a["pep"])].decode("ascii")
        h=hlas[int(a["hla"])]
        result.append({"source_row_id":row_id(archive_sha,"el_train.csv",int(a["row"])),
                       "hla":h,"length":len(pep),"peptide":pep,"index":int(idx)})
    need(len({r["source_row_id"] for r in result})==p["positive"] and
         len({r["hla"] for r in result})==p["alleles"] and {r["length"] for r in result}==set(range(8,15)),
         "Full EL positives have invalid identity coverage")
    return result


def strata(rows):
    out=defaultdict(list)
    for row in rows:
        out[row["hla"],row["length"]].append(row)
    return out


def quotas(groups):
    return Counter({stratum:len(items)//10 for stratum,items in groups.items()})


def select_masks(rows, scores, seeds):
    group=strata(rows)
    budgets=quotas(group)
    seen={r["source_row_id"]:r for r in rows}
    need(len(seen)==len(rows),"Duplicate positive row ID")
    expected={(r["hla"],r["peptide"]) for r in rows}
    need(set(scores)==expected and all(isinstance(s,Decimal) and s.is_finite() and s>=0 for s in scores.values()),
         "No complete valid stability-only scoring inventory")
    def score(r):
        return scores[r["hla"],r["peptide"]]
    selected=[]
    boundary=[]
    for k,items in sorted(group.items()):
        n=budgets[k]
        ordered=sorted(items,key=lambda r:(score(r),r["source_row_id"]))
        if n:
            need(score(ordered[0])<score(ordered[-1]),f"Entire quota stratum has tied scores: {k}")
            selected.extend(r["source_row_id"] for r in ordered[:n])
        cutoff=score(ordered[n-1]) if n else None
        split_tie=n and score(ordered[n])==cutoff
        boundary.append({"hla":k[0],"length":k[1],"positive":len(items),"removed":n,"remaining":len(items)-n,
                         "boundary_tied":sum(score(r)==cutoff for r in ordered) if split_tie else 0,
                         "removed_at_tied_boundary":sum(score(r)==cutoff for r in ordered[:n]) if split_tie else 0})
    controls={f"R{i}":random_exclusions(rows,budgets,s) for i,s in enumerate(seeds,1)}
    masks={"A":[],"H":sorted(selected),**controls}
    need(len({tuple(v) for v in controls.values()})==5,"Random control masks are not distinct")
    for arm,ids in masks.items():
        counts=Counter((seen[k]["hla"],seen[k]["length"]) for k in ids)
        need(len(set(ids))==len(ids) and (not counts if arm=="A" else counts==budgets),
             f"Mask has mismatched HLA-length quotas: {arm}")
    return masks,boundary


def fixed_budget(rows):
    blocks=strata(rows)
    quota=quotas(blocks)
    active={k:v for k,v in quota.items() if v}
    by_len=Counter()
    for (h,n),v in active.items():
        by_len[str(n)]+=v
    p=PLAN["population"]
    need((len(blocks),len(active),len({h for h,n in active}),sum(active.values()),dict(by_len))==
         (p["strata"],p["active_strata"],p["active_alleles"],p["removed"],p["length_quota"]),
         "Full EL quota differs from preregistered count or stratum distribution")
    return quota


def check_mask_members(rows, mask_ids, positions):
    quota=fixed_budget(rows)
    index={r["source_row_id"]:r for r in rows}
    need(set(mask_ids)==set(positions)==set(ARMS) and not mask_ids["A"],"Unexpected mask ownership")
    for arm,ids in mask_ids.items():
        need(ids==sorted(set(ids)),"Mask IDs must be unique and sorted")
        need(positions[arm]==sorted(index[key]["index"] for key in ids),"Mask row binding differs")
        if arm!="A":
            need(Counter((index[k]["hla"],index[k]["length"]) for k in ids)==quota,"Invalid quota")
    for i,seed in enumerate(PLAN["exclusion_seeds"],1):
        need(mask_ids[f"R{i}"]==random_exclusions(rows,quota,seed),"Random-mask seed replay differs")


def verified_sampler(prepared, positions):
    el,_,im,peptides,_=get_arrays(prepared)
    lens=np.char.str_len(peptides)
    expectation={}
    calc=reference_inputs().expected_sampler
    for arm,indices in positions.items():
        keep=np.ones(len(el),dtype=bool)
        need(all(0<=i<len(el) and el[i]["y"]==1 for i in indices),"Mask is not a valid positive subset")
        keep[indices]=False
        subset=el[keep]
        expectation[arm]=calc(subset,lens[subset["pep"]],"EL")
    need(all(expectation[a]==expectation["H"] for a in ARMS[1:]),"H/R training budgets differ")
    need(sum(x["rows"] for x in expectation["H"].values())==13767245 and
         sum(x["negative"] for x in expectation["H"].values())==13557099 and
         sum(x["positive"] for x in expectation["H"].values())==210146,"Matched mask counts differ")
    need(expectation["A"]==read(OLD/"inputs.lock.json")["sampler_A"] if "sampler_A" in old_lock() else True,
         "A sampler expectation differs")
    expectation["IM"]=calc(im,lens[im["pep"]],"IM")
    return expectation


def derive_masks(run, rows, scores, prior):
    ids,audit=select_masks(rows,scores,PLAN["exclusion_seeds"])
    index={r["source_row_id"]:r for r in rows}
    positions={a:sorted(index[x]["index"] for x in keys) for a,keys in ids.items()}
    check_mask_members(rows,ids,positions)
    out=run/"prepared"
    sampler=verified_sampler(out,positions)
    old=read(prior/"sampler.json")
    need(sampler["A"]==old["A"] and sampler["IM"]==old["IM"],"A or IM sampler changed")
    overlaps={a:len(set(p)&set(read(prior/"masks.json")[a])) for a,p in positions.items()}
    put(out/"masks.json",positions)
    put(out/"mask_id_hashes.json",{a:digest(seq) for a,seq in ids.items()})
    put(out/"sampler.json",sampler)
    table(run/"private/MASK_COVERAGE_BY_STRATUM.csv",audit)
    put(run/"private/mask_source_ids.json",ids)
    put(out/"population_flow.json",{"partitions":{"EL_train":[13790251,233152],"EL_validation":[1532261,25917],
         "IM_train":[6122,1372]},"removed_per_H_or_R":23006,"old_same_arm_overlap":overlaps})
    return ids,positions
