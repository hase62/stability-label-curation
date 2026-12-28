"""Z790 private staging, measured diagnostics, engineering checks and handoff."""
from __future__ import annotations

import csv
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import gzip
import json
import shutil
import tempfile

from bridge import verify_a
from gate import PANEL, SOURCE_URL, dtu_corpus, gate_report, groups, load_panel, potential, primary, spearman
from handoff import MASK_NAME, MASK_MEMBERS, check_transfer, inspect_zip, save_verified
from hla_audit import IPD_SHA, verify_hlas
from inputs import SHARED, authenticate_prior, derive_masks, fixed_budget, install_shared, old_lock, positive_rows
from predictor import parse_stability, score_batches
from protocol import EXPERIMENT, GATE_PASS, HERE, JST, PLAN, checkpoint_storage, digest, execution_gate, git, need, put, read, roots, sha, stamp, table, text, vendor

DTU_LICENSE="https://services.healthtech.dtu.dk/cgi-bin/sw_request?packageversion=1.0cstatic&platform=Linux&software=netMHCstabpan&version=1.0"
DTU_DATA="https://services.healthtech.dtu.dk/services/NetMHCstabpan-1.0//data.tar.gz"


def cohort_identities(path):
    # Only decode the identities array in the verified legacy pretty-printed bundle.
    content=path.read_text()
    key='\n  "rows": '
    need(content.count(key)==1,"Could not isolate frozen cohort identity array")
    rows,_=json.JSONDecoder().raw_decode(content,content.index(key)+len(key))
    need(isinstance(rows,list),"Invalid frozen cohort identities")
    return rows


def stage(run,prior):
    frozen=authenticate_prior(prior)
    install_shared(run,prior,frozen)
    verify_a(run)
    rows=positive_rows(run/"prepared",frozen["sources"]["bigmhc_v4"])
    quotas=fixed_budget(rows)
    root=roots().project_data_dir
    dtu=root/"netmhcstabpan_2016/Stability.txt"
    if not dtu.is_file():
        dtu=root/"teacher-v0-recovered/provenance/source/Stability.txt"
    index,training_pairs,known,dtu_stats=dtu_corpus(dtu)
    v=root/EXPERIMENT/"validation"
    panel,qc=load_panel(v,index)
    exposures=[]
    for name in ("IMPROVE","Neo"):
        counts=Counter({k:0 for k in ("observation_count","exact_pair","exact_peptide","single_edit","hamming_le2")})
        for row in cohort_identities(run/f"prepared/{name}.json"):
            p=row["peptide"]
            near=index.edit(p)
            counts["observation_count"]+=1
            counts["exact_pair"]+=(row["hla"],p) in training_pairs
            counts["exact_peptide"]+=near=="exact"
            counts["single_edit"]+=near in ("single_indel","single_substitution")
            counts["hamming_le2"]+=near in ("exact","single_substitution") or index.hamming2(p)
        exposures.append({"cohort":name,**counts})
    put(run/"private/panel.json",panel)
    audit={"DTU":dtu_stats,"cohort_exposure":exposures,"panel_qc":qc,"panel_feasibility":potential(panel),
           "eligible_positives":len(rows),"strata":len(quotas),"quota":sum(quotas.values()),
           "verified_A":sorted(PLAN["legacy_a"]),
           "study_source_coverage":{"primary_missing_pmid":sum(primary(r) and Decimal(r["measured_hours"])>0
                                                               and not r["pmids"] for r in panel)},
           "training_augmentation_identities":"Not authenticated from public Stability.txt"}
    put(run/"preflight/capacity_and_input_audit.json",audit)
    return frozen,rows,panel,known,audit


def read_scores(path):
    values=read(path)
    answer={(r["hla"],r["peptide"]):Decimal(r["hours"]) for r in values}
    need(len(answer)==len(values),"Duplicate identity in score inventory")
    return answer


