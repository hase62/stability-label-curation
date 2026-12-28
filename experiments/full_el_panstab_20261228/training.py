"""Native FP32 BigMHC fit and independent checkpoint inference."""
from __future__ import annotations

import hashlib
from importlib.metadata import version
import os
from pathlib import Path
import random
import sys
import time

import numpy as np
import pandas as pd
import torch
from retention import retire, sync_folder
from protocol import COHORTS, PLAN, SEEDS, digest, launch, need, put, read, roots, sha, stamp, vendor
from stability_label_curation import bigmhc_baseline_runner as native
from stability_label_curation import bigmhc_fully_trained_auxiliary as encoding
from stability_label_curation import bigmhc_multiepoch as metrics
from stability_label_curation import el_stability_loss_adapter as binding


def environment():
    return {"python":sys.version.split()[0], "torch":version("torch"), "numpy":version("numpy"),
            "pandas":version("pandas"),"cuda":torch.version.cuda,"cudnn":torch.backends.cudnn.version()}


def config(seed, device):
    return dict(seed=seed,device=device,cpu_threads=1,batch_size=PLAN["batch_size"],
                learning_rate=PLAN["optimizer"]["lr"])


def reset(seed, device):
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if device=="cuda":
        torch.cuda.manual_seed_all(seed)


def model_hash(model):
    return digest(native.state_hashes(model))


def initializations():
    files = vendor(roots().project_data_dir)
    with native.pinned_modules(files) as (BigMHC, _):
        result = {}
        for seed in SEEDS:
            reset(seed,"cpu")
            result[str(seed)] = model_hash(BigMHC())
        return result


def scientific_lock(run):
    data = read(run/"preflight/prepared.json")
    return {**data, "environment":environment(), "initial_state":initializations()}


def validated(run):
    marker = launch(run)
    lock = read(run/"inputs.lock.json")
    need(read(run/"preflight/prepared.json")=={k:v for k,v in lock.items() if k not in {"initial_state","environment"}},
         "Prepared input receipt differs from release")
    need(environment()==lock["environment"], "Training package versions differ from release")
    return marker,lock


def dataset_type(Dataset):
    class AuditedDataset(Dataset):
        source_identity_audit = True
        def __getitem__(self, idx):
            batch = super().__getitem__(idx)
            group = self.bats.get_group(idx)["dfidx"].to_numpy()
            ids = self.df["_source"].to_numpy()[group].astype("<i4",copy=False)
            batch.source_batch_sha256 = hashlib.sha256(ids.tobytes()).hexdigest()
            return batch
    return AuditedDataset


def encode_native(native_cls, frame, enc, peptides, *, audited):
    cls = dataset_type(native_cls) if audited else native_cls
    one_hot = sys.modules["encseq"].dummy
    return cls(frame,mhcenc=enc,encpep=lambda pep:one_hot(peptides[pep].decode("ascii")))


def arrays(run, name):
    return np.load(run/"prepared"/f"{name}.npy",mmap_mode="r",allow_pickle=False)


def make_frame(array, peptides):
    codes = array["pep"]
    lengths = np.char.str_len(peptides)[codes]
    return pd.DataFrame({"mhc":array["hla"], "pep":codes, "tgt":array["y"].astype(np.int8),
                         "len":lengths.astype(np.int8), "_source":array["row"]})


def optimizer_for(model, stage):
    fixed = PLAN["optimizer"]
    parameters = [(n,p) for n,p in model.named_parameters() if stage=="EL" or n in native.TRANSFER]
    if stage=="IM":
        need(tuple(n for n,p in parameters)==native.TRANSFER, "Unexpected IM optimizer coverage")
    return torch.optim.AdamW([p for n,p in parameters], **{**fixed,"betas":tuple(fixed["betas"])})


