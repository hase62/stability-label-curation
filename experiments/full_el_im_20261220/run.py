#!/usr/bin/env python3
"""Frozen Full EL benchmark supervisor. All mutable artifacts are outside Git."""
from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import traceback

from protocol import EXPERIMENT, HERE, JST, KEYS, PLAN, ROLES, assigned, downloads, exclusive, launch, need, put, read
from protocol import roots, sha, stamp, text, validate_plan

SCRIPT = Path(__file__).resolve()
PAUSE = 90
COMMANDS = ("prepare","verify","start","resume","status","collect","finalize","lane","fit","infer","postprocess","smoke")
TO_RETRY = ("Resource temporarily unavailable","temporarily unavailable","Input/output error","Connection timed out")


def worker_env():
    return {**os.environ,"PYTHONDONTWRITEBYTECODE":"1","PYTHONUNBUFFERED":"1","CUBLAS_WORKSPACE_CONFIG":":4096:8",
            **{k:"1" for k in ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS",
                               "BLIS_NUM_THREADS","VECLIB_MAXIMUM_THREADS","NUMEXPR_NUM_THREADS")}}


def verify(args):
    from training import scientific_lock
    lock = scientific_lock(args.run)
    need(lock==read(HERE/"inputs.lock.json"),"Host inputs, runtime or starting model state differ")
    for rel,h in lock["prepared"].items():
        need(sha(args.run/"prepared"/rel)==h,f"Prepared file differs: {rel}")
    from inputs import raw_inputs
    for key,path in raw_inputs(roots().project_data_dir).items():
        need(sha(path)==lock["sources"][key],f"Raw input changed: {key}")
    from report import gpu_info
    gpus = gpu_info()
    need(len(gpus)==len(PLAN["roles"][args.role]) and len({g[1] for g in gpus})==len(gpus) and
         all("RTX 4090" in g[2] for g in gpus),"Wrong physical GPU inventory")
    available = shutil.disk_usage(args.run).free
    need(available >= 48*2**30,"Available disk is below preflight reserve")
    put(args.run/"preflight/host.json",{"status":"PASS","role":args.role,"at":stamp(),"gpu":gpus,
        "available_bytes":available,"python":sys.executable,"source":str(SCRIPT),
        "driver":subprocess.check_output(["nvidia-smi","--query-gpu=driver_version","--format=csv,noheader"],
                                         text=True,timeout=20).strip().splitlines()})
    print(f"Host preflight PASS: {args.role}; {len(gpus)} GPU(s); {available/2**30:.1f} GiB free",flush=True)


def child_command(args,action,extra=()):
    return [sys.executable,str(SCRIPT),action,"--role",args.role,"--run",str(args.run),
            "--downloads",str(args.downloads),"--plot-python",args.plot_python,*map(str,extra)]


def start(args):
    from report import live
    need(args.downloads.is_dir(),"Windows Known Downloads is unavailable")
    host = read(args.run/"preflight/host.json")
    need(host["status"]=="PASS" and host["role"]==args.role and host["source"]==str(SCRIPT),
         "Run verify from this exact checkout before start")
    need((args.run/"preflight/smoke.json").is_file(),
         "Run the authentic pinned GPU smoke test on this host before start")
    for phase,extra in [("postprocess",()), *(("lane",("--gpu",i)) for i in range(len(PLAN["roles"][args.role])))]:
        name = f"lane-{extra[1]}" if extra else phase
        record = args.run/"supervisors"/f"{name}.json"
        if record.is_file():
            prior = read(record)
            if live(prior["pid"],prior["process_start"]):
                print(f"{name} already running with PID {prior['pid']}",flush=True)
                continue
        log_path = args.run/"logs"/f"{name}.log"
        log_path.parent.mkdir(exist_ok=True,parents=True)
        with log_path.open("ab") as stdout:
            proc = subprocess.Popen(child_command(args,phase,extra),stdin=subprocess.DEVNULL,
                                    stdout=stdout,stderr=subprocess.STDOUT,start_new_session=True,env=worker_env())
            print(f"{name} launched PID {proc.pid} log={log_path}",flush=True)


def proc_start(pid):
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")",1)[1].split()[19]