def verified_rank_reference(run, rows, ids, scores):
    data=roots().project_data_dir
    previous=data/"full-el-im-20261220-v1/legacy/inputs/training_only_weights.csv.gz"
    if not previous.is_file():
        return {"status":"Historical rank ledger unavailable"}
    import hashlib
    from fractions import Fraction
    from protocol import EXPECTED
    with gzip.open(previous,"rb") as s:
        need(hashlib.file_digest(s,"sha256").hexdigest()==read(EXPECTED)["decoded_training_sha256"]["training_only_weights"],
             "Old ridge ranking ledger is not the authenticated ledger")
    lookup={r["source_row_id"]:r for r in rows}
    data_by=defaultdict(list)
    old_ids=set()
    with gzip.open(previous,"rt",newline="") as f:
        for r in csv.DictReader(f):
            old=r["source_row_id"]
            old_ids.add(old)
            current=lookup[old]
            need(current["hla"]==r["hla"] and current["peptide"]==r["peptide"],"Old training row binding differs")
            data_by[r["hla"]].append((Fraction(r["rank_exact"]),scores[r["hla"],r["peptide"]]))
    result=[{"hla":h,"n":len(v),"rho":spearman([a for a,b in v],[b for a,b in v])} for h,v in sorted(data_by.items())]
    table(run/"private/STABILITY_VALIDATION_RIDGE_COMPARISON.csv",result)
    hids=set(ids["H"])
    return {"n":sum(len(v) for v in data_by.values()),"hla":len(data_by),
            "new_mask_in_old_eligible_pool":len(hids & old_ids)}


def validated_stability(run, prior, frozen, rows, panel, known, audit):
    from predictor import score_batches
    root=roots().project_data_dir/EXPERIMENT/"software"
    private=run/"private"
    spec=read(private/"PREDICTOR_CONTRACT.json")
    required=((private/"panel_scores.json",panel),(private/"full_positive_scores.json",rows))
    scores=[]
    for path,records in required:
        requested={(r["hla"],r["peptide"]) for r in records}
        actual=score_batches(run,requested,spec,root)
        if path.is_file():
            need(actual==read_scores(path),"Saved scores differ from hash-validated original batches")
        else:
            put(path,[{"hla":a,"peptide":p,"hours":str(v)} for (a,p),v in sorted(actual.items())])
        scores.append(actual)
    panel_scores,all_scores=scores
    dturoot=Path(spec["executable"]).parents[2]
    data=roots().project_data_dir
    fasta=data/"modern_models_task2_39/ipd_imgt_3.64.0/hla_prot.fasta"
    bindings=verify_hlas({r["hla"] for r in rows+panel},vendor(data)["reference"],dturoot,fasta)
    table(private/"HLA_MAPPING_AUDIT.csv",bindings)
    ids=None
    engineering_reason=None
    try:
        ids,_=derive_masks(run,rows,all_scores,prior)
    except ValueError as exc:
        engineering_reason=str(exc)
    review=private/"SOURCE_REVIEW.json"
    independence=False
    if review.is_file():
        checked=read(review)
        independence=(checked.get("panel_sha256")==sha(private/"panel.json")
                      and checked.get("dtu_sha256")==PLAN["dtu_sha256"]
                      and checked.get("study_independence_certified") is True
                      and bool(checked.get("independence_evidence"))
                      and checked.get("wild_type_quantitative_hours_certified") is True)
    res,strata=gate_report(panel,panel_scores,independence,known,ids is not None)
    table(private/"STABILITY_VALIDATION_STRATA.csv",strata)
    table(private/"STABILITY_VALIDATION_ZERO_SENSITIVITY.csv",groups(panel,panel_scores,known,include_zero=True))
    res.update({"engineering_pass":ids is not None,"scored_panel_pairs":len(panel_scores),"scored_full_EL_pairs":len(all_scores),
                "dtupublic_audit":audit,"engineering_detail":engineering_reason,
                "independence_evidence_sha256":sha(review) if review.is_file() else None,
                "ridge":verified_rank_reference(run,rows,ids,all_scores) if ids else None})
    put(private/"GATE_REPORT.json",res)
    return res,ids


def source_manifest(run):
    return {"DTU_license":DTU_LICENSE,"DTU_official_model_data":DTU_DATA,
            "DTU_public_stability_sha256":PLAN["dtu_sha256"],"IPD_IMGT_HLA_SHA256":IPD_SHA,
            "IEDB_original":"https://www.iedb.org/","IEDB_measurement_mirror":{
                name:{"url":SOURCE_URL+name,"rows":n,"sha256":h} for name,(n,h) in PANEL.items()},
            "DTU_product_publication":"Restricted benchmark results. No publication approval on record unless explicitly verified.",
            "local_predictor_contract_sha256":sha(run/"private/PREDICTOR_CONTRACT.json"),
            "version":read(run/"private/PREDICTOR_CONTRACT.json")["version"],
            "executable_sha256":read(run/"private/PREDICTOR_CONTRACT.json")["executable_sha256"],
            "official_model_archive_sha256":sha(roots().project_data_dir/EXPERIMENT/"software/NetMHCstabpan_1.0_model_data.tar.gz")}


