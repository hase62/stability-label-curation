"""Frozen gate, applied only to authenticated human HLA-I kinetic measurements."""
from __future__ import annotations

from collections import Counter, defaultdict
import csv
from decimal import Decimal, InvalidOperation
import itertools
import math
from statistics import correlation, mean, median

from protocol import PLAN, need, sha, table, put
from stability_label_curation.bigmhc_v4_audit import canonical_hla
from stability_label_curation.netmhcstabpan_2016 import iter_records
from stability_label_curation.stability_teacher import ALPHABET

PANEL = {
    "train.csv": (8465, "fcb8dc7d78559830ef5cd6c990a8e4125c514bf69dcb9600c0e8b5d5b56397d8"),
    "val.csv": (543, "368678a3452b5957ee00aeff7d5a951d0183dc4a01dc82c349753dfaf003afd9"),
    "test.csv": (1133, "f7bed03d1f3ef6bf8666bca52f5e54a843d869ae4de916b0fb3d00ffe056a1e1"),
}
SOURCE_URL = "https://raw.githubusercontent.com/dhuvik/spearmint/d548dee9b04dd0e3a9d7a50a593d2c030e31d2a5/data/stage3_assay_conditioning/"


class Exposures:
    """Exact and single-edit exclusions. Equal-length two substitutions are audited separately."""
    def __init__(self, peptides):
        self.sequences = set(peptides)
        self.deletion = defaultdict(set)
        self.one = defaultdict(set)
        self.two = defaultdict(set)
        for p in self.sequences:
            n = len(p)
            for i in range(n):
                removed = p[:i]+p[i+1:]
                self.deletion[n-1].add(removed)
                self.one[(n,i)].add(removed)
            for i,j in itertools.combinations(range(n),2):
                self.two[n,i,j].add(p[:i]+p[i+1:j]+p[j+1:])

    def edit(self,p):
        if p in self.sequences:
            return "exact"
        n=len(p)
        if any(p[:i]+p[i+1:] in self.one[n,i] for i in range(n)):
            return "single_substitution"
        if p in self.deletion[n] or any(p[:i]+p[i+1:] in self.sequences for i in range(n)):
            return "single_indel"
        return None

    def hamming2(self,p):
        n=len(p)
        return any(p[:i]+p[i+1:j]+p[j+1:] in self.two[n,i,j] for i,j in itertools.combinations(range(n),2))


def dtu_corpus(raw):
    need(sha(raw)==PLAN["dtu_sha256"],"Wrong DTU Stability.txt")
    items=list(iter_records(raw))
    need(len(items)==28166,"DTU public population mismatch")
    peptides={r.peptide for r in items}
    pairs={(canonical_hla(r.hla),r.peptide) for r in items}
    return Exposures(peptides),pairs,{h for h,p in pairs if h},{
        "rows":len(items),"unique_peptides":len(peptides),"unique_canonical_pairs":sum(bool(h) for h,p in pairs),
        "reported_zero_rows":sum(Decimal(r.half_life_text)==0 for r in items)}


def load_panel(folder, index):
    eligible=defaultdict(list)
    qc=Counter()
    for file,(count,expected) in PANEL.items():
        path=folder/file
        need(sha(path)==expected,f"Incorrect IEDB mirror bytes: {file}")
        with path.open(encoding="utf-8",newline="") as f:
            records=list(csv.DictReader(f))
        need(len(records)==count,f"Unexpected IEDB row count: {file}")
        for row in records:
            qc["raw"]+=1
            peptide=row["peptide_sequence"].strip()
            hla=canonical_hla(row["allele"].strip())
            if not hla or not 8<=len(peptide)<=14 or not set(peptide)<=set(ALPHABET):
                qc["unsupported_identifier_or_peptide"]+=1
                continue
            try:
                hours=Decimal(row["label"])
                temp=Decimal(row["temperature_C"])
            except InvalidOperation:
                qc["invalid_numeric"]+=1
                continue
            if not hours.is_finite() or not temp.is_finite() or hours<0:
                qc["invalid_numeric"]+=1
                continue
            assay=row["assay"].strip()
            if not assay or not row["ref_iri"].strip():
                qc["missing_assay_or_source"]+=1
                continue
            exposure=index.edit(peptide)
            if exposure:
                qc["excluded_"+exposure]+=1
                continue
            eligible[hla,peptide,assay,temp].append((hours,row["pmid"].strip(),row["ref_iri"].strip()))
    panel=[]
    for (hla,peptide,assay,temp),records in sorted(eligible.items()):
        panel.append({"hla":hla,"peptide":peptide,"assay":assay,"temperature_C":str(temp.normalize()),
                      "measured_hours":str(median([x[0] for x in records])),
                      "replicates":len(records),"pmids":sorted({x[1] for x in records if x[1]}),
                      "reference_iris":sorted({x[2] for x in records})})
    qc["unique_conditions_after_exclusion"]=len(panel)
    qc["no_pmid_after_exclusion"]=sum(not r["pmids"] for r in panel)
    qc["zero_median_after_exclusion"]=sum(Decimal(r["measured_hours"])==0 for r in panel)
    need(qc["raw"]==sum(k[0] for k in PANEL.values()),"Combined external panel count invalid")
    return panel,dict(qc)


