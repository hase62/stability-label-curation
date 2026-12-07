"""CPU-only check of actual per-key loaders with the frozen bytes."""
import argparse
from collections import Counter
import importlib
from pathlib import Path
import shutil
import subprocess
import sys

from capture_runtime import read_json, sha
from host_supervisor import load_bundle, validate_key
from worker_key import stage


def one(path, arm, seed):
    sys.path.insert(0,str(path/"scripts"))
    import common as c
    from interventions import adapter_for
    from stability_label_curation import measured_tm_direct_transfer as tm
    import torch
    torch.set_num_threads(1)
    assert not torch.cuda.is_available()
    c.validate_seal()
    cfg=c.context()["native_training_config"]
    assert cfg["batch_size"]==16 and cfg["learning_rate"]==5e-5
    enc=c.reuse.encodings_for(torch,c.resolved()["reference"])
    el,val,im=(c.rows(k) for k in ("EL_train","EL_validation","IM_train"))
    assert (len(el),len(val),len(im))==(1308196,145371,3428)
    assert sum(int(r["original_label"]) for r in el)==63053
    assert sum(int(r["original_label"]) for r in im)==955
    before=len(el)
    stage_probes=[("ELVAL",val),("IMFIT",im)]
    if arm in c.FILTERED:
        rejected=set(c.read(path/"private"/f"{arm}_excluded_ids.json"))
        matched=[r for r in el if r["source_row_id"] in rejected]
        assert len(matched)==len(rejected)==6279 and all(r["original_label"]=="1" for r in matched)
        el=[r for r in el if r["source_row_id"] not in rejected]
        assert len(el)==1301917 and sum(int(r["original_label"]) for r in el)==56774
    elif arm in c.UP_ARMS+c.AUX_ARMS:
        values=adapter_for(arm,seed)
        bound=values.weights if arm in c.UP_ARMS else values.values
        assert len(bound)==63053 and set(bound)=={r["source_row_id"] for r in el if r["original_label"]=="1"}
    if arm not in c.TM_ARMS:
        stage_probes.append(("ELFIT",el))
    need_el=arm not in c.FILTERED+c.TM_ARMS
    for stage_label,n in ([("EL",20)] if need_el else [])+[("IM",30)]:
        for epoch in range(1,n+1):
            rec=c.read(path/"parent/receipts/epochs"/f"A_{seed}_{stage_label}_{epoch:02}.json")
            assert all(rec[k] for k in ("RNG_before","RNG_after","sampled_batch_sha256","optimizer_defaults"))
    with c.runner.pinned_modules(c.resolved()) as (Model,Dataset):
        for label,rows in stage_probes:
            batch=c.reuse.native_dataset(Dataset,enc,rows[:16])
            batch.makebats(16,shuffle=False,negfrac=None)
            small=batch[0]
            assert small.mhc.numel() and small.pep.numel()
        if arm in c.TM_ARMS:
            gate=c.read(path/"preflight/TM_FINAL_GATE.json")
            assert gate["status"]=="PASS" and all(sha(Path(p))==h for p,h in gate["hashes"].items())
            tm_seed={42:123,123:456,456:789}[seed]
            pool=c.records(path/"tm/inputs/training.jsonl")
            assert Counter(r["kind"] for r in pool)=={"measured":710,"decoy":11360}
            targets=c.read(path/"tm/inputs"/f"targets_{tm_seed}.json")[arm]
            orders=c.read(path/"tm/inputs"/f"orders_{tm_seed}.json")
            assert len(targets)==12070 and len(orders)==20 and all(len(o)==12070 for o in orders)
            p=c.read(path/"parent/receipts"/f"A_{seed}_EL_20_checkpoint.json")
            original=Path(p["checkpoint"])
            assert c.runner.checkpoint_identity(original,p["keys"])==p["files"]
            net=c.runner.load_checkpoint(torch,Model,original,p["keys"],device="cpu")
            assert c.runner.state_hashes(net)==p["state"]
            small=tm.encode_inputs(torch,Dataset,enc,pool[:16],16)
            assert small["pep"].shape[0]==small["mhc"].shape[0]==16
        for cohort,count in (("IMPROVE",7788),("Neo",267)):
            ids=c.records(path/"cohorts"/f"{cohort}_identities.jsonl")
            assert len(ids)==count
            evaldata=c.scoring.native_dataset(Dataset,torch,enc,ids)
            evaldata.makebats(16,shuffle=False,negfrac=None)
            assert evaldata[0].mhc.numel()
    print(f"ACTUAL_LOADER_PASS {arm} {seed} EL_before={before}, EL_after={len(el)}",flush=True)


def all_keys(base,repo,out):
    config,rows=load_bundle(base)
    out.mkdir(exist_ok=False,parents=True)
    m=read_json(base/"evaluation/manifest.json")
    for n,h in m["artifacts"].items():
        assert sha(base/"evaluation"/n)==h
    for row in rows:
        proof,manifest,group=validate_key(base,config,row)
        name=f"{row['arm']}_{row['seed']}"
        attempt=out/name
        stage(base/"training_preview",attempt,repo,proof,manifest,group)
        p=attempt/"cohorts";p.mkdir()
        for n in ("IMPROVE","Neo"):
            shutil.copyfile(base/"evaluation"/f"{n}_identities.jsonl",p/f"{n}_identities.jsonl")
        subprocess.run([sys.executable,"-B",__file__,"one",str(attempt),row["arm"],row["seed"]],check=True)

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    sub=parser.add_subparsers(dest="mode",required=True)
    a=sub.add_parser("all")
    for n in ("base","repo","out"): a.add_argument(n,type=Path)
    b=sub.add_parser("one")
    b.add_argument("path",type=Path);b.add_argument("arm");b.add_argument("seed",type=int)
    args=parser.parse_args()
    if args.mode=="one": one(args.path,args.arm,args.seed)
    else: all_keys(args.base,args.repo,args.out)