def rng_state(device):
    name, bits, index, gaussian, value = np.random.get_state()
    return {"python":random.getstate(),"numpy":[name,bits.tolist(),index,gaussian,value],
            "torch":torch.get_rng_state(),"cuda":torch.cuda.get_rng_state_all() if device=="cuda" else []}


def restore_rng(state, device):
    random.setstate(state["python"])
    name,bits,index,gaussian,value = state["numpy"]
    np.random.set_state((name,np.array(bits,dtype=np.uint32),index,gaussian,value))
    torch.set_rng_state(state["torch"])
    if device=="cuda":
        torch.cuda.set_rng_state_all(state["cuda"])


def save_state(path, model, optimizer, dataset, key, stage, epoch, boundary, audit, device):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name+f".pending.{os.getpid()}")
    with temp.open("xb") as f:
        torch.save({"model":model.state_dict(),"optimizer":optimizer.state_dict(),
                    "sampler_order":torch.from_numpy(dataset.df["_source"].to_numpy().astype("<i4",copy=True)),
                    "rng":rng_state(device)},f)
        f.flush()
        os.fsync(f.fileno())
    checksum = sha(temp)
    temp.replace(path)
    need(sha(path)==checksum, "Checkpoint read-back SHA-256 differs")
    state = model_hash(model)
    receipt = {"file_sha256":checksum,"state_sha256":state,"boundary":boundary,
               "key":key,"stage":stage,"epoch":epoch,"audit":audit,"at":stamp()}
    put(path.with_suffix(".json"),receipt)
    sync_folder(path.parent)
    return receipt


def open_state(path, boundary, key, stage, epoch):
    receipt = read(path.with_suffix(".json"))
    need((receipt["key"],receipt["stage"],receipt["epoch"],receipt["boundary"])==(key,stage,epoch,boundary),
         "Checkpoint identity or frozen protocol differs")
    need(sha(path)==receipt["file_sha256"],"Checkpoint SHA-256 differs")
    return torch.load(path,weights_only=True,map_location="cpu"),receipt


def strict_state(model, state, receipt):
    model.load_state_dict(state["model"],strict=True)
    need(model_hash(model)==receipt["state_sha256"],"Strict checkpoint state does not match receipt")


def restore_epoch(model, optimizer, dataset, state, receipt, device):
    strict_state(model,state,receipt)
    optimizer.load_state_dict(state["optimizer"])
    orders = dataset.df["_source"].to_numpy()
    wanted = state["sampler_order"].numpy()
    index = pd.Index(orders)
    need(index.is_unique and len(wanted)==len(orders), "Sampler resume identity differs")
    take = index.get_indexer(wanted)
    need((take>=0).all() and len(np.unique(take))==len(orders),"Sampler resume membership differs")
    dataset.df = dataset.df.iloc[take].reset_index(drop=True)
    restore_rng(state["rng"],device)


def checkpoint(run, key, stage, epoch):
    return run/"checkpoints"/key/f"{stage}_{epoch:02d}.pt"


def boundary_for(run, key, lock, marker):
    arm,seed = key.split("_")
    return {"implementation":marker["implementation_commit"],"input_digest":digest(lock),
            "initial":lock["initial_state"][seed],"mask":lock["mask_ids"][arm],
            "plan":marker["plan_sha256"]}


def resume_point(run, key, stage, maxepoch):
    available = [i for i in range(1,maxepoch+1) if checkpoint(run,key,stage,i).with_suffix(".json").is_file()]
    need(available==list(range(1,len(available)+1)),"Checkpoint sequence has gaps")
    return len(available)