def arm_for(hla,length):
    return "HLA-C" if hla.startswith("HLA-C") else ("AB_9" if length==9 else "AB_non9")


def ranks(values):
    result=[0.0]*len(values)
    order=sorted(range(len(values)),key=values.__getitem__)
    offset=0
    for _,group in itertools.groupby(order,key=values.__getitem__):
        indices=list(group)
        average=offset+(len(indices)+1)/2
        for i in indices:
            result[i]=average
        offset+=len(indices)
    return result


def spearman(x,y):
    if min(len(set(x)),len(set(y)))<2:
        return None
    return correlation(ranks(x),ranks(y))


def primary(row):
    g=PLAN["gate"]
    return row["assay"]==g["primary_assay"] and Decimal(row["temperature_C"])==g["primary_temperature_c"]


def groups(rows, predictions=None, known=(), include_zero=False):
    strata=defaultdict(list)
    for row in rows:
        if include_zero or Decimal(row["measured_hours"])>0:
            strata[row["hla"],len(row["peptide"]),row["assay"],row["temperature_C"]].append(row)
    result=[]
    for (hla,length,assay,temp),q in sorted(strata.items()):
        x=[Decimal(r["measured_hours"]) for r in q]
        y=None
        if predictions is not None:
            y=[predictions[(r["hla"],r["peptide"])] for r in q]
        result.append({"group":arm_for(hla,length),"hla":hla,"length":length,"assay":assay,"temperature_C":temp,
            "published_DTU_HLA":hla in known,"n":len(q),"measured_ties":len(x)-len(set(x)),
            "predicted_ties":None if y is None else len(y)-len(set(y)),
            "rho":None if y is None else spearman(x,y)})
    return result


def potential(panel):
    fixed=PLAN["gate"]
    positive=groups([r for r in panel if primary(r)])
    result={}
    for name in ("AB_9","AB_non9","HLA-C"):
        q=[r for r in positive if r["group"]==name and r["n"]>=fixed["min_unique_per_stratum"]
           and r["measured_ties"]<r["n"]-1]
        n=sum(r["n"] for r in q)
        result[name]={"qualifying_strata":len(q),"qualifying_observations":n,
                      "potentially_sufficient":n>=fixed["min_unique_per_group"] and len(q)>=fixed["min_strata_per_group"]}
    return result


def gate_report(panel, scores, proven_independence, known, engineering_pass):
    """Results are private. No performance-based adjustment of strata or thresholds."""
    cfg=PLAN["gate"]
    primary_rows=[r for r in panel if primary(r)]
    primary_strata=groups(primary_rows,scores,known)
    all_strata=groups(panel,scores,known)
    reasons=[]
    extra=[]
    summaries={}
    def reduce(values):
        eligible=[v for v in values if v["n"]>=cfg["min_unique_per_stratum"] and v["rho"] is not None]
        return {"n":sum(v["n"] for v in eligible),"strata":len(eligible),
                "macro_rho":mean(v["rho"] for v in eligible) if eligible else None}
    def sufficient(summary):
        return summary["n"]>=cfg["min_unique_per_group"] and summary["strata"]>=cfg["min_strata_per_group"]
    for name in ("AB_9","AB_non9","HLA-C"):
        summary=reduce(r for r in primary_strata if r["group"]==name)
        summaries[name]=summary
        if not sufficient(summary):
            (extra if name=="HLA-C" else reasons).append(f"{name}: insufficient positive SPA 37 °C coverage")
        elif summary["macro_rho"]<cfg["min_macro_spearman"]:
            reasons.append(f"{name}: macro Spearman below preregistered threshold")
    for length in (12,13,14):
        summary=reduce(r for r in primary_strata if r["length"]==length)
        summaries[f"length_{length}"]=summary
        if not sufficient(summary):
            extra.append(f"{length}-mer: insufficient positive SPA 37 °C coverage")
        elif summary["macro_rho"]<=cfg["reverse_support"]:
            reasons.append(f"{length}-mer: sufficiently supported reverse direction")
    per_assay=defaultdict(list)
    for r in all_strata:
        if (r["assay"],Decimal(r["temperature_C"]))!=(cfg["primary_assay"],cfg["primary_temperature_c"]):
            per_assay[(r["assay"],r["temperature_C"],r["group"])].append(r)
    secondary={"|".join(k):reduce(v) for k,v in sorted(per_assay.items())}
    for name,r in secondary.items():
        if sufficient(r) and r["macro_rho"]<=cfg["reverse_support"]:
            reasons.append(f"{name}: sufficiently supported reverse direction")
    if not proven_independence:
        reasons.append("Training-source independence could not be established")
    if not engineering_pass:
        reasons.append("Engineering coverage and mask checks not passed")
    status="FAIL" if reasons else "PASS_WITH_EXTRAPOLATION" if extra else "PASS"
    return {"status":status,"reasons":reasons,"extrapolation":extra,
            "primary_groups":summaries,"secondary_groups":secondary},all_strata
