"""Integrate matched metric draws across all fits on the frozen cohort order."""
import argparse
import csv
import json
from pathlib import Path
import numpy as np
from distributed_metrics import DRAWS, file_sha

def collect(root):
    out={}
    for json_file in root.glob("*/*/metrics.json"):
        host=json_file.parent.parent.name
        key, rows, draws = read_fit(json_file)
        if key in out:
            raise ValueError(f"Duplicate returned key: {key}")
        out[key]=(host,rows,draws)
    return out

def read_fit(json_file):
    obj=json.loads(json_file.read_text())
    key=obj["arm"],obj["seed"]
    if json_file.parent.name != f"{key[0]}_{key[1]}":
        raise ValueError("Fit directory and result attribution differ")
    p=json_file.with_name("draw_metrics.npz")
    if file_sha(p)!=obj["draws_artifact_sha256"] or obj["attempts"]!=DRAWS:
        raise ValueError("Bootstrap artifact mismatch")
    rows={r["key"]:r for r in obj["rows"]}
    if len(rows)!=len(obj["rows"]):
        raise ValueError("Duplicate bootstrap population")
    with np.load(p,allow_pickle=False) as z:
        if set(rows)!=set(z.files):
            raise ValueError("Bootstrap population coverage mismatch")
        draws={k:z[k].copy() for k in z.files}
    if any(v.shape!=(DRAWS,2) or v.dtype!=np.float64 or np.isinf(v).any() for v in draws.values()):
        raise ValueError("Invalid component metric matrix")
    return key, rows, draws

def collapse(paired, names, seeds):
    result={}
    for s in seeds:
        xs=[paired[n,s] for n in names]
        result[s]=np.mean(np.stack(xs),axis=0)
    return result

def contrast(paired,left,right,seeds):
    aa=collapse(paired,[left] if isinstance(left,str) else left,seeds)
    bb=collapse(paired,[right] if isinstance(right,str) else right,seeds)
    return np.mean(np.stack([aa[s]-bb[s] for s in seeds]),axis=0)

def evaluate(returns, contract_path, owners_path, out):
    with owners_path.open(newline="") as stream:
        ownership={(r["arm"],int(r["seed"])):r["owner"] for r in csv.DictReader(stream,delimiter="\t")}
    desc=json.loads(contract_path.read_text())
    if len(ownership)!=39 or set(ownership)!={tuple(item) for item in desc["queue"]}:
        raise ValueError("Wrong original 39-key roster")
    fits=collect(returns)
    bad=[str(k) for k,v in fits.items() if (k not in ownership and not (k[0]=="A" and k[1] in desc["seeds"]))
         or v[0]!=ownership.get(k,"COORD_WSL2")]
    missing=[str(k) for k in ownership if k not in fits]
    if bad or missing:
        raise ValueError(f"Incorrect return owners: {bad}; missing experimental keys: {missing}")
    if any(("A",s) not in fits for s in desc["seeds"]):
        raise ValueError("Frozen A reference missing")
    exemplar=next(iter(fits.values()))[1]
    treatment=[]
    for k,meta in exemplar.items():
        for host,recs,draws in fits.values():
            if set(recs)!=set(exemplar) or any(recs[k][p]!=meta[p] for p in
                ("n","positive","columns","ordered_cohort_sha256","draws_sha256")):
                raise ValueError("Cohort/draw signature differs across fits")
        for title,(left,right) in desc["contrasts"].items():
            for i,name in enumerate(("AP","AUROC")):
                point={(a,s): rows[k]["point"][name] for (a,s),(host,rows,x) in fits.items()}
                boot={(a,s): x[k][:,i] for (a,s),(host,rows,x) in fits.items()}
                delta=float(contrast(point,left,right,desc["seeds"]))
                draw=contrast(boot,left,right,desc["seeds"])
                valid=draw[np.isfinite(draw)]
                lo,hi=np.quantile(valid,[.025,.975]) if len(valid) else (None,None)
                treatment.append(dict(population=k,contrast=title,metric=name,delta=delta,lower_95=lo,upper_95=hi,
                                   valid_draws=len(valid),attempts=DRAWS,draws_sha256=meta["draws_sha256"]))
    out.parent.mkdir(parents=True,exist_ok=True)
    with out.open("x",newline="") as stream:
        w=csv.DictWriter(stream,fieldnames=list(treatment[0]),lineterminator="\n")
        w.writeheader()
        w.writerows(treatment)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    for n in ("returns","contract","owners","out"):
        p.add_argument(n,type=Path)
    a=p.parse_args()
    evaluate(a.returns,a.contract,a.owners,a.out)