def el_validate(model, Dataset, enc, run, peptides, cfg):
    frame = make_frame(arrays(run,"EL_validation"),peptides)
    ds = encode_native(Dataset,frame,enc,peptides,audited=False)
    with metrics.preserve_rng(torch,np):
        ds.makebats(cfg["batch_size"],shuffle=False,negfrac=None)
        probs = np.empty(len(frame),dtype=np.float64)
        total = 0.0
        model.eval()
        with torch.inference_mode():
            for i in range(len(ds)):
                indices = ds.bats.get_group(i)["dfidx"].to_numpy()
                b = ds[i]
                score,_ = model(b.mhc.cuda().float(), b.pep.cuda().float())
                loss = torch.nn.functional.binary_cross_entropy_with_logits(score,b.tgt.cuda().float(),reduction="sum")
                probs[indices] = torch.sigmoid(score).cpu().numpy()
                total += float(loss)
        need(np.isfinite(probs).all(),"Nonfinite internal EL validation scores")
    return {**native.development_metrics(frame["tgt"].tolist(),probs.tolist()),"BCE":total/len(probs)}


def fit(run, key, gpu):
    marker,lock = validated(run)
    arm,seed_str = key.split("_")
    seed = int(seed_str)
    boundary = boundary_for(run,key,lock,marker)
    need(arm != "A", "A is a read-only historical baseline")
    cfg = config(seed,"cuda")
    need(os.environ.get("CUDA_VISIBLE_DEVICES","").startswith("GPU-"), "Isolate the physical GPU UUID")
    native.seed_runtime(torch,np,cfg)
    need(torch.cuda.device_count()==1,"Worker must see exactly one GPU")
    files = vendor(roots().project_data_dir)
    masks = read(run/"prepared/masks.json")
    facts = read(run/"prepared/sampler.json")
    peptides = arrays(run,"peptides")
    alleles = read(run/"prepared/alleles.json")
    encodings = encoding.encodings_for(torch,files["reference"])
    enc = {i:encodings[h] for i,h in enumerate(alleles)}
    started = run/"workers"/key/"started.json"
    put(started.with_name(f"started.{time.time_ns()}.json"),{"at":stamp(),"pid":os.getpid(),"process_start":Path("/proc/self/stat").read_text().split()[21],
                 "gpu":gpu,"boundary":boundary,"key":key})
    with native.pinned_modules(files) as (BigMHC, Dataset):
        record = {}
        for stage,maxepoch in PLAN["epochs"].items():
            reset(seed,"cuda")
            model = BigMHC().cuda()
            need(model_hash(model)==boundary["initial"],"Paired seed initialization differs")
            if stage=="IM":
                state, parent = open_state(checkpoint(run,key,"EL",PLAN["epochs"]["EL"]),boundary,key,"EL",PLAN["epochs"]["EL"])
                strict_state(model,state,parent)
                del state
                reset(seed,"cuda")
            start_hashes = native.state_hashes(model)
            current = resume_point(run,key,stage,maxepoch)
            if current==maxepoch:
                state,receipt = open_state(checkpoint(run,key,stage,maxepoch),boundary,key,stage,maxepoch)
                strict_state(model,state,receipt)
                del state,model
                record[stage] = receipt
                continue
            subset = arrays(run,f"{stage}_train")
            if stage=="EL":
                keep = np.ones(len(subset),dtype=bool)
                keep[masks[arm]] = False
                subset = subset[keep]
            frame = make_frame(subset,peptides)
            del subset
            immutable_n = len(frame)
            ds = encode_native(Dataset,frame,enc,peptides,audited=True)
            del frame
            optimizer = optimizer_for(model,stage)
            if current:
                saved,unit = open_state(checkpoint(run,key,stage,current),boundary,key,stage,current)
                restore_epoch(model,optimizer,ds,saved,unit,"cuda")
                del saved
            rules = facts[arm if stage=="EL" else "IM"]
            for epoch in range(current+1,maxepoch+1):
                t = time.monotonic()
                print(stamp(), "EPOCH_START",key,stage,epoch,flush=True)
                before = binding.rng_identity(torch,np)
                summary = native.train_epoch(torch,model,ds,cfg,stage=="IM","cuda",optimizer=optimizer)
                torch.cuda.synchronize()
                after = binding.rng_identity(torch,np)
                expected_batches = sum(x["batches"] for x in rules.values())
                need(summary["batches"]==expected_batches and immutable_n==sum(x["rows"] for x in rules.values()),
                     "Native sampler did not consume expected partition")
                if stage=="EL":
                    need(summary["sampled_class_exposures"]=={
                        str(y):sum(x[f"sampled_{name}"] for x in rules.values()) for y,name in ((0,"negative"),(1,"positive"))},
                        "EL sampled class counts differ")
                else:
                    need(summary["sampled_batch_instances"]==immutable_n
                         and summary["sampled_class_exposures"]["1"]==sum(x["positive"] for x in rules.values()),
                         "IM sampled membership differs")
                before_validation = time.monotonic()-t
                audit = {k:summary[k] for k in ("optimization_steps","batches","all_negative_batches_skipped",
                         "consumed_rows","sampled_batch_instances","sampled_class_exposures",
                         "row_weighted_BCE_loss","maximum_optimized_batch_rows","updated_parameters")}
                audit["sample_order"] = digest(summary["sampled_batch_sha256"])
                audit["skip_mask"] = digest(summary["optimizer_skip_mask"])
                audit["RNG_before"], audit["RNG_after"] = before,after
                del summary
                audit["stage_parent"] = record["EL"]["state_sha256"] if stage=="IM" else boundary["initial"]
                audit["changed_parameters"] = sorted(k for k,h in native.state_hashes(model).items() if h!=start_hashes[k])
                if stage=="IM":
                    need(set(audit["changed_parameters"])==set(native.TRANSFER), "IM changed an unfrozen tensor")
                audit["training_seconds"] = before_validation
                if stage=="EL":
                    audit["validation"] = el_validate(model,Dataset,enc,run,peptides,cfg)
                    need(after==binding.rng_identity(torch,np),"Validation altered training RNG")
                audit["elapsed_seconds"] = time.monotonic()-t
                path = checkpoint(run,key,stage,epoch)
                record[stage] = save_state(path,model,optimizer,ds,key,stage,epoch,boundary,audit,"cuda")
                retire(run,path,record[stage],PLAN["epochs"])
                print(stamp(),"EPOCH_COMPLETE",key,stage,epoch,audit["elapsed_seconds"],flush=True)
            del optimizer,ds,model
    put(run/"workers"/key/"fit_complete.json",{"key":key,"boundary":boundary,"stages":record,"at":stamp()})