def validation_zip(run,downloads,res):
    private=run/"private"
    folder=run/"validation_delivery"
    folder.mkdir(exist_ok=True)
    parts=[p for p in private.glob("STABILITY_VALIDATION_*.csv")]
    parts+=[p for p in (private/"HLA_MAPPING_AUDIT.csv",private/"MASK_COVERAGE_BY_STRATUM.csv",
                      private/"GATE_REPORT.json") if p.is_file()]
    parts.append(run/"preflight/A_REUSE_MANIFEST.json")
    for src in parts:
        shutil.copyfile(src,folder/src.name)
    put(folder/"SOURCE_AND_LICENSE_MANIFEST.json",source_manifest(run))
    text(folder/"REPORT_JA.md", "# NetMHCstabpan 1.0 私的検証\n\n"
         + f"ゲートは {res['status']}。\n\n"
         + "\n".join(f"- {reason}" for reason in res["reasons"])
         + "\n\n直接検証の数値は著者用。公表範囲はDTUライセンスと書面許諾に従う。\n")
    stamp_name=datetime.now(JST).strftime("%Y%m%d%H%M")
    zipfile=downloads/f"PanStab_FullEL_Validation.{stamp_name}.zip"
    receipt=save_verified(folder,zipfile,[f for f in folder.iterdir() if f.name!="SHA256SUMS.txt"])
    put(run/"validation_zip.json",{**receipt,"gate_report_sha256":sha(private/"GATE_REPORT.json")})
    return receipt


def release_exploratory(run, downloads, prior):
    """Authenticate and transfer frozen artifacts without re-running the predictor or selection."""
    frozen = authenticate_prior(prior)
    measured = run/"private/GATE_REPORT.json"
    metadata = read(run/"validation_zip.json")
    report_zip = downloads/metadata["filename"]
    need(sha(report_zip)==metadata["sha256"]==metadata["windows_sha256"],
         "Previous measured validation ZIP differs")
    with tempfile.TemporaryDirectory(prefix="verify-measured-",dir=run) as tmp:
        evidence = Path(tmp)
        inspect_zip(report_zip,evidence)
        need(sha(measured)==metadata["gate_report_sha256"]==sha(evidence/measured.name),
             "Preregistered measured record differs")
    report = read(measured)
    reasons = {"AB_9: insufficient positive SPA 37 °C coverage",
               "Training-source independence could not be established"}
    need(report["status"]=="FAIL" and set(report["reasons"])==reasons
         and report["engineering_pass"] is True
         and report["scored_full_EL_pairs"]==PLAN["population"]["positive"],
         "Exploratory release is limited to the reviewed validation and engineering evidence")
    for row in report["dtupublic_audit"]["cohort_exposure"]:
        need(not any(row[x] for x in ("exact_pair","exact_peptide","single_edit")),
             "Public training-source overlap requires review")
    status = {"status":"EXPLORATORY_RELEASE", "scope":EXPERIMENT, "measured_gate":"FAIL",
              "engineering_pass":True, "reasons":report["reasons"],
              "measured_gate_sha256":sha(measured), "validation_zip_sha256":sha(report_zip),
              "amendment_sha256":sha(HERE/"EXPLORATORY_RELEASE.md"),
              "checkpoint_storage":checkpoint_storage(), "authorized_at_jst":stamp()}
    candidate = read(run/"preflight/CANDIDATE_LOCK_NO_LAUNCH.json")
    need(candidate["engineering_pass"] is True and candidate["A_bridge_verified"] is True,
         "Previous candidate was not fully verified")
    reverse = PLAN["gate"]["reverse_support"]
    for record in (*report["primary_groups"].values(),*report["secondary_groups"].values()):
        if (record["n"]>=PLAN["gate"]["min_unique_per_group"] and
                record["strata"]>=PLAN["gate"]["min_strata_per_group"]):
            need(record["macro_rho"]>reverse,"Eligible validation shows reverse direction")
    put(run/"preflight/EXPLORATORY_RELEASE_REVIEW.json",{
        "measured_record":metadata,"authorization":status,
        "primary_groups":report["primary_groups"],"secondary_groups":report["secondary_groups"],
        "stratified_private_source_sha256":sha(run/"private/STABILITY_VALIDATION_STRATA.csv"),
        "cohort_exposure":report["dtupublic_audit"]["cohort_exposure"],
        "training_augmentation_identities":report["dtupublic_audit"]["training_augmentation_identities"],
        "study_source_coverage":report["dtupublic_audit"]["study_source_coverage"]})
    ids_path = run/"private/mask_source_ids.json"
    return release_masks(run,downloads,frozen,status,read(ids_path),candidate=candidate["evidence"])