def lane(args):
    from report import gpu_info
    gpu = str(args.gpu)
    selected = next(g for g in gpu_info() if g[0]==gpu)
    uuid = selected[1]
    recorded = read(args.run/"preflight/host.json")["gpu"]
    need(any(g[0]==gpu and g[1]==uuid for g in recorded),"GPU assignment changed")
    record = args.run/"supervisors"/f"lane-{gpu}.json"
    base = {"pid":os.getpid(),"process_start":proc_start(os.getpid()),"gpu":gpu,"uuid":uuid,"started":stamp()}
    with exclusive(args.run/"locks"/f"gpu-{uuid}.lock"):
        put(record,base)
        for key in PLAN["roles"][args.role][args.gpu]:
            if (args.run/"workers"/key/"predictions_complete.json").is_file():
                continue
            status = args.run/"workers"/key
            status.mkdir(exist_ok=True,parents=True)
            error = status/"failed.json"
            if error.is_file() and not read(error).get("retry_on_restart"):
                continue
            with exclusive(args.run/"locks"/f"{EXPERIMENT}-{key}.lock"):
                for phase,done in (("fit","fit_complete.json"),("infer","predictions_complete.json")):
                    if (status/done).is_file():
                        continue
                    for attempt in range(2):
                        if phase=="fit":
                            free=shutil.disk_usage(args.run).free
                            need(free>=24*2**30,"Global free-space reserve reached; stop this lane at checkpoint boundary")
                        logfile=status/f"{phase}.{datetime.now(JST).strftime('%Y%m%d%H%M%S%f')}.log"
                        env={**worker_env(),"CUDA_VISIBLE_DEVICES":gpu}
                        with logfile.open("xb") as log:
                            process=subprocess.Popen(child_command(args,phase,("--key",key,"--gpu",gpu)),
                                                     stdout=log,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,env=env)
                            put(record,{**base,"key":key,"phase":phase,"child_pid":process.pid,
                                        "child_start":proc_start(process.pid),"log":str(logfile)})
                            exitcode=process.wait()
                        if not exitcode and (status/done).is_file():
                            break
                        from report import tail
                        transient = any(phrase in tail(logfile) for phrase in TO_RETRY)
                        separate = status/f"failure.{logfile.stem}.json"
                        reason={"key":key,"phase":phase,"at":stamp(),"status":"FAILED","exit":exitcode,
                                "log":str(logfile),"transient":transient,"retry_on_restart":transient}
                        put(separate,reason)
                        if transient and attempt==0:
                            time.sleep(PAUSE)
                            continue
                        put(error,reason)
                        break
                    if not (status/done).is_file():
                        break
        put(record,{**base,"queue_finished":stamp()})


def machine_handoff(args,summary,marker):
    from results import zip_report
    status = args.run/"machine_zip.json"
    if status.is_file():
        return
    folder = args.run/"handoff"/ROLES[args.role]
    folder.mkdir(parents=True,exist_ok=True)
    payload = [p for p in (args.run/"packets"/ROLES[args.role]).rglob("*") if p.is_file()]
    for p in payload:
        dest=folder/p.relative_to(args.run/"packets"/ROLES[args.role])
        dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(p,dest)
    for source in (HERE/"plan.json",HERE/"inputs.lock.json",args.run/"launch.json",
                   args.run/"prepared/population_flow.json",args.run/"prepared/population_by_stratum.csv"):
        shutil.copyfile(source,folder/source.name)
    put(folder/"PUBLICATION_STATUS.json",summary)
    failures=[]
    for key in assigned(args.role):
        for p in sorted((args.run/"workers"/key).glob("failure.*.json")):
            r=read(p)
            failures.append({k:v for k,v in r.items() if k!="log"})
    put(folder/"RECOVERY_RECORDS.json",failures)
    text(folder/"REPORT_JA.md",f"# {args.role} 集計\n\n固定版 `{marker['implementation_commit']}`。\n"
         f"担当 {len(assigned(args.role))}系列、評価済み {4*len(assigned(args.role))}組を収録。\n"
         "付属の台帳に提出状態と過去の中断を記録しています。\n")
    target = args.downloads/f"FullEL_{args.role}.{datetime.now(JST).strftime('%Y%m%d%H%M')}.zip"
    receipt=zip_report(folder,target,[p for p in folder.rglob("*") if p.is_file() and p.name!="SHA256SUMS.txt"])
    put(status,{**receipt,"path":str(target)})


