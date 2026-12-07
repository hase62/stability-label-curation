"""Frozen row order and common component-bootstrap summaries for one fit.

The public result representation contains independent per-fit metric vectors,
never scores, labels or membership rows. COORD takes paired arm contrasts on
matching draws. Workers' marginal interval endpoints are not inputs.
"""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import random

import numpy as np
from stability_label_curation.third_party_evaluation import WeightedRanking

SEED = 262742
DRAWS = 10000

def file_sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def receipt_id(value):
    text=json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()

def score_vector(path, ids):
    rows=[json.loads(s) for s in path.read_text().splitlines()]
    if [r["source_id"] for r in rows]!=ids:
        raise ValueError("Prediction order differs")
    scores=np.array([r["positive_probability"] for r in rows],dtype=np.float64)
    if not np.isfinite(scores).all() or not ((scores>=0)&(scores<=1)).all():
        raise ValueError("Invalid probability")
    return scores

def component_counts(groups, draws=DRAWS):
    keys=sorted(set(groups))
    loc={c:i for i,c in enumerate(keys)}
    codes=np.array([loc[c] for c in groups],dtype=np.int64)
    rng=random.Random(SEED)
    counts=np.array([np.bincount([rng.randrange(len(keys)) for _ in keys],minlength=len(keys))
                     for _ in range(draws)],dtype=np.int64)
    return codes,counts

def ppv(y,s,k):
    if len(y)<k:
        return None
    cutoff=np.sort(s)[-k]
    strict=s>cutoff
    ties=s==cutoff
    return (y[strict].sum()+y[ties].sum()*(k-int(strict.sum()))/int(ties.sum()))/k

def metric_vectors(y, scores, components, draws=DRAWS):
    rows=[dict(scores={"x":float(s)},label=int(z),peptide="",hla="",study_DOI="",patient="",source_id=str(j))
          for j,(z,s) in enumerate(zip(y,scores,strict=True))]
    kernel=WeightedRanking(rows,"x")
    codes,counts=component_counts(components,draws)
    base=kernel.metrics(np.ones(len(y),dtype=np.int64),top_k=False)
    point={name:base[name] for name in ("AP","AUROC")}
    point.update(PPV10=ppv(y,scores,10),PPV20=ppv(y,scores,20))
    result=[]
    for c in counts:
        m=kernel.metrics(c[codes],top_k=False)
        result.append([np.nan if m[k] is None else m[k] for k in ("AP","AUROC")])
    return point,np.array(result,dtype=np.float64),receipt_id(counts.tolist())

def summarize(bench, preds, arm, seed, out):
    out.mkdir(exist_ok=False,parents=True)
    cols={}
    meta=[]
    for cohort, bundle in json.loads(bench.read_text()).items():
        ids=bundle["ids"]
        y=np.array(bundle["labels"],dtype=np.int64)
        assert len(ids)==len(y)==len(set(ids)) and set(y).issubset({0,1})
        for stage in ("EL20","IM30"):
            saved=preds/f"{arm}_{seed}_{stage}_{cohort}.jsonl"
            scores=score_vector(saved,ids)
            for pop, spec in bundle["populations"].items():
                ix=np.asarray(spec["indices"],dtype=np.int64)
                assert len(ix)==len(set(ix.tolist())) and np.all((ix>=0)&(ix<len(y)))
                key=f"{cohort}__{pop}__{stage}"
                point,cols[key],h=metric_vectors(y[ix],scores[ix],spec["components"])
                assert h==spec["draws_sha256"], (cohort,pop)
                meta.append(dict(key=key,cohort=cohort,population=pop,stage=stage,
                                 n=len(ix),positive=int(y[ix].sum()),point=point,
                                 ordered_cohort_sha256=bundle["frozen_identity_sha256"],draws_sha256=h,
                                 columns=["AP","AUROC"],saved_score_sha256=file_sha(saved)))
    np.savez_compressed(out/"draw_metrics.npz",**cols)
    (out/"metrics.json").write_text(json.dumps(dict(arm=arm,seed=seed,attempts=DRAWS,rows=meta,
        draws_artifact_sha256=file_sha(out/"draw_metrics.npz")),indent=2,sort_keys=True,allow_nan=False)+"\n")

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("bench",type=Path);p.add_argument("predictions",type=Path)
    p.add_argument("arm");p.add_argument("seed",type=int);p.add_argument("out",type=Path)
    a=p.parse_args()
    summarize(a.bench,a.predictions,a.arm,a.seed,a.out)