def infer(run,key,gpu):
    import json
    marker,lock = validated(run)
    boundary = boundary_for(run,key,lock,marker)
    files = vendor(roots().project_data_dir)
    native.seed_runtime(torch,np,config(int(key.split("_")[1]),"cuda"))
    records = {}
    with native.pinned_modules(files) as (BigMHC,Dataset):
        enc = encoding.encodings_for(torch,files["reference"])
        for stage,epoch in PLAN["epochs"].items():
            model = BigMHC().cuda().eval()
            state,receipt = open_state(checkpoint(run,key,stage,epoch),boundary,key,stage,epoch)
            strict_state(model,state,receipt)
            del state
            for name in COHORTS:
                source = read(run/"prepared"/f"{name}.json")["rows"]
                scores = native.predict(torch,model,encoding.native_dataset(Dataset,enc,[
                    {"hla":r["hla"],"peptide":r["peptide"],"original_label":"0"} for r in source
                ]),16,"cuda")
                need(len(scores)==len(source),"Incomplete inference")
                from protocol import text
                path=run/"predictions_private"/key/f"{stage}{epoch}_{name}.jsonl"
                text(path,"".join(json.dumps({"source_id":r["source_id"],"positive_probability":s})+"\n"
                                  for r,s in zip(source,scores,strict=True)))
                records[f"{stage}{epoch}_{name}"]={"sha256":sha(path),"n":len(scores),
                    "ids":digest([r["source_id"] for r in source]),"checkpoint":receipt["state_sha256"]}
            need(model_hash(model)==receipt["state_sha256"],"Prediction altered weights")
            del model
    put(run/"workers"/key/"predictions_complete.json",{"key":key,"boundary":boundary,
          "vectors":records,"gpu":gpu,"at":stamp(),"strict_reload":True})


