"""Verify old baseline packets as old packets; no fabricated receipts or refits."""
from __future__ import annotations

import ast
from io import BytesIO
from pathlib import Path
import subprocess
import zipfile

from inputs import OLD, SHARED, old_lock
from protocol import HERE, PLAN, REPO, ROLES, git, need, put, read, sha
from results import validate_packet

OLD_MEAN_AP = {
    ("IMPROVE","EL20"):0.04037261087132697, ("IMPROVE","IM30"):0.03686333640237724,
    ("Neo","EL20"):0.20223396798713253, ("Neo","IM30"):0.26000527822159664,
}
PACKET_FILES=("metrics.csv","draw_metrics.csv.gz","receipt.json")
EPOCH_FIT_EXCEPTION='need(arm != "A", "A is a read-only historical baseline")'
GPU_EXCEPTION='need(os.environ.get("CUDA_VISIBLE_DEVICES","").startswith("GPU-"), "Isolate the physical GPU UUID")'


def git_bytes(commit, path):
    return subprocess.check_output(["git","-C",str(REPO),"show",f"{commit}:{path}"])


def tree_functions(blob):
    return {p.name:p for p in ast.parse(blob).body if isinstance(p,ast.FunctionDef)}


def science_compatibility():
    checked={}
    for file in ("training.py","results.py"):
        ref=tree_functions(git_bytes(PLAN["old_implementation"],OLD.relative_to(REPO)/file))
        local=tree_functions((HERE/file).read_bytes())
        if file=="training.py":
            names=("environment","config","reset","model_hash","initializations","dataset_type","encode_native",
              "arrays","make_frame","optimizer_for","rng_state","restore_rng","open_state",
              "strict_state","restore_epoch","checkpoint","boundary_for","resume_point","el_validate","fit","infer")
            fit=local["fit"]
            before={ast.dump(ast.parse(EPOCH_FIT_EXCEPTION).body[0]),ast.dump(ast.parse(GPU_EXCEPTION).body[0])}
            need(sum(ast.dump(n) in before for n in fit.body)==2,"Unexpected fit guard change")
            for i,node in enumerate(fit.body):
                if ast.dump(node)==ast.dump(ast.parse(GPU_EXCEPTION).body[0]):
                    fit.body[i]=ast.parse("native.cuda_visibility()").body[0]
            fit.body=[n for n in fit.body if ast.dump(n)!=ast.dump(ast.parse(EPOCH_FIT_EXCEPTION).body[0])]
            retire_call=ast.dump(ast.parse('retire(run,path,record[stage],PLAN["epochs"])').body[0])
            matches=[(node,i) for node in ast.walk(fit) if isinstance(node,ast.For)
                     for i,stmt in enumerate(node.body) if ast.dump(stmt)==retire_call]
            need(len(matches)==1,"Checkpoint retention hook differs")
            node,i=matches[0]
            need(ast.dump(node.body[i-1]) == ast.dump(ast.parse(
                'record[stage] = save_state(path,model,optimizer,ds,key,stage,epoch,boundary,audit,"cuda")').body[0]),
                "Retention must follow completed checkpoint save")
            del node.body[i]
        else:
            names=("kernel","ppv","contrast","verify_matching")
        for name in names:
            need(ast.dump(ref[name])==ast.dump(local[name]),f"Frozen scientific operation changed: {file}:{name}")
        checked[file]=list(names)
    reference_plan=read(OLD/"plan.json")
    for key in ("optimizer","batch_size","EL_negfrac","epochs","seeds","bootstrap_seed","draws"):
        need(PLAN[key]==reference_plan[key],f"Fixed training or draw plan changed: {key}")
    for rel,h in read(OLD/"launch.json")["files"].items():
        need(sha(OLD/rel)==h,f"Historical implementation file differs {rel}")
    return checked


def verify_a(run, new_lock=None):
    git("cat-file","-e",PLAN["old_release"]+"^{commit}")
    science=science_compatibility()
    old=old_lock()
    cache=run/"private"/"baseline_packets"
    cache.mkdir(parents=True,exist_ok=True)
    records={}
    packets={}
    for key,slug in PLAN["legacy_a"].items():
        role=next(r for r,s in ROLES.items() if s==slug)
        relative=OLD.relative_to(REPO)/"results"/slug/key
        path=cache/key
        path.mkdir(exist_ok=True)
        hashes={}
        for name in PACKET_FILES:
            original=git_bytes(PLAN["old_release"],relative/name)
            f=path/name
            if not f.exists():
                with f.open("xb") as out:
                    out.write(original)
            need(f.read_bytes()==original,f"Previous A packet differs from pinned public bytes: {key}/{name}")
            hashes[name]=sha(f)
        packets[key]=validate_packet(path,role,key,None,None,historical=True)
        records[key]={"old_role":role,"original_path":str(relative),"sha256":hashes}
    for tag,expected in OLD_MEAN_AP.items():
        got=sum(p[0][tag]["AP"] for p in packets.values())/3
        need(abs(got-expected)<1e-15,f"Legacy A mean differs for {tag}")
    if new_lock is not None:
        need(old["mask_ids"]["A"]==new_lock["mask_ids"]["A"],"Historical A has different mask")
        for key in ("sources","cohorts","environment","initial_state"):
            need(old[key]==new_lock[key],f"Historical A bridge differs: {key}")
        for file in SHARED:
            need(old["prepared"][file]==new_lock["prepared"][file],f"Legacy A training/evaluation changed: {file}")
    manifest={"publication_commit":PLAN["old_release"],"implementation_commit":PLAN["old_implementation"],
              "old_lock_sha256":PLAN["old_lock_sha256"],"old_packets":records,"verified_science":science,
              "baseline_mask":"empty", "new_lock_bridge":new_lock is not None}
    put(run/"preflight/A_REUSE_MANIFEST.json",manifest)
    return packets
