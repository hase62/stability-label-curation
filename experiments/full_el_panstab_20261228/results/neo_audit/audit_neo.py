#!/usr/bin/env python3
"""Read-only CPU audit of frozen Neo/IMPROVE labels, scores and distributions."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import io
import itertools
import json
import math
import os
from pathlib import Path
import re
import statistics
import subprocess
import zipfile

for key in ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS","NUMEXPR_NUM_THREADS",
            "BLIS_NUM_THREADS","VECLIB_MAXIMUM_THREADS"):
    os.environ[key] = "1"
os.environ["CUDA_VISIBLE_DEVICES"] = ""
import numpy as np

FULL = "full-el-im-20261220-v1"
PAN = "full-el-panstab-20261228-v1"
OFFICIAL = "hla_main_el20_im30_recovery_20261115T134103Z"
PAN_REF = "e278889904fa73ef44a7bf007ed7a883b8c7d5f3"
A_REF = "1a85d4bd5ea83f82b8d048071961e5bae4a9495d"
OLD_REF = "e4b6b8ddf2dcccc0b14f4621445d1d63cb70f8ab"
TAG = "el20-im30-v1.0.3"
ARCHIVE_SHA = "0d152a452756cf2e0014ffced6afc25118e7c11cf1f626b26e49f50f79edffaa"
EXPERIMENTS = {FULL:"experiments/full_el_im_20261220",PAN:"experiments/full_el_panstab_20261228"}
COHORTS = {"IMPROVE":(7788,227),"Neo":(267,57)}
SEEDS = (42,123,456)
AA = "ACDEFGHIKLMNPQRSTVWY"
IMPROVE_MEMBER = "data/01_data/01_Validated_neoepitopes.txt"
FEATURE_MEMBER = "data/02_feature_data/02_Validated_neoepitopes_calculated_features.tsv"
LINKS = {
    "BigMHC original":"https://doi.org/10.1038/s42256-023-00694-6",
    "BigMHC v4 archive":"https://doi.org/10.17632/dvmz6pkzvb.4",
    "MANAFEST original":"https://doi.org/10.1158/2326-6066.CIR-18-0129",
    "IMPROVE original":"https://doi.org/10.3389/fimmu.2024.1360281",
    "MHCnuggets score scale":"https://pmc.ncbi.nlm.nih.gov/articles/PMC7056596/",
    "PRIME ranks":"https://github.com/GfellerLab/PRIME",
}


def req(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def bsha(data):
    return hashlib.sha256(data).hexdigest()


def digest(value):
    return bsha(json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False).encode())


def read(path):
    return json.loads(path.read_bytes())


def records(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def table(path, values):
    req(values,f"Cannot write empty table {path.name}")
    with path.open("w",encoding="utf-8",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(values[0]),lineterminator="\n")
        writer.writeheader()
        writer.writerows(values)


def canonical(raw):
    m=re.fullmatch(r"HLA-([ABC])\*?([0-9]{2,3}):([0-9]{2,3})",raw)
    return f"HLA-{m[1]}*{m[2]}:{m[3]}" if m else None


def peptide(raw):
    return raw.strip().upper()


def finite(raw):
    try:
        value=float(raw)
    except (ValueError,TypeError):
        return None
    return value if math.isfinite(value) else None


def metrics(labels, scores):
    """Threshold-group AP and integer doubled Mann–Whitney credit."""
    req(len(labels)==len(scores),"Score/label lengths differ")
    p=sum(labels)
    n=len(labels)-p
    tp=fp=credit2=0
    terms=[]
    ordered=sorted(zip(scores,labels,strict=True),reverse=True)
    for _, tied in itertools.groupby(ordered,lambda r:r[0]):
        values=list(tied)
        positive=sum(y for _,y in values)
        negative=len(values)-positive
        tp+=positive
        fp+=negative
        credit2+=positive*(2*(n-fp)+negative)
        if positive:
            terms.append(positive/p*tp/(tp+fp))
    return (math.fsum(terms) if p else None,
            credit2/(2*p*n) if p*n else None,credit2,p*n)


def decomposition(rows, labels, scores, info):
    p=sum(labels)
    ap,auc,total_credit,total_pairs=metrics(labels,scores)
    groups=defaultdict(list)
    for i,row in enumerate(rows):
        groups[row["hla"]].append(i)
    strata, inside, credit, defined = [],0,0,[]
    for allele,indices in sorted(groups.items()):
        y=[labels[i] for i in indices]
        a,u,c,pairs=metrics(y,[scores[i] for i in indices])
        strata.append({**info,"hla":allele,"n":len(y),"positive":sum(y),"negative":len(y)-sum(y),
                       "within_pairs":pairs,"AP":a,"AUROC":u,
                       "AUROC_status":"defined" if u is not None else "undefined_single_class"})
        inside+=pairs
        credit+=c
        if u is not None:
            defined.append(u)
    across=total_pairs-inside
    u_in=credit/(2*inside) if inside else None
    u_out=(total_credit-credit)/(2*across) if across else None
    recon=((u_in or 0)*inside+(u_out or 0)*across)/total_pairs if total_pairs else None
    req((auc is None and recon is None) or abs(auc-recon)<2e-15,"Pooled credit fails decomposition")
    return {**info,"n":len(labels),"positive":p,"negative":len(labels)-p,"AP":ap,
            "pooled_AUROC":auc,"within_HLA_AUROC":u_in,"between_HLA_AUROC":u_out,
            "macro_HLA_AUROC":statistics.fmean(defined) if defined else None,
            "n_HLA":len(groups),"n_HLA_both_classes":len(defined),
            "total_pairs":total_pairs,"within_pairs":inside,"between_pairs":across,
            "within_fraction":inside/total_pairs if total_pairs else None,
            "between_fraction":across/total_pairs if total_pairs else None,
            "reconstructed_AUROC":recon},strata


class Audit:
    def __init__(self,args):
        self.args=args
        self.events={}
        self.legacy=args.runs/FULL
        self.pan_parent=args.runs/PAN
        self.current=self.pan_parent/"all18"
        self.task25=args.runs/"task-2_25-independent-neoepitope-evaluation/resumed"
        self.collection=self.current/"downloaded"/args.remote_snapshot
        self.source=self.pan_parent/"continuation_source"
        self.old=self.legacy/"source"
        self.out=args.output
        self.private=args.private

    def observe(self,path,expected=None):
        h=sha(path)
        req(expected is None or h==expected,f"SHA-256 mismatch: {path.name}")
        for root,base in ((self.args.runs,"runs"),(self.args.data,"data")):
            if path.is_relative_to(root):
                name=f"{base}/{path.relative_to(root)}"
                break
        else:
            raise ValueError("Input outside configured read-only roots")
        self.events[name]={"sha256":h,"size":path.stat().st_size}
        return h

    def git_blob(self,ref,relative,repository=None):
        git=repository or self.source
        blob=subprocess.check_output(["git","-C",str(git),"show",f"{ref}:{relative}"],
                                     env={**os.environ,"GIT_OPTIONAL_LOCKS":"0"})
        self.events[f"git:{ref}:{relative}"]={"sha256":bsha(blob),"size":len(blob)}
        return blob

    def cohorts(self):
        old_file=self.old/EXPERIMENTS[FULL]/"inputs.lock.json"
        self.observe(old_file,bsha(self.git_blob(OLD_REF,EXPERIMENTS[FULL]+"/inputs.lock.json",self.old)))
        old=read(old_file)
        self.observe(self.current/"launch.json")
        marker=read(self.current/"launch.json")
        req(marker["implementation_commit"]==PAN_REF,"Wrong fixed PanStab implementation")
        self.observe(self.current/"inputs.lock.json",marker["inputs_lock_sha256"])
        pan=read(self.current/"inputs.lock.json")
        req(old["sources"]==pan["sources"] and old["cohorts"]==pan["cohorts"],"Different source/cohort locks")
        self.locks={FULL:old,PAN:pan}
        self.git_blob(OLD_REF,EXPERIMENTS[FULL]+"/inputs.py",self.old)
        for file in ("inputs.py","results.py","run.py","plan.json"):
            self.git_blob(PAN_REF,EXPERIMENTS[PAN]+"/"+file)
        inputs=("Neo.json","IMPROVE.json","IM_train.npy","peptides.npy","alleles.json")
        for root,lock in ((self.legacy,old),(self.current,pan)):
            for name in inputs:
                self.observe(root/"prepared"/name,lock["prepared"][name])
                req(lock["prepared"][name]==old["prepared"][name],"Legacy and PanStab inputs differ")
        self.bundle={name:read(self.legacy/"prepared"/f"{name}.json") for name in COHORTS}
        by={}
        for name,d in self.bundle.items():
            ids=[r["source_id"] for r in d["rows"]]
            req(len(set(ids))==len(ids)==len(d["labels"])==COHORTS[name][0]
                and set(d["labels"])=={0,1} and sum(d["labels"])==COHORTS[name][1]
                and digest(ids)==d["hashes"]["ids"] and d["hashes"]==old["cohorts"][name],"Invalid frozen cohort")
            by[name]=[(r["hla"],r["peptide"],y) for r,y in zip(d["rows"],d["labels"],strict=True)]
        with zipfile.ZipFile(self.archive) as z:
            self.raw_neo=list(csv.DictReader(io.TextIOWrapper(z.open("im_test.csv"),encoding="utf-8-sig")))
            raw_im=list(csv.DictReader(io.TextIOWrapper(z.open("im_train.csv"),encoding="utf-8-sig")))
        p=self.legacy/"prepared"
        im=np.load(p/"IM_train.npy",allow_pickle=False)
        sequence=np.load(p/"peptides.npy",mmap_mode="r",allow_pickle=False)
        alleles=read(p/"alleles.json")
        train=[]
        req(len(set(map(int,im["row"])))==len(im)==6122 and int(im["y"].sum(dtype=np.int64))==1372,"Training population differs")
        for r in im:
            j=int(r["row"])
            hla=alleles[int(r["hla"])]
            seq=sequence[int(r["pep"])].decode("ascii")
            y=int(r["y"])
            raw=raw_im[j-1]
            req(j>0 and (canonical(raw["mhc"]),peptide(raw["pep"]),int(raw["tgt"]))==(hla,seq,y),
                "Prepared IM row/source mismatch")
            train.append((hla,seq,y))
        self.pop={"IM_train":train,**by}

    def label_audit(self):
        source=self.raw_neo
        req(len(source)==937 and {r["tgt"] for r in source}=={"0","1"},"Bad released im_test")
        freeze_path=self.task25/"reports/eligibility_frozen.json"
        self.observe(freeze_path)
        freeze=read(freeze_path)
        for name,h in freeze["manifest_hashes"].items():
            self.observe(self.task25/name,h)
        identity=records(self.task25/"cohorts/all_source_identities.jsonl")
        exclusions=records(self.task25/"cohorts/exclusions.jsonl")
        original_primary=records(self.task25/"cohorts/primary.jsonl")
        outcomes_path=self.task25/"predictions/associated_outcomes.jsonl"
        original_seal=self.task25/"reports/finalization_manifest.json"
        self.observe(original_seal)
        self.observe(outcomes_path,read(original_seal)["run_artifacts"]["predictions/associated_outcomes.jsonl"])
        old_labels={r["source_id"]:r["label"] for r in records(outcomes_path)}
        fixed=self.bundle["Neo"]
        req(len(source)==len(identity),"Missing frozen pre-label source rows")
        audit=[]
        local=[]
        index={}
        def add(test,scope,n,result,note):
            audit.append({"scope":scope,"check":test,"count":n,"status":result,"detail":note})
        discrepancies=Counter()
        for i,(raw,row) in enumerate(zip(source,identity,strict=True),1):
            key=f"im_test.csv:row:{i:012d}"
            pair=(canonical(raw["mhc"].strip()),peptide(raw["pep"]))
            req(row["source_id"]==key and row["row_index"]==i and row["source_line_number"]==i+1
                and (row["raw_hla"],row["raw_peptide"])==(raw["mhc"],raw["pep"])
                and (row["hla"],row["peptide"])==pair,"Mismatch in authenticated original inventory")
            index[key]=(raw,pair,row)
        req([r["source_id"] for r in original_primary]==[r["source_id"] for r in fixed["rows"]],
            "Current ordered Neo IDs differ from original Task 2.25 primary")
        for target,y in zip(fixed["rows"],fixed["labels"],strict=True):
            raw,pair,original=index[target["source_id"]]
            i=original["row_index"]
            errors=[]
            for check,passed in (("row_locator",target["row_index"]==i and target["source_line_number"]==i+1),
                    ("source_peptide",pair[1]==target["peptide"] and raw["pep"]==target["raw_peptide"]),
                    ("HLA_normalization",pair[0]==target["hla"] and raw["mhc"]==target["raw_hla"]),
                    ("label",int(raw["tgt"])==y==old_labels[target["source_id"]]),
                    ("peptide_component",target["cluster_id"]==original["cluster_id"])):
                if not passed:
                    discrepancies[check]+=1
                    errors.append(check)
            local.append({"source_data_row":i,"result":";".join(errors) or "match"})
        if self.private is not None:
            table(self.private/"neo_row_crosscheck.csv",local)
        for key in ("row_locator","source_peptide","HLA_normalization","label","peptide_component"):
            add(key,"frozen_267",discrepancies[key],"PASS" if not discrepancies[key] else "FAIL","Mismatch count")
        req(not discrepancies,"Frozen Neo differs from released source")
        direct={r["source_id"]:r["primary_first_exclusion"] for r in exclusions}
        req(len(direct)==len(exclusions),"Duplicate Task 2.25 exclusion IDs")
        retained=[]
        cuts=Counter()
        remaining=len(source)
        remaining_pos=sum(int(r["tgt"]) for r in source)
        add("unfiltered_source","selection_flow",remaining,"VERIFIED",f"{remaining_pos} positive")
        for key,(raw,pair,row) in index.items():
            seq=pair[1]
            if len(seq)!=9 or not set(seq)<=set(AA):
                reason="invalid_or_non_ninemer"
            elif pair[0] is None or "unsupported_or_ambiguous_HLA" in row["exclusion_flags"]:
                reason="unsupported_or_ambiguous_HLA"
            elif row["EL_train_peptide"]:
                reason="EL_training_peptide_overlap"
            elif row["IM_train_peptide"]:
                reason="IM_training_peptide_overlap"
            else:
                reason=None
            req(reason==row["primary_first_exclusion"]==direct.get(key),"Historical exclusion evidence differs")
            if reason is None:
                retained.append(key)
            else:
                cuts[(reason,"n")]+=1
                cuts[(reason,"pos")]+=int(raw["tgt"])
        req(retained==[r["source_id"] for r in original_primary] and len(retained)==267,
            "Replayed selection did not recover all ordered rows")
        for kind in ("invalid_or_non_ninemer","unsupported_or_ambiguous_HLA",
                     "EL_training_peptide_overlap","IM_training_peptide_overlap"):
            count=cuts[(kind,"n")]
            pos=cuts[(kind,"pos")]
            remaining-=count
            remaining_pos-=pos
            add(kind,"selection_flow",count,"VERIFIED",f"{pos} positives excluded; {remaining} remain ({remaining_pos} positive)")
        add("outcome_quality_exclusions","selection_flow",0,"VERIFIED","No outcome exclusion in authenticated primary")
        nine=[r for r in source if len(peptide(r["pep"]))==9]
        self.neo_sets={"source_937":source,"length_9_281":nine,"frozen_267":[index[k][0] for k in retained]}
        train_peps={s for _,s,_ in self.pop["IM_train"]}
        req(len(nine)==281 and remaining_pos==57 and not any(peptide(r["pep"]) in train_peps
                 for r in self.neo_sets["frozen_267"]),"Nine-mer count or training exposure differs")
        add("exact_full_IM_peptide_overlap","frozen_267",0,"VERIFIED","Compared with actual 6,122-row full-length IM fit")
        for name,rows in self.neo_sets.items():
            for key_fn,group in ((lambda r:peptide(r["pep"]),"peptide"),
                                  (lambda r:(peptide(r["pep"]),canonical(r["mhc"].strip())),"peptide_HLA")):
                keys=defaultdict(list)
                for r in rows:
                    keys[key_fn(r)].append(int(r["tgt"]))
                repeats=[v for v in keys.values() if len(v)>1]
                conflicts=[v for v in repeats if len(set(v))>1]
                add(f"{group}_repeated_groups",name,len(repeats),"OBSERVED","Not independent assay counts")
                add(f"{group}_mixed_label_groups",name,len(conflicts),"OBSERVED",
                    "Different HLA or assay contexts can produce mixed labels" if group=="peptide" else
                    "Same peptide-HLA mixed labels require source-context review")
        return audit

    def source_provenance(self, audit):
        root=self.args.runs/"manuscript-provenance-audit-20261029/partB"
        receipt=root/"execution_receipt.json"
        self.observe(receipt)
        old=read(receipt)
        req(old["original_archive_sha256"]==ARCHIVE_SHA,"Prior provenance audit on different input")
        self.observe(self.task25/"cohorts/primary.jsonl",old["identity_manifest_hashes"]["cohorts/primary.jsonl"])
        prior=root/"neo_source_provenance_coverage.csv"
        self.observe(prior)
        published=[]
        with prior.open(encoding="utf-8-sig",newline="") as stream:
            for row in csv.DictReader(stream):
                if row["metric"].startswith(("verified_original","verified_unique","candidate_")) or row["metric"] in {
                        "exact_pair_source_candidate","No verifiable source match"}:
                    published.append(row)
        table(self.out/"NEO_PROVENANCE_COVERAGE.csv",published)
        panel=self.args.data/"manuscript_provenance_audit_20261029/manafest.csv"
        if panel.is_file():
            recorded=self.args.data/"manuscript_provenance_audit_20261029/manafest_attempt_0.receipt.json"
            self.observe(recorded)
            meta=read(recorded)
            expected=next((v for k,v in meta.items() if "sha256" in k.lower() and isinstance(v,str)
                           and len(v)==64),None)
            req(expected is not None,"MANAFEST receipt has no content hash")
            self.observe(panel,expected)
            with panel.open(encoding="utf-8-sig",newline="") as f:
                ref=defaultdict(set)
                for r in csv.DictReader(f):
                    ref[(canonical(r["mhc"].strip()),peptide(r["pep"]))].add(int(r["tgt"]))
            n=Counter()
            for raw in self.neo_sets["frozen_267"]:
                hits=ref.get((canonical(raw["mhc"].strip()),peptide(raw["pep"])))
                if hits:
                    n["exact_pair"]+=1
                    if hits=={int(raw["tgt"])}:
                        n["unambiguous_label_agreement"]+=1
                    elif int(raw["tgt"]) not in hits:
                        n["label_disagreement_candidate"]+=1
                    else:
                        n["ambiguous_reference_labels"]+=1
            for key in ("exact_pair","unambiguous_label_agreement","label_disagreement_candidate","ambiguous_reference_labels"):
                audit.append({"scope":"MANAFEST_pair_candidates_frozen_267","check":key,"count":n[key],
                              "status":"CANDIDATE","detail":"Pair match alone cannot establish original assay or patient"})
        return published

    def official_subset(self):
        rows=[]
        for subset, source in self.neo_sets.items():
            labels=[int(r["tgt"]) for r in source]
            for column in list(source[0])[3:]:
                is_rank=column.endswith("_Ranks")
                values=[finite(r[column]) for r in source]
                req(all(v is not None for v in values),"Unaccounted missing predictor values")
                scores=[-v for v in values] if is_rank else values
                a,u,_,_=metrics(labels,scores)
                role=("percentile_rank" if is_rank else "pre-softmax output" if column=="TransPHLA"
                      else "normalized BA/EL-derived score" if column.startswith("MHCnuggets")
                      else "BigMHC probability-derived score" if column.startswith("BigMHC")
                      else "released raw predictor score")
                rows.append({"subset":subset,"predictor_column":column,"n":len(source),"positive":sum(labels),
                             "score_kind":role,"better":"lower" if is_rank else "higher","AP":a,"AUROC":u})
        return rows

    def vector(self,path,record,key,stage,cohort):
        expected=record["vectors"][f"{stage}_{cohort}"]
        d=self.bundle[cohort]
        ids=[r["source_id"] for r in d["rows"]]
        self.observe(path,expected["sha256"])
        vector=records(path)
        req(record["key"]==key and record["strict_reload"] is True and expected["n"]==len(ids)==len(vector)
            and expected["ids"]==digest(ids)==d["hashes"]["ids"]
            and ids==[r["source_id"] for r in vector],"Prediction ordering/identity differs")
        return [r["positive_probability"] for r in vector]

    def fits(self):
        outputs=[]
        official=list(csv.DictReader(io.StringIO(self.git_blob(TAG,"manuscript/source_data/OFFICIAL_ENSEMBLE_METRICS.csv").decode())))
        for row in official:
            cohort,stage=row["cohort"],row["stage"]
            info={"family":"official_7_model_ensemble","arm":"Official","seed":"","stage":stage,"cohort":cohort}
            f=self.args.runs/OFFICIAL/"private/official_predictions"/f"ensemble_{stage}_{cohort}.jsonl"
            if not f.is_file():
                outputs.append((info,None,None,None,"MISSING_LOCAL_VECTOR"))
                continue
            checksum=self.observe(f,row["score_sha256"])
            data=records(f)
            d=self.bundle[cohort]
            req([r["source_id"] for r in data]==[r["source_id"] for r in d["rows"]] and
                (len(data),sum(d["labels"]))==(int(row["n"]),int(row["positive"])),"Wrong official evaluation identities")
            outputs.append((info,[r["positive_probability"] for r in data],row,checksum,"VERIFIED_PUBLIC"))
        plan=json.loads(self.git_blob(PAN_REF,EXPERIMENTS[PAN]+"/plan.json"))
        owners={k:host for host,lanes in plan["roles"].items() for lane in lanes for k in lane}
        for family,keys,base in ((FULL,[f"A_{s}" for s in SEEDS],self.legacy),(PAN,sorted(owners),self.current)):
            exp=EXPERIMENTS[family]
            for key in keys:
                arm,seed=key.split("_")
                owner=plan["legacy_a"][key] if family==FULL else owners[key].lower().replace("-","_")
                ref_folder=f"{exp}/results/{owner}/{key}"
                rp=base/"workers"/key/"predictions_complete.json"
                pred_dir=base/"predictions_private"/key
                packet=None
                public=None
                if rp.is_file():
                    self.observe(rp)
                    packet=read(rp)
                    authority=read(base/"launch.json")
                    software=authority.get("fit_implementations",{}).get(key,authority["implementation_commit"])
                    lock=self.locks[family]
                    match={"implementation":software,"input_digest":digest(lock),"initial":lock["initial_state"][seed],
                           "mask":lock["mask_ids"][arm],"plan":authority["plan_sha256"]}
                    req(match==packet["boundary"] and packet["strict_reload"] is True,"Fit manifest boundary differs")
                    if family==FULL:
                        public=json.loads(self.git_blob(A_REF,ref_folder+"/receipt.json",self.old))
                        point_bytes=self.git_blob(A_REF,ref_folder+"/metrics.csv",self.old)
                    else:
                        rd=self.collection/ref_folder
                        roster=rd.parent/"manifest.json"
                        if roster.is_file() and (rd/"receipt.json").is_file():
                            self.observe(roster)
                            self.observe(rd/"receipt.json",read(roster)["keys"][key])
                            self.observe(rd/"metrics.csv")
                            public=read(rd/"receipt.json")
                            point_bytes=(rd/"metrics.csv").read_bytes()
                        else:
                            rd=base/"packets"/owner/key
                            if (rd/"receipt.json").is_file():
                                self.observe(rd/"receipt.json")
                                self.observe(rd/"metrics.csv")
                                public=read(rd/"receipt.json")
                                point_bytes=(rd/"metrics.csv").read_bytes()
                    if public is not None:
                        req(public["status"]=="PASS" and public["key"]==key and public["boundary"]==match
                            and public["cohorts"]==lock["cohorts"] and public["predictions"]==packet["vectors"]
                            and bsha(point_bytes)==public["files"]["metrics.csv"],"Saved aggregate lineage differs")
                        points={(r["cohort"],r["stage"]):r for r in csv.DictReader(io.StringIO(point_bytes.decode()))}
                for cohort,stage in itertools.product(COHORTS,("EL20","IM30")):
                    info={"family":"full_length_A" if family==FULL else "PanStab","arm":arm,"seed":int(seed),
                          "stage":stage,"cohort":cohort}
                    path=pred_dir/f"{stage}_{cohort}.jsonl"
                    if packet is None or not path.is_file():
                        reason=("MISSING_REMOTE_ROW_VECTOR" if owner=="z690_1" else "NO_COMPLETED_LOCAL_VECTOR")
                        outputs.append((info,None,None,None,reason))
                    else:
                        values=self.vector(path,packet,key,stage,cohort)
                        outputs.append((info,values,points[cohort,stage] if public else None,sha(path),
                                        "VERIFIED_PUBLIC" if public else "VERIFIED_COMPLETION_ONLY"))
        return outputs

    def hla_performance(self):
        pair, strata, inventory=[],[],[]
        for info,scores,expected,checksum,status in self.fits():
            inventory.append({**info,"verification":status,"score_sha256":checksum,
                              "AP_AUROC_reference_verified":bool(expected)})
            if scores is None:
                continue
            req(all(finite(s) is not None and 0<=s<=1 for s in scores),"Non-probability in frozen vector")
            bundle=self.bundle[info["cohort"]]
            row,hs=decomposition(bundle["rows"],bundle["labels"],scores,info)
            if expected:
                req(abs(row["AP"]-float(expected["AP"]))<=2e-13 and
                    abs(row["pooled_AUROC"]-float(expected["AUROC"]))<=2e-13,"Published AP/AUROC differs")
            row["AP_AUROC_reference_verified"]=bool(expected)
            pair.append(row)
            strata.extend(hs)
        pooling=defaultdict(list)
        for r in pair:
            if r["seed"]:
                pooling[(r["family"],r["arm"],r["stage"],r["cohort"])].append(r)
        fields=("AP","pooled_AUROC","within_HLA_AUROC","between_HLA_AUROC","macro_HLA_AUROC","reconstructed_AUROC")
        for vals in pooling.values():
            if {r["seed"] for r in vals}==set(SEEDS):
                combined={**vals[0],"seed":"mean_3"}
                for metric in fields:
                    combined[metric]=statistics.fmean(r[metric] for r in vals) if all(r[metric] is not None for r in vals) else None
                combined["AP_AUROC_reference_verified"]=all(r["AP_AUROC_reference_verified"] for r in vals)
                pair.append(combined)
        return pair,strata,inventory

    def binding_summaries(self):
        improve=self.args.data/"improve_paper/data.zip"
        self.observe(improve,self.locks[FULL]["sources"]["improve"])
        with zipfile.ZipFile(improve) as z:
            source=z.read(IMPROVE_MEMBER)
            raw=list(csv.DictReader(io.StringIO(source.decode("utf-8-sig")),delimiter="\t"))
            features=list(csv.DictReader(io.StringIO(z.read(FEATURE_MEMBER).decode("utf-8-sig")),delimiter="\t"))
        by_feature=defaultdict(list)
        def key(row):
            return tuple(row[f] for f in ("identity","Sample","Patient","HLA_allele","Mut_peptide","cohort","response"))
        for r in features:
            by_feature[key(r)].append(r)
        lines=source.splitlines(keepends=True)
        observed=[]
        for r,y in zip(self.bundle["IMPROVE"]["rows"],self.bundle["IMPROVE"]["labels"],strict=True):
            i=r["source_row_index"]
            o=raw[i-1]
            resp={"yes":1,"1":1,"no":0,"0":0}.get(o["response"].strip().lower())
            req(bsha(lines[i])==r["source_row_sha256"] and r["source_line_number"]==i+1 and
                (canonical(o["HLA_allele"].strip()),peptide(o["Mut_peptide"]),resp,o["identity"])
                ==(r["hla"],r["peptide"],y,r["original_observation_id"]),"IMPROVE label or original source locator differs")
            candidates=by_feature.get(key(o),[])
            values={tuple(v[c] for c in ("RankEL_4.1","RankBA_4.1","Stability")) for v in candidates}
            observed.append((o,y,next(iter(values)) if len(values)==1 else (None,None,None)))
        data=[]
        private_stability=[]
        def add(cohort,measure,model,units,vector,source_path,*,output=data):
            observed_scores=[(finite(v),y) for v,y in vector]
            for kind,label in (("all",None),("positive",1),("negative",0)):
                subset=[score for score,y in observed_scores if (label is None or y==label)]
                defined=[s for s in subset if s is not None]
                q=np.quantile(defined,[.25,.5,.75]).tolist() if len(defined)>=10 else [None]*3
                output.append({"cohort":cohort,"measure":measure,"model":model,"units":units,"class":kind,
                             "n":len(subset),"available":len(defined),"q25":q[0],"median":q[1],"q75":q[2],
                             "source":source_path})
        y=self.bundle["Neo"]["labels"]
        neo=self.neo_sets["frozen_267"]
        add("Neo","published rank (head not encoded in header)","NetMHCpan 4.1","percentile",zip([r["NetMHCpan-4.1_Ranks"] for r in neo],y),"BigMHC v4 im_test.csv")
        add("Neo","affinity-derived score","MHCnuggets 2.4.0","normalized score",zip([r["MHCnuggets-2.4.0"] for r in neo],y),"BigMHC v4 im_test.csv")
        for i,(measure,model,units) in enumerate((("EL rank","NetMHCpan 4.1","percentile"),
                      ("BA rank","NetMHCpan 4.1","percentile"),("predicted stability","NetMHCstabpan 1.0","original paper feature scale"))):
            if measure=="predicted stability":
                # Only coverage exits the run. Optional distribution stays in private.
                if self.private is not None:
                    add("IMPROVE",measure,model,units,[(v[i],y) for _,y,v in observed],FEATURE_MEMBER,
                        output=private_stability)
                data.append({"cohort":"IMPROVE","measure":measure,"model":model,"units":units,"class":"all",
                             "n":len(observed),"available":sum(finite(v[i]) is not None for _,_,v in observed),
                             "q25":None,"median":None,"q75":None,
                             "source":"IMPROVE released features; no stability values distributed"})
            else:
                add("IMPROVE",measure,model,units,[(v[i],y) for _,y,v in observed],FEATURE_MEMBER)
        data.append({"cohort":"IM_train","measure":"BA/EL rank and half-life","model":"","units":"","class":"all",
                     "n":len(self.pop["IM_train"]),"available":0,"q25":None,"median":None,"q75":None,
                     "source":"No authenticated common score vector in the locked training inputs"})
        if private_stability:
            table(self.private/"restricted_stability_summary.csv",private_stability)
        return data


def group_counts(population):
    counts=Counter(h for h,_,_ in population)
    positives=Counter(h for h,_,y in population if y)
    return counts,positives


def distributions(populations):
    records=[]
    for scope in ("all_lengths","9mer"):
        filtered={name:[r for r in values if scope=="all_lengths" or len(r[1])==9]
                  for name,values in populations.items()}
        training,train_pos=group_counts(filtered["IM_train"])
        for cohort,values in filtered.items():
            n=len(values)
            levels=defaultdict(list)
            for row in values:
                h,seq,_=row
                count=training[h]
                bucket=("0" if not count else "1-9" if count<10 else "10-49" if count<50 else "50+")
                tests=(("all","all"),("HLA",h),("locus",h.split("*")[0]),("length",str(len(seq))),
                       ("training_HLA_support",bucket),("training_positive_support","0" if not train_pos[h]
                         else "1-4" if train_pos[h]<5 else "5+"))
                for tag in tests:
                    levels[tag].append(row)
            for (axis,label),group in sorted(levels.items()):
                total=len(group)
                p=sum(r[2] for r in group)
                records.append({"cohort":cohort,"analysis":scope,"dimension":axis,"group":label,
                                "n":total,"positive":p,"negative":total-p,"positive_rate":p/total,
                                "fraction_of_cohort":total/n,"training_HLA_n":training[label] if axis=="HLA" else None,
                                "training_HLA_positive":train_pos[label] if axis=="HLA" else None})
    return records


def fractions(counts, alphabet=None):
    total=sum(counts.values())
    return {x:counts.get(x,0)/total for x in (sorted(counts) if alphabet is None else alphabet)}


def jsd(p,q):
    """Base-2 Jensen–Shannon divergence, not its square root."""
    terms=[]
    for k in p.keys()|q.keys():
        a,b=p.get(k,0),q.get(k,0)
        m=(a+b)/2
        for v in (a,b):
            if v:
                terms.append(0.5*v*math.log2(v/m))
    return math.fsum(terms)


def composition(rows, position=None):
    contents=(aa for _,s,_ in rows for aa in s) if position is None else (s[position-1] for _,s,_ in rows)
    return fractions(Counter(contents),AA)


def groups_hla(rows):
    groups=defaultdict(list)
    for r in rows:
        groups[r[0]].append(r)
    return groups


def sequence_tables(populations):
    residue, shift, features=[],[],[]
    for scope in ("all_lengths","9mer"):
        subset={c:[r for r in v if scope=="all_lengths" or len(r[1])==9] for c,v in populations.items()}
        for cohort,rows in subset.items():
            group_by_hla=groups_hla(rows)
            for h,group in [("ALL",rows),*sorted(group_by_hla.items())]:
                if len(group)<10:
                    continue
                cells=[("all_positions",None,group)]
                for k in sorted({len(s) for _,s,_ in group}) if scope=="all_lengths" else ():
                    r=[row for row in group if len(row[1])==k]
                    if len(r)>=10:
                        cells.extend((str(k),j,r) for j in range(1,k+1))
                for length,pos,v in cells:
                    sizes=sum(len(s) for _,s,_ in v) if pos is None else len(v)
                    for aa,p in composition(v,pos).items():
                        if p==0:
                            continue
                        residue.append({"cohort":cohort,"analysis":scope,"hla":h,"length":length,
                                        "position":pos,"amino_acid":aa,"n_peptides":len(v),
                                        "residue_denominator":sizes,"frequency":p})
            for name,fn in (
                ("hydrophobic_fraction",lambda s:sum(a in "AVILMFWY" for a in s)/len(s)),
                ("aromatic_fraction",lambda s:sum(a in "FWY" for a in s)/len(s)),
                ("basic_fraction",lambda s:sum(a in "KRH" for a in s)/len(s)),
                ("acidic_fraction",lambda s:sum(a in "DE" for a in s)/len(s)),
                ("charge_proxy_per_residue",lambda s:sum((a in "KR")-(a in "DE") for a in s)/len(s))):
                for klass,group in (("all",rows),("positive",[r for r in rows if r[2]]),
                                    ("negative",[r for r in rows if not r[2]])):
                    if len(group)>=10:
                        v=[fn(seq) for _,seq,_ in group]
                        q=np.quantile(v,[.25,.5,.75]).tolist()
                        features.append({"cohort":cohort,"analysis":scope,"class":klass,"feature":name,"n":len(v),
                                         "mean":statistics.fmean(v),"q25":q[0],"median":q[1],"q75":q[2]})
        train=subset["IM_train"]
        train_hla=groups_hla(train)
        for cohort in COHORTS:
            evaluate=subset[cohort]
            test_hla=groups_hla(evaluate)
            def emit(comparison,hla,feature,ntrain,ntest,value,measure="JS_bits",nh=None):
                shift.append({"cohort":cohort,"analysis":scope,"comparison":comparison,"hla":hla,
                              "feature":feature,"train_n":ntrain,"evaluation_n":ntest,
                              "evaluation_coverage":ntest/len(evaluate),"hla_groups":nh,
                              "divergence_measure":measure,"value":value})
            p=fractions(Counter(r[0] for r in train))
            q=fractions(Counter(r[0] for r in evaluate))
            tv=0.5*math.fsum(abs(p.get(k,0)-q.get(k,0)) for k in p.keys()|q.keys())
            emit("population_mix","ALL","HLA",len(train),len(evaluate),tv,"total_variation")
            emit("population_mix","ALL","HLA",len(train),len(evaluate),jsd(p,q))
            for f,get in (("HLA_locus",lambda r:r[0].split("*")[0]),("peptide_length",lambda r:len(r[1]))):
                emit("population_mix","ALL",f,len(train),len(evaluate),
                     jsd(fractions(Counter(get(r) for r in train)),fractions(Counter(get(r) for r in evaluate))))
            emit("pooled","ALL","amino_acid_composition",len(train),len(evaluate),
                 jsd(composition(train),composition(evaluate)))
            # Compare sequences only within identical HLA and length in the shared 9-mer subset.
            if scope!="9mer":
                continue
            eligible=sorted(h for h in test_hla if len(test_hla[h])>=10 and len(train_hla.get(h,[]))>=10)
            for pos in (None,*range(1,10)):
                feature=f"P{pos}" if pos else "amino_acid_composition"
                parts=[]
                for h in eligible:
                    tr,te=train_hla[h],test_hla[h]
                    value=jsd(composition(tr,pos),composition(te,pos))
                    emit("same_HLA_9mer",h,feature,len(tr),len(te),value,nh=1)
                    parts.append((len(tr),len(te),value))
                if parts:
                    nt=sum(r[1] for r in parts)
                    nr=sum(r[0] for r in parts)
                    emit("same_HLA_9mer_evaluation_weighted","ALL",feature,nr,nt,
                         math.fsum(r[1]*r[2] for r in parts)/nt,nh=len(parts))
    return residue,shift,features


def self_test():
    import random
    rng=random.Random(729)
    for _ in range(100):
        y=[rng.randrange(2) for _ in range(23)]
        s=[rng.randrange(5) for _ in y]
        g=[{"hla":rng.randrange(4)} for _ in y]
        got,_=decomposition(g,y,s,{})
        for field,test in (("pooled_AUROC",lambda i,j:True),("within_HLA_AUROC",lambda i,j:g[i]==g[j]),
                            ("between_HLA_AUROC",lambda i,j:g[i]!=g[j])):
            values=[1 if s[i]>s[j] else 0 if s[i]<s[j] else .5 for i in range(len(y)) if y[i]
                    for j in range(len(y)) if not y[j] and test(i,j)]
            want=statistics.fmean(values) if values else None
            req(got[field]==want,"Tie/stratum calculation disagrees with direct enumeration")
    ap,auc,_,_=metrics([0,1,1,0],[1,1,2,0])
    req(abs(ap-5/6)<1e-15 and auc==.875,"AP tie-group calibration differs")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs",type=Path,required=True,help="Project runs root")
    parser.add_argument("--data",type=Path,required=True,help="Project data root")
    parser.add_argument("--output",type=Path,required=True,help="Audit-only aggregate output directory")
    parser.add_argument("--private",type=Path,help="Optional private row verification directory")
    parser.add_argument("--remote-snapshot",required=True,help="Existing immutable remote collection SHA")
    args=parser.parse_args()
    self_test()
    for key in ("runs","data","output","private"):
        if getattr(args,key) is not None:
            setattr(args,key,getattr(args,key).resolve())
    req(args.output.is_dir() and args.output.is_relative_to(args.runs)
         and args.output.relative_to(args.runs).parts[0]=="neo-cohort-audit-20270102",
         "Write aggregate outputs in the independent Neo audit run")
    if args.private:
        req(args.private.is_dir() and args.private.parent==args.output.parent and args.private!=args.output,
             "Keep private audit output separate")
    audit=Audit(args)
    audit.archive=args.data/"bigmhc_v4/datasets.zip"
    audit.observe(audit.archive,ARCHIVE_SHA)
    audit.cohorts()
    labels=audit.label_audit()
    audit.source_provenance(labels)
    table(audit.out/"NEO_LABEL_AUDIT.csv",labels)
    table(audit.out/"OFFICIAL_NEO_SUBSET_METRICS.csv",audit.official_subset())
    table(audit.out/"COHORT_DISTRIBUTION.csv",distributions(audit.pop))
    a,b,c=sequence_tables(audit.pop)
    for file,data in (("RESIDUE_DISTRIBUTION.csv",a),("SEQUENCE_SHIFT.csv",b),("PEPTIDE_FEATURES.csv",c)):
        table(audit.out/file,data)
    table(audit.out/"BINDING_SCORE_DISTRIBUTION.csv",audit.binding_summaries())
    pair,strata,inventory=audit.hla_performance()
    for file,data in (("HLA_PAIR_AUROC_DECOMPOSITION.csv",pair),("HLA_STRATIFIED_AUROC.csv",strata),
                      ("PREDICTION_INVENTORY.csv",inventory)):
        table(audit.out/file,data)
    (audit.out/"MANIFEST.json").write_text(json.dumps({"analysis":"Neo cohort CPU audit",
        "official_fixed_tag":TAG,"legacy_source_commit":OLD_REF,"legacy_A_results_commit":A_REF,
        "panstab_implementation":PAN_REF,"panstab_collection_snapshot":args.remote_snapshot,
        "versions":{"python":os.sys.version.split()[0],"numpy":np.__version__},
        "gpu_used":False,"training_or_inference":False,"one_thread_env":True,
        "input_files":audit.events,"references":LINKS,
        "proof":{"tied_AUROC_enum":True,"IMPROVE_labels_matched_to_raw":7788,"Neo_labels_matched_to_raw":267,
                 "training_labels_matched_to_raw":6122}},
        indent=2,sort_keys=True)+"\n",encoding="utf-8")
    print(f"Audited {len(pair)} condition estimates and {len(strata)} HLA strata",flush=True)


if __name__=="__main__":
    main()
