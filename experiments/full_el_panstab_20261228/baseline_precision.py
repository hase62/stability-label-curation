"""Recover precision draws using only already-authenticated historical A predictions."""
from __future__ import annotations

import gzip
from csv import DictReader

import numpy as np

from inputs import jsonl
from protocol import EXPERIMENT, PLAN, digest, need, put, read, roots, sha
from results import RESULT_PATH, RANK_METRICS, STRATA, kernel, public_gzip, weighted_precision


def collect_local(run, key, packet, output):
    source = roots().project_runs_dir/"full-el-im-20261220-v1"/"predictions_private"/key
    if not source.is_dir():
        return False
    if (output/"receipt.json").is_file():
        verify(output,key,packet)
        return True
    arm, seed = key.split("_")
    metrics, draws, _, legacy = packet
    records = []
    for cohort,stage in sorted(STRATA):
        tag = cohort,stage
        name = f"{stage}_{cohort}"
        path = source/f"{name}.jsonl"
        if not path.is_file():
            return False
        need(sha(path)==legacy["predictions"][name]["sha256"],"Historical A prediction differs")
        predictions = jsonl(path)
        bundle = read(run/"prepared"/f"{cohort}.json")
        ids = [r["source_id"] for r in bundle["rows"]]
        need(ids==[r["source_id"] for r in predictions]
             and digest(ids)==legacy["cohorts"][cohort]["ids"],"Historical A prediction order differs")
        labels = np.asarray(bundle["labels"],dtype=np.int64)
        ranked = kernel(labels,[r["positive_probability"] for r in predictions])
        counts = np.load(run/"prepared"/f"{cohort}_draws.npy",allow_pickle=False)
        need(digest(counts.tolist())==legacy["cohorts"][cohort]["draws"],"Historical A draw matrix differs")
        point = weighted_precision(ranked,np.ones(len(labels),dtype=np.int64))
        need(all(abs(point[k]-metrics[tag][k])<=1e-14 for k in point),"Historical A precision differs")
        groups = np.array(bundle["groups"])
        for i,count in enumerate(counts):
            weights = count[groups]
            audit = ranked.metrics(weights,top_k=False)
            need(np.allclose([np.nan if audit[k] is None else audit[k] for k in RANK_METRICS],
                 draws[tag][i,:2],rtol=0,atol=1e-14,equal_nan=True),"Historical A AP/AUROC draw differs")
            records.append({"experiment":EXPERIMENT,"arm":arm,"seed":seed,"cohort":cohort,
                            "stage":stage,"draw":i,**weighted_precision(ranked,weights)})
    payload = output/"draw_metrics.csv.gz"
    public_gzip(payload,records)
    put(output/"receipt.json",{"key":key,"experiment":EXPERIMENT,"source_receipt":digest(legacy),
        "points":{f"{s}_{c}":{m:metrics[c,s][m] for m in ("PPV10","PPV20")} for c,s in STRATA},
        "draw_metrics_sha256":sha(payload)})
    verify(output,key,packet)
    return True


def verify(output, key, packet):
    receipt = read(output/"receipt.json")
    payload = output/"draw_metrics.csv.gz"
    need(receipt == {"key":key,"experiment":EXPERIMENT,"source_receipt":digest(packet[3]),
         "points":{f"{s}_{c}":{m:packet[0][c,s][m] for m in ("PPV10","PPV20")} for c,s in STRATA},
         "draw_metrics_sha256":sha(payload)},"Historical A precision receipt differs")
    estimates = {tag:np.full((PLAN["draws"],2),np.nan) for tag in STRATA}
    seen = set()
    with gzip.open(payload,"rt",newline="") as stream:
        for row in DictReader(stream):
            tag = row["cohort"],row["stage"]
            i = int(row["draw"])
            need(tag in STRATA and 0<=i<PLAN["draws"] and (tag,i) not in seen
                 and (row["experiment"],f"{row['arm']}_{row['seed']}")== (EXPERIMENT,key),
                 "Historical A precision draw coordinates differ")
            values = [float(row[k]) if row[k] else np.nan for k in ("PPV10","PPV20")]
            need(all(not row[k] or 0<=v<=1 for k,v in zip(("PPV10","PPV20"),values,strict=True)),
                 "Historical A precision outside unit interval")
            estimates[tag][i] = values
            seen.add((tag,i))
    need(len(seen)==len(STRATA)*PLAN["draws"],"Historical A precision coverage differs")
    return estimates,digest(receipt)


def merge(packets, roots):
    evidence = {}
    for key,role_slug in PLAN["legacy_a"].items():
        for root in roots:
            folder = root/RESULT_PATH/role_slug/"historical_precision"/key
            if not (folder/"receipt.json").is_file():
                continue
            draws,checksum = verify(folder,key,packets[key])
            need(evidence.get(key,checksum)==checksum,"Conflicting historical A precision draws")
            evidence[key] = checksum
            for tag in STRATA:
                packets[key][1][tag][:,2:] = draws[tag]
    return evidence
