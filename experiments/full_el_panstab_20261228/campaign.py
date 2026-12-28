"""Release and bridge the author-authorized continuation without replacing the active fit."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import time

from protocol import (EXPERIMENT, HERE, PLAN, REPO, assigned, checkpoint_storage, downloads, exclusive,
                      git, launch, need, put, read, roots, sha, stamp, text)

H123 = "H_123"
H123_IMPLEMENTATION = "ff8e4b37721693780577cd72aee001a1be3201b3"
SCIENCE = "4475e6b580b053bb01dc0ac3f8a62ab49d9c3130"
RECEIVER = "Z690-1"
NAME = "PanStab_FullEL_Masks_Z690-1_H.202612282246.zip"


def original_run():
    return roots().project_runs_dir/EXPERIMENT


def machine():
    return subprocess.check_output(["powershell.exe","-NoProfile","-NonInteractive","-Command",
                                    "[Environment]::MachineName"],text=True,timeout=20).strip()


def verified_h123(run, *, check_files=False):
    old = original_run()/"h123_only"
    old_marker = read(old/"launch.json")
    new = read(run/"launch.json")
    need(old_marker["implementation_commit"]==new["fit_implementations"][H123]==H123_IMPLEMENTATION
         and sha(old/"inputs.lock.json")==new["inputs_lock_sha256"]
         and old_marker["plan_sha256"]==new["plan_sha256"]
         and old_marker["gate_sha256"]==sha(old/"GATE_STATUS.json"), "H/123 frozen lineage differs")
    if check_files:
        source = original_run()/"operations"/HERE.relative_to(REPO)
        need(git("rev-parse","HEAD",cwd=source)==H123_IMPLEMENTATION,"H/123 source checkout changed")
        need(all(sha(source/name)==h for name,h in old_marker["files"].items()),"H/123 frozen source differs")
    return old


def launch_old_action(run, action, gpu=None):
    old = verified_h123(run,check_files=True)
    source = original_run()/"operations"/HERE.relative_to(REPO)
    if action=="start":
        return subprocess.check_call([sys.executable,str(source/"h123_only.py"),"start"])
    need(action=="infer","Unsupported inherited action")
    # A separate process imports the original frozen checkout and strictly reloads its endpoints.
    code = ("import sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); "
            "from training import infer; infer(Path(sys.argv[2]),'H_123',sys.argv[3])")
    return subprocess.call([sys.executable,"-c",code,str(source),str(old),str(gpu)])


def await_h123(run, lane_record, base):
    from report import live
    old = verified_h123(run)
    while True:
        previous = read(old/"supervisor.json")
        if live(previous["pid"],previous["process_start"]):
            put(lane_record,{**base,"key":H123,"phase":"fit","child_pid":previous["pid"],
                             "child_start":previous["process_start"],"log":previous["log"]})
            time.sleep(15)
            continue
        if (old/"workers"/H123/"fit_complete.json").is_file():
            return
        if (old/"worker_failure.json").is_file():
            raise ValueError("H/123 failed; see its original failure receipt before resuming")
        receipts = list((old/"checkpoints"/H123).glob("*.json"))
        need(receipts,"The interrupted H/123 has no authenticated point to resume")
        latest = max(receipts,key=lambda p:(p.name.startswith("IM"),int(p.stem.split("_")[1])))
        need(latest.with_suffix(".pt").is_file() and sha(latest.with_suffix(".pt"))==read(latest)["file_sha256"],
             "The most recent H/123 checkpoint is unusable")
        launch_old_action(run,"start")
        time.sleep(5)


def link_inherited_fit(run):
    old = verified_h123(run,check_files=True)
    paths = {"workers","checkpoints","predictions_private"}
    for name in paths:
        existing = old/name/H123
        view = run/name/H123
        view.parent.mkdir(parents=True,exist_ok=True)
        if not view.is_symlink():
            view.symlink_to(existing,target_is_directory=True)
        need(view.resolve()==existing.resolve(),"Unexpected H/123 runtime location")


def cpu_loader(run, masks):
    import numpy as np
    import torch
    from training import arrays, encode_native, encoding, make_frame, native, vendor
    torch.set_num_threads(1)
    files = vendor(roots().project_data_dir)
    alleles = read(run/"prepared/alleles.json")
    peptides = arrays(run,"peptides")
    el = arrays(run,"EL_train")
    lengths = np.char.str_len(peptides)[el["pep"]]
    enc = encoding.encodings_for(torch,files["reference"])
    coded = {i:enc[a] for i,a in enumerate(alleles)}
    length_rows = {length:np.flatnonzero(lengths==length) for length in range(8,15)}
    with native.pinned_modules(files) as (_, Dataset):
        for arm, removed in masks.items():
            keep = np.ones(len(el),dtype=bool)
            keep[removed] = False
            chosen = []
            for indices in length_rows.values():
                usable = indices[keep[indices]]
                labels = el["y"][usable]
                chosen.extend((usable[np.flatnonzero(labels==1)[0]],usable[np.flatnonzero(labels==0)[0]]))
            frame = make_frame(el[chosen],peptides)
            dataset = encode_native(Dataset,frame,coded,peptides,audited=True)
            dataset.makebats(16,shuffle=False,negfrac=None)
            need(len(dataset.df)==14 and all(dataset[i].source_batch_sha256 for i in range(len(dataset))),
                 "Masked native EL dataset failed to load: "+arm)
        im = arrays(run,"IM_train")
        dataset = encode_native(Dataset,make_frame(im[:16],peptides),coded,peptides,audited=True)
        dataset.makebats(16,shuffle=False,negfrac=None)
        need(len(dataset.df)==16 and all(dataset[i].source_batch_sha256 for i in range(len(dataset))),
             "Shared native IM dataset failed to load")
    return {"status":"PASS","arms":sorted(masks),"lengths":list(length_rows),"EL_rows_per_arm":14,"IM_rows":16}


def release(run, download_dir, legacy):
    from handoff import MASK_MEMBERS, MASK_NAME, check_transfer, inspect_zip, install_transfer, save_verified
    from inputs import old_lock
    need(machine().casefold()=="z790","Only Z790 issues the author handoff")
    parent = original_run()
    local = parent/"h123_only"
    old_zip = download_dir/MASK_NAME
    need(sha(old_zip)==read(local/"mask_zip.json")["sha256"]
         == "e9a01ae9102fa397a67e6c543e2ffe210dddf977ec9c1e72b66bf98c29c5e895",
         "Previously issued Z790 ZIP differs")
    need(not git("status","--porcelain","--untracked-files=no"),"Use the frozen continuation checkout")
    head = git("rev-parse","HEAD")
    git("merge-base","--is-ancestor",head,"origin/main")
    scientific = [str((HERE/f).relative_to(REPO)) for f in ("training.py","retention.py","plan.json")]
    for previous in (SCIENCE,H123_IMPLEMENTATION):
        need(not git("diff","--name-only",previous,head,"--","src",*scientific),"Scientific training changed")
    out = run/"mask_delivery"
    inspect_zip(old_zip,out,MASK_MEMBERS)
    prior = read(out/"GATE_STATUS.json")
    validation = read(parent/"validation_zip.json")
    need(prior["implementation_commit"]==H123_IMPLEMENTATION
         and sha(parent/"private/GATE_REPORT.json")==prior["measured_gate_sha256"]==validation["gate_report_sha256"]
         and sha(download_dir/validation["filename"])==prior["validation_zip_sha256"]==validation["sha256"],
         "Original measured record changed")
    previous_receipt = read(out/"IMPLEMENTATION.json")
    status = {k:prior[k] for k in ("scope","measured_gate","engineering_pass","reasons","measured_gate_sha256",
                                   "validation_zip_sha256","amendment_sha256","preserved_hold_sha256")}
    put(out/"GATE_STATUS.json",{**status,"status":"EXPLORATORY_RELEASE","implementation_commit":head,
         "campaign_scope":"all_18","checkpoint_storage":checkpoint_storage(),"authorized_at_jst":stamp(),
         "continuation_sha256":sha(HERE/"FULL_RELEASE.md")})
    files = {p:sha(HERE/p) for p in git("ls-files","--",".",cwd=HERE).splitlines()
             if Path(p).suffix in {".json",".py",".md"} and "results" not in Path(p).parts}
    put(out/"IMPLEMENTATION.json",{**previous_receipt,"implementation_commit":head,
         "scientific_implementation":SCIENCE,"campaign_scope":"all_18","fit_implementations":{H123:H123_IMPLEMENTATION},
         "gate_sha256":sha(out/"GATE_STATUS.json"),"files":files})
    put(out/"Z690-1_ASSIGNMENT.json",{"host":RECEIVER,"keys":assigned(RECEIVER),
         "lanes":PLAN["roles"][RECEIVER],"authorization":"EXPLORATORY_RELEASE","fits":12})
    approval = read(parent/"private/PUBLICATION_APPROVAL.json")
    need(approval["scope"]=={"bigmhc_packets":True,"bigmhc_integrated":True,"licensed_software_or_models":False,
         "masks_or_individual_rows":False,"netmhcstabpan_benchmark":False},"Unexpected prior publication scope")
    put(out/"PUBLICATION_SCOPE.json",{**approval,"implementation_commit":head,
         "written_evidence_reference":"Author final authorization and prior scoped licence review; downstream BigMHC aggregates only."})
    text(out/"README_TRANSFER.md",f"""# Author-only Z690-1 execution ZIP