def smoke(run):
    """Real 8–14mer gradient, historical nine-mer equivalence and strict test reload."""
    device = "cuda"
    native.seed_runtime(torch,np,config(42,device))
    files = vendor(roots().project_data_dir)
    enc = encoding.encodings_for(torch,files["reference"])
    alleles = read(run/"prepared/alleles.json")
    peptides = arrays(run,"peptides")
    array = arrays(run,"EL_train")
    lens = np.char.str_len(peptides)[array["pep"]]
    sample = []
    for length in sorted(set(lens)):
        picks = np.flatnonzero(lens==length)
        positive = picks[array["y"][picks]==1]
        negative = picks[array["y"][picks]==0]
        need(len(positive)>0 and len(negative)>0,f"Length {length} lacks both classes")
        sample.extend([positive[0],negative[0]])
    with native.pinned_modules(files) as (BigMHC,Dataset):
        model = BigMHC().cuda()
        smoke_transfers(run,model,Dataset,enc,alleles,peptides,array,lens)
        frame = make_frame(array[sample],peptides)
        ds = encode_native(Dataset,frame,{i:enc[a] for i,a in enumerate(alleles)},peptides,audited=True)
        historical = encoding.native_dataset(Dataset,enc,[
            {"hla":alleles[r["hla"]],"peptide":peptides[r["pep"]].decode(),"original_label":str(r["y"])}
            for r in array[sample] if len(peptides[r["pep"]])==9])
        short_ds = encode_native(Dataset,frame[frame["len"]==9],
                                 {i:enc[a] for i,a in enumerate(alleles)},peptides,audited=True)
        need(native.predict(torch,model,historical,16,device)==native.predict(torch,model,short_ds,16,device),
             "Nine-mer native round trip differs")
        optimizer = optimizer_for(model,"EL")
        summary = native.train_epoch(torch,model,ds,config(42,device),False,device,optimizer=optimizer)
        path = run/"preflight/smoke/EL_01.pt"
        b = {"purpose":"nonproduction native 8-14mer gradient"}
        save_state(path,model,optimizer,ds,"smoke","EL",1,b,{},device)
        state,receipt = open_state(path,b,"smoke","EL",1)
        other = BigMHC().cuda()
        other_ds = encode_native(Dataset,frame,{i:enc[a] for i,a in enumerate(alleles)},peptides,audited=True)
        restore_epoch(other,optimizer_for(other,"EL"),other_ds,state,receipt,device)
        need((other_ds.df["_source"].to_numpy()==ds.df["_source"].to_numpy()).all(),"Sampler order changed on reload")
        need(summary["optimization_steps"]==len(set(lens)), "Missing actual length gradients")
        import subprocess
        child = subprocess.run([sys.executable, str(Path(__file__).resolve()), str(path)],
                               capture_output=True,text=True,check=True)
        need(child.stdout.strip()==receipt["state_sha256"],"Separate-process smoke checkpoint hash differs")
        smoke_retention(run,model,optimizer,ds,BigMHC,b,frame,Dataset,enc,alleles,peptides)
        put(run/"preflight/smoke.json",{"separate_process_strict_reload":True,"lengths":sorted(map(int,set(lens))),"cuda":True,
            "gradient_updates":summary["optimization_steps"],"nine_mer_native_scores_equal":True,
            "masked_loader_real_rows":True,"rolling_resume_and_endpoint_inference":True,
            "strict_reload":True,"optimizer_rng_and_sampler_restored":True})


