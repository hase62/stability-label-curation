"""Strict public-format parser and a private, help-certified standalone adapter."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, InvalidOperation
import itertools
import os
from pathlib import Path
import re
import subprocess

from protocol import digest, need, put, read, sha, text
from stability_label_curation.bigmhc_v4_audit import canonical_hla

REQUIRED = ("pos", "hla", "peptide", "identity", "pred", "thalf(h)", "%rank_stab")
HEADERS = {REQUIRED, (*REQUIRED,"bindlevel"), (*REQUIRED,"exp_stab","bindlevel")}


def parse_stability(output, allele, peptides):
    """Only return canonical (peptide, Thalf hours, stability Pred) rows."""
    expected=set(peptides)
    need(canonical_hla(allele)==allele and len(expected)==len(peptides) and bool(expected),
         "Exactly one canonical HLA and unique peptide input is required")
    need(re.search(r"#\s*NetMHCstabpan\s+version\s+1\.0(?:[abc](?:static)?)?\b",output,re.I),
         "Expected the official 1.0 output banner")
    need(not re.search(r"#\s*Binding affinity prediction included",output,re.I),"Affinity output detected")
    values={}
    header=False
    for line in output.splitlines():
        cols=line.split()
        if not cols:
            continue
        names=[f.lower() for f in cols]
        if names[0]=="pos":
            need(tuple(names) in HEADERS,
                 "Unexpected output columns or affinity output")
            header=True
            continue
        if not header or not re.fullmatch(r"[0-9]+",cols[0]):
            continue
        need(len(cols)>=len(REQUIRED),"Partial predictor output row")
        _,hla,pep,_,pred,hours,_=cols[:7]
        hla=re.sub(r"^(HLA-[ABC])\*",r"\1",hla)
        need(canonical_hla(hla)==allele and pep in expected and pep not in values,
             "Unexpected HLA, peptide, or duplicate prediction")
        try:
            value,p=Decimal(hours),Decimal(pred)
        except InvalidOperation as ex:
            raise ValueError("Malformed stability value") from ex
        need(value.is_finite() and value>=0 and p.is_finite() and 0<=p<=1,"Invalid stability value")
        values[pep]=value,p
    need(header and set(values)==expected,"Missing stability-only header or peptide scores")
    ordered=sorted(values.values())
    highest=Decimal("-1")
    for _,group in itertools.groupby(ordered,key=lambda x:x[0]):
        by_hours=[p for _,p in group]
        need(min(by_hours)>=highest,"Stability output orientation inconsistent across displayed Thalf bins")
        highest=max(by_hours)
    return values


def command(spec, input_file, allele, length):
    values={"input":str(input_file),"allele":allele.replace("*",""),"length":str(length)}
    args=[t.format_map(values) for t in spec["argv"]]
    need(str(input_file) in args,"Peptide input must be a separate command argument")
    return [spec["executable"], *args]


def score_batches(run,pairs,spec,software_root):
    exe=Path(spec["executable"]).resolve()
    need(exe.is_relative_to(software_root.resolve()) and exe.is_file() and os.access(exe,os.X_OK),"Expected local official executable")
    need(spec["version"] in {"1.0","1.0cstatic","1.0b","1.0a"} and spec["site_license_confirmed"] is True,
         "Official version and site license must be confirmed")
    need(spec["fixtures_verified"] is True and spec["stability_only"] is True
         and spec["peptide_mode"] is True and spec["unfiltered"] is True and spec["exact_allele_mapping"] is True,
         "Help, exact HLA mapping, and real fixture certification are required")
    need(sha(exe)==spec["executable_sha256"],"Executable hash mismatch")
    need(spec.get("models") and all((software_root/p).resolve().is_relative_to(software_root.resolve())
         and sha(software_root/p)==h for p,h in spec["models"].items()),"Private model/data hash mismatch")
    by_allele=defaultdict(set)
    for allele,pep in pairs:
        by_allele[allele,len(pep)].add(pep)
    cache=run/"private"/"predictor_batches"
    tmp=run/"private"/"predictor_tmp"
    tmp.mkdir(parents=True,exist_ok=True)
    env={**os.environ,"TMPDIR":str(tmp),"NMHOME":str(exe.parents[2]),
         "NETMHCstabpan":str(exe.parents[1])}
    all_values={}
    for (allele,length),unique in sorted(by_allele.items()):
        peptides=sorted(unique)
        for start in range(0,len(peptides),2000):
            chunk=peptides[start:start+2000]
            key=digest({"contract":digest(spec),"allele":allele,"peptides":chunk})
            out=cache/key
            out.mkdir(parents=True,exist_ok=True)
            receipt=out/"receipt.json"
            infile=out/"input.pep"
            stdout=out/"output.txt"
            input_bytes="\n".join(chunk)+"\n"
            if receipt.is_file():
                r=read(receipt)
                need(r["key"]==key and sha(infile)==r["input"] and sha(stdout)==r["stdout"]
                     and infile.read_text()==input_bytes,"Invalid cached prediction batch")
            else:
                text(infile,input_bytes)
                p=subprocess.run(command(spec,infile,allele,length),cwd=exe.parent,env=env,text=True,
                                 capture_output=True,check=True,timeout=1800)
                text(out/"stderr.txt",p.stderr)
                text(stdout,p.stdout)
                parse_stability(p.stdout,allele,chunk)
                put(receipt,{"key":key,"input":sha(infile),"stdout":sha(stdout),"n":len(chunk)})
            values=parse_stability(stdout.read_text(),allele,chunk)
            all_values.update({(allele,p):v[0] for p,v in values.items()})
    need(set(all_values)==set(pairs),"Incomplete predictor identity coverage")
    return all_values