All twelve assigned fits are authorized, including the random masks. The measured FAIL,
the observed secondary-assay reversal and unresolved training independence remain part of
the exploratory study record. The fixed scientific commit is {SCIENCE}. Check out the
operational commit {head}. The already-running Z790 H/123 uses identical scientific
files from operational commit {H123_IMPLEMENTATION}.

Keep this ZIP in Windows Known Downloads with the original name. Use the earlier Full EL
prepared data (same hashes and location, or pass --legacy-prepared). From the checked-out
experiment, run:
1. python run.py import-masks --role Z690-1
2. python run.py verify --role Z690-1
3. For each assigned physical GPU, set CUDA_VISIBLE_DEVICES to its UUID and run
   python run.py smoke --role Z690-1 --gpu <physical-index>.
4. python run.py start --role Z690-1 --plot-python <pinned-plot-python>

The collector publishes authorized BigMHC summaries, plus the aggregate author ZIP.
Author-only masks and proprietary artifacts remain private.
""")
    frozen = old_lock()
    need(read(out/"inputs.lock.json")==read(local/"inputs.lock.json"),"Original inputs changed")
    if not (run/"prepared").exists():
        (run/"prepared").symlink_to(parent/"prepared",target_is_directory=True)
    proof = cpu_loader(run,read(out/"masks.json"))
    put(run/"preflight/receiver_cpu_loader.json",proof)
    members = {*MASK_MEMBERS,"Z690-1_ASSIGNMENT.json","PUBLICATION_SCOPE.json"}
    pack = save_verified(out,download_dir/NAME,[out/n for n in members],
                         check=lambda p: check_transfer(p,run/"prepared",frozen))
    put(run/"mask_zip.json",pack)
    install_transfer(run,download_dir/NAME,legacy,campaign=True)
    smoke = read(parent/"preflight/smoke-0.json")
    need(smoke["strict_reload"] and smoke["rolling_resume_and_endpoint_inference"],
         "Prior authentic GPU recovery test is missing")
    put(run/"preflight/smoke-0.json",smoke)
    put(run/"validation_zip.json",validation)
    link_inherited_fit(run)
    print(pack,flush=True)