def release_masks(run,downloads,frozen,res,ids,*,candidate=None):
    if ids is None:
        raise ValueError("No fixed mask available for release")
    exploratory = res["status"]=="EXPLORATORY_RELEASE"
    need(exploratory == (candidate is not None),"Frozen candidate required for exploration")
    if exploratory:
        execution_gate(res)
    else:
        need(res["status"] in GATE_PASS,"No passing measured gate; training and handoff are blocked")
    need(not git("status","--porcelain","--untracked-files=no"),"Stage only from clean implementation")
    head=git("rev-parse","HEAD")
    need(git("merge-base","--is-ancestor",head,"origin/main")=="" ,"Implementation does not belong to published main")
    out=run/"mask_delivery"
    out.mkdir(exist_ok=True)
    prepared={n:sha(f) for n in (*SHARED,"masks.json","mask_id_hashes.json","sampler.json","population_flow.json")
              for f in [run/"prepared"/n]}
    lock={**frozen,"legacy_lock_sha256":PLAN["old_lock_sha256"],"prepared":prepared,
          "mask_ids":{a:digest(keys) for a,keys in ids.items()}}
    if exploratory:
        need(all(lock[k]==v for k,v in candidate.items()),"Frozen candidate differs from verified inputs")
    put(out/"inputs.lock.json",lock)
    for n in ("masks.json","mask_id_hashes.json","sampler.json","population_flow.json"):
        shutil.copyfile(run/"prepared"/n,out/n)
    put(out/"mask_source_ids.json",ids)
    put(out/"old_input_sha256.json",frozen["prepared"])
    put(out/"mask_quota.json",{"n":PLAN["population"]["removed"],"strata":PLAN["population"]["strata"],
          "active_strata":PLAN["population"]["active_strata"],"per_length":PLAN["population"]["length_quota"],
          "mask_ids":lock["mask_ids"],"created_at_jst":stamp()})
    shutil.copyfile(HERE/"plan.json",out/"plan.json")
    status = res if exploratory else {"status":res["status"],
        "scope":"Positive independent SPA at 37 °C plus engineering coverage and documented extrapolation",
        "extrapolation":res["extrapolation"]}
    put(out/"GATE_STATUS.json",{**status,"implementation_commit":head})
    files={str(p.relative_to(HERE)):sha(p) for p in HERE.rglob("*") if p.is_file()
           and (p.suffix in {".json",".py",".md"}) and "results" not in p.relative_to(HERE).parts}
    put(out/"IMPLEMENTATION.json",{"experiment":EXPERIMENT,"status":"FROZEN",
        "implementation_commit":head,"plan_sha256":sha(out/"plan.json"),"gate_sha256":sha(out/"GATE_STATUS.json"),
        "inputs_lock_sha256":sha(out/"inputs.lock.json"),"files":files})
    text(out/"README_TRANSFER.md","Private author handoff. Use import-masks and the pinned implementation. "
         "The author supplies authenticated legacy inputs locally. Training is allowed only after receipt verification.\n\n"
         "Use the legacy prepared path and the roles in plan.json. The fixed code documents the execution authorization, "
         "rolling retention, and commands. The measured FAIL is preserved under an exploratory release.\n")
    verify_a(run,lock)
    need({p.name for p in out.iterdir() if p.name!="SHA256SUMS.txt"}==MASK_MEMBERS,"Mask bundle allowlist mismatch")
    receipt=save_verified(out,downloads/MASK_NAME,[out/k for k in MASK_MEMBERS],
                          check=lambda p:check_transfer(p,run/"prepared",frozen))
    put(run/"mask_zip.json",receipt)
    return receipt
