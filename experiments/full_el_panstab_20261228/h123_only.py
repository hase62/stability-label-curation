"""Stage and launch the author-authorized local H/123 fit on Z790."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys

from handoff import MASK_MEMBERS, MASK_NAME, check_transfer, inspect_zip, save_verified
from inputs import old_lock
from protocol import (EXPERIMENT, H123_GATE, H123_SCOPE, HERE, REPO, downloads, exclusive, execution_gate,
                      git, launch, need, put, read, roots, sha, stamp, text)
from report import gpu_info, live
from run import proc_start, worker_env


KEY = "H_123"
HELD_SHA_SOURCE = "4475e6b580b053bb01dc0ac3f8a62ab49d9c3130"


def check_host():
    name = subprocess.check_output(["powershell.exe","-NoProfile","-NonInteractive","-Command",
                                    "[Environment]::MachineName"],text=True,timeout=20).strip()
    gpus = gpu_info()
    need(name.casefold()=="z790" and len(gpus)==1 and "RTX 4090" in gpus[0][2],
         "This release requires the designated Z790 and its single RTX 4090")
    return gpus[0]


def stage(parent, attempt, download_dir):
    held = read(parent/"preflight/EXPLORATORY_RELEASE_HOLD.json")
    old = download_dir/(Path(MASK_NAME).stem+".HOLD.zip")
    need(sha(old)==held["hold_archive_sha256"]==read(parent/"mask_zip.json")["sha256"],
         "Held mask ZIP differs from the original verified archive")
    need(held["checkpoint_count"]==0 and not list((parent/"checkpoints"/KEY).glob("*.pt")),
         "The old attempt has a checkpoint that needs separate review")
    need(not git("status","--porcelain","--untracked-files=no"), "Use the clean pinned local checkout")
    head = git("rev-parse","HEAD")
    # Reuse the native GPU smoke evidence only when the training and native code are byte-identical.
    scientific = [str((HERE/f).relative_to(REPO)) for f in ("training.py","retention.py","plan.json")]
    changes = git("diff","--name-only",HELD_SHA_SOURCE,head,"--","src",*scientific)
    need(not changes,"Training source or fixed plan has changed since the GPU smoke test")
    archive = download_dir/MASK_NAME
    need(not archive.exists(),"The formal ZIP already exists")
    attempt.mkdir(mode=0o700)
    (attempt/"prepared").symlink_to(parent/"prepared",target_is_directory=True)
    stage_dir = attempt/"mask_delivery"
    inspect_zip(old,stage_dir,MASK_MEMBERS)
    prior = read(stage_dir/"GATE_STATUS.json")
    frozen = old_lock()
    need(prior["implementation_commit"]==HELD_SHA_SOURCE
         and prior["measured_gate_sha256"]==sha(parent/"private/GATE_REPORT.json")
         and prior["validation_zip_sha256"]==sha(download_dir/read(parent/"validation_zip.json")["filename"])
         and prior["measured_gate"]==read(parent/"private/GATE_REPORT.json")["status"]=="FAIL",
         "Measured validation evidence is inconsistent")
    release = {**prior,"status":H123_GATE,"implementation_commit":head,"execution_scope":H123_SCOPE,
               "authorized_at_jst":stamp(),"preserved_hold_sha256":sha(parent/"preflight/EXPLORATORY_RELEASE_HOLD.json"),
               "local_amendment_sha256":sha(HERE/"Z790_H123_ONLY.md")}
    execution_gate(release)
    put(stage_dir/"GATE_STATUS.json",release)
    files = {p:sha(HERE/p) for p in git("ls-files","--",".",cwd=HERE).splitlines()
             if Path(p).suffix in {".json",".py",".md"} and "results" not in Path(p).parts}
    put(stage_dir/"IMPLEMENTATION.json",{
        **read(stage_dir/"IMPLEMENTATION.json"),"implementation_commit":head,
        "gate_sha256":sha(stage_dir/"GATE_STATUS.json"),"files":files})
    text(stage_dir/"README_TRANSFER.md",(HERE/"Z790_H123_ONLY.md").read_text()
         +f"\nLocal operational commit `{head}`. Fixed scientific source `{HELD_SHA_SOURCE}`.\n")
    for src,dest in (("IMPLEMENTATION.json","launch.json"),("GATE_STATUS.json","GATE_STATUS.json"),
                     ("inputs.lock.json","inputs.lock.json")):
        put(attempt/dest,read(stage_dir/src))
        # The launch manifest binds the archived files byte-for-byte.
        need(sha(attempt/dest)==sha(stage_dir/src),"Installed release metadata differs")
    lock = read(attempt/"inputs.lock.json")
    put(attempt/"preflight/prepared.json",{k:v for k,v in lock.items() if k not in {"environment","initial_state"}})
    launch(attempt)
    receipt = save_verified(stage_dir,archive,[stage_dir/n for n in MASK_MEMBERS],
                            check=lambda p:check_transfer(p,attempt/"prepared",frozen))
    put(attempt/"mask_zip.json",receipt)
    print(receipt,flush=True)


def verify_attempt(parent, attempt, gpu):
    marker = launch(attempt)
    status = read(attempt/"GATE_STATUS.json")
    need(status["status"]==H123_GATE and status["execution_scope"]==H123_SCOPE
         and status["measured_gate_sha256"]==sha(parent/"private/GATE_REPORT.json")
         and status["preserved_hold_sha256"]==sha(parent/"preflight/EXPLORATORY_RELEASE_HOLD.json"),
         "Missing H/123-only release")
    need(sha(downloads()/MASK_NAME)==read(attempt/"mask_zip.json")["sha256"],"Formal Downloads ZIP differs")
    smoke = read(parent/"preflight/smoke-0.json")
    need(smoke["uuid"]==gpu[1] and smoke["strict_reload"]
         and smoke["rolling_resume_and_endpoint_inference"] and smoke["masked_loader_real_rows"],
         "Existing native GPU smoke evidence is incompatible")
    from training import scientific_lock
    need(scientific_lock(attempt)==read(attempt/"inputs.lock.json"),"Starting state or runtime differs")
    return marker


def start(parent, attempt, gpu):
    from datetime import datetime
    from protocol import JST
    with exclusive(attempt/"locks/start.lock"):
        verify_attempt(parent, attempt, gpu)
        status = attempt/"supervisor.json"
        if status.is_file():
            last = read(status)
            need(not live(last["pid"],last["process_start"]),"H/123 already running")
        need(not (attempt/"workers"/KEY/"fit_complete.json").exists(),"H/123 already completed")
        logs = attempt/"logs"
        logs.mkdir(exist_ok=True)
        path = logs/f"fit.{datetime.now(JST).strftime('%Y%m%d%H%M%S%f')}.log"
        with path.open("xb") as log:
            job = subprocess.Popen([sys.executable,str(Path(__file__).resolve()),"worker"],stdout=log,
                                   stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,start_new_session=True,
                                   env={**worker_env(),"CUDA_VISIBLE_DEVICES":gpu[1]})
        state = {"pid":job.pid,"process_start":proc_start(job.pid),"log":str(path),"key":KEY,
                 "gpu":gpu[1],"at":stamp(),"run":str(attempt)}
        put(status,state)
        print(state,flush=True)


def worker(parent, attempt, gpu):
    from training import fit
    visibility = worker_env().get("CUDA_VISIBLE_DEVICES")
    need(visibility==gpu[1],"Select the certified GPU UUID")
    with exclusive(roots().project_runs_dir/".gpu-fencing"/f"{gpu[1]}.lock"), \
         exclusive(parent/"locks"/f"{EXPERIMENT}-{KEY}.lock"):
        active = subprocess.check_output(["nvidia-smi","--query-compute-apps=pid,gpu_uuid",
                                          "--format=csv,noheader"],text=True,timeout=20)
        need(gpu[1] not in active,"The assigned GPU already has a compute process")
        verify_attempt(parent, attempt, gpu)
        print(stamp(),"H123_ONLY_FIT_START",flush=True)
        try:
            fit(attempt,KEY,gpu[0])
        except Exception as error:
            put(attempt/"worker_failure.json",{"key":KEY,"at":stamp(),"error":str(error)})
            raise
        put(attempt/"worker_complete.json",{"key":KEY,"at":stamp()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("stage","start","worker"))
    choice = parser.parse_args().action
    parent = roots().project_runs_dir/EXPERIMENT
    attempt = parent/"h123_only"
    gpu = check_host()
    if choice=="stage":
        with exclusive(parent/"locks/h123_only_stage.lock"):
            stage(parent,attempt,downloads())
    elif choice=="start":
        start(parent,attempt,gpu)
    else:
        worker(parent,attempt,gpu)


if __name__=="__main__":
    main()