def cycle(args, integrate=True):
    from results import (RESULT_PATH, collect_tree, evaluate, integrated, publish, published_tree,
                         validate_packet, zip_report)
    from report import historical, manuscript
    marker=launch(args.run)
    lock=read(HERE/"inputs.lock.json")
    role=args.role
    slug=ROLES[role]
    local=args.run/"packets"/slug
    ready,errors=[],{}
    for key in assigned(role):
        if not (args.run/"workers"/key/"predictions_complete.json").is_file():
            continue
        try:
            if not (local/key/"receipt.json").is_file():
                evaluate(args.run,key,role,marker,lock)
            validate_packet(local/key,role,key,marker,lock)
            ready.append(key)
            status=args.run/"packet_status"/f"{key}.json"
            if not status.is_file():
                put(status,{"state":"local","at":stamp()})
        except (ValueError,OSError,KeyError) as exc:
            errors[key]=str(exc)
    net_error=None
    if ready:
        directory=RESULT_PATH/slug
        records={directory/k/f:local/k/f for k in ready for f in ("metrics.csv","draw_metrics.csv.gz","receipt.json")}
        m=local/"manifest.json"
        put(m,{"experiment":EXPERIMENT,"role":role,"implementation":marker["implementation_commit"],
               "keys":{k:sha(local/k/"receipt.json") for k in ready}})
        records[directory/m.name]=m
        try:
            commit=publish(args.run,slug,records)
            for key in ready:
                put(args.run/"packet_status"/f"{key}.json",{"state":"remote","at":stamp(),"main_commit":commit})
        except (OSError,ValueError,subprocess.SubprocessError) as exc:
            net_error=f"GitHub publication: {type(exc).__name__}"
    if set(ready)==set(assigned(role)):
        machine_handoff(args,{"packets":ready,"pending_network":net_error},marker)
    try:
        _, remote_sha, tree=published_tree(args.run)
        packets,bad=collect_tree(tree,marker,lock)
        receipt={"verified":sorted(packets),"missing":sorted(KEYS-set(packets)),
                 "rejected":bad,"local_evaluation_issues":errors,"main":remote_sha,"at":stamp(),"error":net_error}
        put(args.run/"collection.json",receipt)
        if not integrate or role!="Z790" or set(packets)!=KEYS or bad:
            return
        if (args.run/"integrated_zip.json").is_file():
            return
        folder=integrated(args.run,packets,bad,remote_sha)
        historical(folder)
        manuscript(folder,lock,marker)
        subprocess.run([args.plot_python,str(HERE/"report.py"),str(folder)],check=True,env={
            **worker_env(),"MPLCONFIGDIR":str(args.run/"private/matplotlib")})
        shutil.copyfile(HERE/"plan.json",folder/"plan.json")
        shutil.copyfile(args.run/"launch.json",folder/"launch.json")
        text(folder/"REPRODUCTION.md","See the Full EL experiment README and pinned launch manifest. "
             "Public result packets contain aggregate metrics and aligned bootstrap draws. "
             "Reconstruct row-level inputs locally according to the source licenses.\n")
        publication_names = ("ABSOLUTE_METRICS.csv","PAIRED_BY_SEED.csv","PAIRED_BOOTSTRAP.csv",
            "FIGURE_ABSOLUTE_AP_SOURCE.csv","FIGURE_PAIRED_AP_SOURCE.csv","VERIFIED_REMOTE_INPUTS.json",
            "population_flow.json","population_by_stratum.csv","sampler.json","HISTORICAL_DESCRIPTIVE_COMPARISON.csv",
            "HISTORICAL_NOTE.md","REPRODUCTION.md")
        f = {RESULT_PATH/"integrated"/name:folder/name for name in publication_names if (folder/name).is_file()}
        try:
            remote=publish(args.run,"integrated",f)
        except (ValueError,OSError,subprocess.SubprocessError) as exc:
            remote=None
            net_error=f"GitHub integrated publication: {type(exc).__name__}"
        put(folder/"INTEGRATED_PUBLICATION.json",{"commit":remote,"at":stamp(),"error":net_error if remote is None else None})
        target=args.downloads/f"FullEL_Integrated.{datetime.now(JST).strftime('%Y%m%d%H%M')}.zip"
        pack=zip_report(folder,target,[p for p in folder.iterdir() if p.is_file() and p.name!="SHA256SUMS.txt"])
        put(args.run/"integrated_zip.json",{**pack,"path":str(target),"published":remote})
        if remote is None:
            put(args.run/"integrated_publication_pending.json",{"files":list(publication_names)})
    except (OSError,ValueError,KeyError,subprocess.SubprocessError) as exc:
        put(args.run/"collection_error.json",{"error":str(exc),"type":type(exc).__name__,"at":stamp()})
        print(stamp(),"COLLECT_ERROR",repr(exc),flush=True)


