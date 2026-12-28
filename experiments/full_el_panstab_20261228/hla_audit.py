"""Cross-check explicit receptor pseudo-sequences without replacing any allele."""
from collections import defaultdict
import csv

from protocol import need, sha
from stability_label_curation.bigmhc_v4_audit import canonical_hla
from stability_label_curation.modern_model_preflight import fasta_records

IPD_SHA="95b0e8752fb8e7411e8db40c87cd2cc369c2aa9ccf054c6e5c52c5eeef311b1e"


def verify_hlas(alleles, reference, software, fasta):
    need(sha(fasta)==IPD_SHA,"Wrong IPD-IMGT/HLA source")
    wanted=set(alleles)
    pan={}
    for line in (software/"data/MHC_pseudo.dat").read_text().splitlines():
        items=line.split()
        if len(items)>=2 and canonical_hla(items[0]) in wanted:
            pan[canonical_hla(items[0])]=items[1]
    old={}
    with reference.open(encoding="utf-8-sig",newline="") as f:
        reader=csv.reader(f)
        header=[v.split("_",1) for v in next(reader)[1:]]
        for row in reader:
            hla=canonical_hla(row[0])
            if hla in wanted:
                old[hla]={int(pos):aa for (pos,aa),value in zip(header,row[1:],strict=True) if value=="1"}
    dt=tuple(map(int,(software/"data/all_varcontacts.nlist").read_text().split()))
    options=defaultdict(set)
    for accession,designation,protein in fasta_records(fasta):
        name=canonical_hla("HLA-"+":".join(designation.split(":")[:2]))
        if name in wanted and len(protein)>=350:
            options[name].add(protein)
    result=[]
    for hla in sorted(wanted):
        need(hla in pan and hla in old and len(pan[hla])==len(dt),f"No exact named receptor representation: {hla}")
        p=dict(zip(dt,pan[hla],strict=True))
        need(len(old[hla])==30,f"BigMHC aligned representation does not have 30 active positions: {hla}")
        dtu=sum(any(all(seq[off+i-1]==x for i,x in p.items()) for off in range(20,32))
                for seq in options[hla])
        result.append({"hla":hla,"official_named":True,"BigMHC_active_aligned_positions":len(old[hla]),
                       "DTU_mature_contact_positions":len(dt),"IPD_candidate_sequences":len(options[hla]),
                       "IPD_DTU_projection_matches":dtu,
                       "cross_encoding_comparison":"Exact allele identity; different coordinate systems"})
    return result