def smoke_transfers(run, model, Dataset, enc, alleles, peptides, array, lens):
    masks = read(run/"prepared/masks.json")
    im = arrays(run,"IM_train")
    enc_by_index = {i:enc[a] for i,a in enumerate(alleles)}
    by_length = {length:np.flatnonzero(lens==length) for length in range(8,15)}
    for arm, positions in masks.items():
        keep = np.ones(len(array),dtype=bool)
        keep[positions] = False
        picks = []
        for indices in by_length.values():
            usable = indices[keep[indices]]
            labels = array["y"][usable]
            picks.extend((usable[np.flatnonzero(labels==1)[0]],usable[np.flatnonzero(labels==0)[0]]))
        frame = make_frame(array[picks],peptides)
        ds = encode_native(Dataset,frame,enc_by_index,peptides,audited=True)
        need(len(native.predict(torch,model,ds,16,"cuda"))==len(picks),
             f"Actual masked input loader failed for {arm}")
    ds = encode_native(Dataset,make_frame(im[:16],peptides),enc_by_index,peptides,audited=True)
    need(len(native.predict(torch,model,ds,16,"cuda"))==16,"Common IM input loader failed")


def smoke_retention(run, model, optimizer, ds, BigMHC, boundary, frame, Dataset, enc, alleles, peptides):
    import tempfile
    # Small synthetic epoch numbering applied to authentic GPU state and training rows.
    with tempfile.TemporaryDirectory(prefix="rolling-smoke-",dir=run/"preflight") as tmp:
        root = Path(tmp)
        epochs = {"EL":3,"IM":3}
        key = "smoke"
        for stage,last in epochs.items():
            if stage=="IM":
                optimizer = optimizer_for(model,"IM")
                native.train_epoch(torch,model,ds,config(42,"cuda"),True,"cuda",optimizer=optimizer)
            for epoch in range(1,last+1):
                path = checkpoint(root,key,stage,epoch)
                receipt = save_state(path,model,optimizer,ds,key,stage,epoch,boundary,{},"cuda")
                retire(root,path,receipt,epochs)
                if epoch==2:
                    state,saved = open_state(path,boundary,key,stage,epoch)
                    want_rng = binding.rng_identity(torch,np)
                    other = BigMHC().cuda()
                    other_ds = encode_native(Dataset,frame,{i:enc[a] for i,a in enumerate(alleles)},peptides,audited=True)
                    other_optimizer = optimizer_for(other,stage)
                    restore_epoch(other,other_optimizer,other_ds,state,saved,"cuda")
                    need(binding.rng_identity(torch,np)==want_rng,"Resume RNG differs")
                    need(np.array_equal(other_ds.df["_source"],ds.df["_source"]),"Resume order differs")
                    for parameter, saved_parameter in zip(optimizer.state.values(),other_optimizer.state.values(),strict=True):
                        need(parameter.keys()==saved_parameter.keys()
                             and all(torch.equal(parameter[k],saved_parameter[k]) for k in parameter),
                             "Resume optimizer tensors differ")
                    del state,other,other_ds,other_optimizer
        paths = root/"checkpoints"/key
        need({p.name for p in paths.glob("*.pt")}=={"EL_03.pt","IM_02.pt","IM_03.pt"}
             and len(list(paths.glob("*.json")))==6
             and len(list((root/"checkpoint_retention"/key).glob("*.json")))==3,
             "Rolling retention differs")
        for stage,last in epochs.items():
            state,receipt = open_state(checkpoint(root,key,stage,last),boundary,key,stage,last)
            other = BigMHC().cuda().eval()
            strict_state(other,state,receipt)
            need(len(native.predict(torch,other,ds,16,"cuda"))==len(frame),"Endpoint smoke inference failed")


if __name__ == "__main__":
    check = Path(sys.argv[1])
    with native.pinned_modules(vendor(roots().project_data_dir)) as (BigMHC,_):
        unsigned = read(check.with_suffix(".json"))
        state, receipt = open_state(check,unsigned["boundary"],"smoke","EL",1)
        model = BigMHC()
        strict_state(model,state,receipt)
        print(model_hash(model))