def postprocess(args, repeat):
    from report import progress
    sys.stdout.reconfigure(line_buffering=True)
    with exclusive(args.run/"locks"/"collection.lock"):
        if repeat:
            put(args.run/"supervisors/postprocess.json",{"pid":os.getpid(),"process_start":proc_start(os.getpid()),"at":stamp()})
        while True:
            try:
                progress(args.run,args.role,args.downloads)
                cycle(args)
                pending=args.run/"integrated_publication_pending.json"
                if pending.exists() and not (args.run/"integrated_publication_confirmed.json").exists():
                    from results import publish, RESULT_PATH
                    folder=args.run/"integrated"
                    commit=publish(args.run,"integrated",{RESULT_PATH/"integrated"/n:folder/n
                         for n in read(pending)["files"] if (folder/n).is_file()})
                    put(args.run/"integrated_publication_confirmed.json",{"commit":commit,"at":stamp()})
                progress(args.run,args.role,args.downloads)
            except Exception:
                print(stamp(),traceback.format_exc(),flush=True)
                if not repeat:
                    raise
            if not repeat:
                return
            time.sleep(PAUSE)


def main():
    validate_plan()
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=COMMANDS)
    parser.add_argument("--role",choices=ROLES,required=True)
    parser.add_argument("--run",type=Path,default=roots().project_runs_dir/EXPERIMENT)
    parser.add_argument("--downloads")
    parser.add_argument("--teacher-python",default=sys.executable)
    parser.add_argument("--plot-python",default=sys.executable)
    parser.add_argument("--gpu",type=int)
    parser.add_argument("--key",choices=sorted(KEYS))
    args=parser.parse_args()
    args.run=args.run.resolve()
    need(args.run.is_relative_to(roots().project_runs_dir),"Keep this experiment under project RUNS")
    args.downloads=downloads(args.downloads)
    if args.command=="prepare":
        from inputs import prepare
        with exclusive(args.run/"locks"/"prepare.lock"):
            if (args.run/"preflight/prepared.json").is_file():
                print("Prepared input receipt exists. Use verify.",flush=True)
            else:
                prepare(args.run,args.teacher_python)
        return
    launch(args.run)
    if args.command=="verify":
        verify(args)
    elif args.command=="smoke":
        from training import smoke
        smoke(args.run)
    elif args.command in {"start","resume"}:
        with exclusive(args.run/"locks"/"start.lock"):
            start(args)
    elif args.command=="status":
        from report import progress
        print(progress(args.run,args.role,args.downloads))
    elif args.command in {"collect","finalize","postprocess"}:
        postprocess(args, args.command=="postprocess")
    elif args.command=="lane":
        need(args.gpu in range(len(PLAN["roles"][args.role])),"Unknown lane")
        lane(args)
    elif args.command in {"fit","infer"}:
        need(args.gpu in range(len(PLAN["roles"][args.role])) and
             args.key in PLAN["roles"][args.role][args.gpu],"Key outside assigned lane")
        from training import fit, infer
        (fit if args.command=="fit" else infer)(args.run,args.key,str(args.gpu))


if __name__=="__main__":
    main()
