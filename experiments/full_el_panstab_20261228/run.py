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
from campaign import H123, NAME as CAMPAIGN_ZIP

SCRIPT = Path(__file__).resolve()
PAUSE = 90
COMMANDS = ("release-campaign","audit","validate-stability","release-masks","release-exploratory","import-masks","verify","start","resume","status",
            "collect","finalize","lane","fit","infer","postprocess","smoke")
TO_RETRY = ("Resource temporarily unavailable","temporarily unavailable","Input/output error","Connection timed out")


def worker_env():
    return {**os.environ,"PYTHONDONTWRITEBYTECODE":"1","PYTHONUNBUFFERED":"1","CUBLAS_WORKSPACE_CONFIG":":4096:8",
            **{k:"1" for k in ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS",
                               "BLIS_NUM_THREADS","VECLIB_MAXIMUM_THREADS","NUMEXPR_NUM_THREADS")}}


def verify(args):
    from training import scientific_lock
    lock = scientific_lock(args.run)
    need(lock==read(args.run/"inputs.lock.json"),"Host inputs, runtime or starting model state differ")
    for rel,h in lock["prepared"].items():
        need(sha(args.run/"prepared"/rel)==h,f"Prepared file differs: {rel}")
    from inputs import raw_inputs
    for key,path in raw_inputs(roots().project_data_dir).items():
        need(sha(path)==lock["sources"][key],f"Raw input changed: {key}")
    from report import gpu_info
    gpus = gpu_info()
    actual=subprocess.check_output(["powershell.exe","-NoProfile","-NonInteractive","-Command",
                                     "[Environment]::MachineName"],text=True).strip()
    need(actual.casefold()==args.role.casefold(), "Physical Windows hostname and role differ")
    need(len(gpus)==len(PLAN["roles"][args.role]) and len({g[1] for g in gpus})==len(gpus) and
         all("RTX 4090" in g[2] for g in gpus),"Wrong physical GPU inventory")
    available = shutil.disk_usage(args.run).free
    one_previous=roots().project_runs_dir/"full-el-im-20261220-v1/checkpoints/R1_42"
    if one_previous.is_dir():
        estimated_per_fit=4*max((p.stat().st_size for p in one_previous.glob("*.pt")),default=2**30)
    else:
        estimated_per_fit=30*2**30
    fits_remaining=sum(not (args.run/"workers"/key/"fit_complete.json").is_file() for key in assigned(args.role))
    need(available >= estimated_per_fit*fits_remaining+24*2**30,
         "Available disk is below estimated checkpoint storage plus reserve")
    put(args.run/"preflight/host.json",{"status":"PASS","role":args.role,"at":stamp(),"gpu":gpus,
        "available_bytes":available,"windows_hostname":actual,"python":sys.executable,"source":str(SCRIPT),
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
    from report import gpu_info
    for gpu in gpu_info():
        path=args.run/"preflight"/f"smoke-{gpu[0]}.json"
        need(path.is_file() and read(path)["uuid"]==gpu[1] and read(path)["strict_reload"]
             and read(path).get("rolling_resume_and_endpoint_inference") is True
             and read(path).get("masked_loader_real_rows") is True,
             "Run the pinned GPU smoke test on each assigned physical GPU before start")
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
    if args.role=="Z790":
        from campaign import await_h123
        await_h123(args.run,record,base)
    lock_root=roots().project_runs_dir/".gpu-fencing"
    with exclusive(lock_root/f"{uuid}.lock"), exclusive(args.run/"locks"/f"gpu-{uuid}.lock"):
        cuda=subprocess.check_output(["nvidia-smi","--query-compute-apps=pid,gpu_uuid",
                                      "--format=csv,noheader"],text=True,timeout=20)
        need(not any(uuid in line for line in cuda.splitlines()),"Assigned GPU currently has another compute process")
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
                        env={**worker_env(),"CUDA_VISIBLE_DEVICES":uuid}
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


def machine_handoff(args,ready,marker):
    from handoff import PACKETS_NAME, save_verified
    from results import RESULT_PATH
    status = args.run/"machine_zip.json"
    if status.is_file():
        return
    folder=args.run/"handoff"/ROLES[args.role]
    slug=ROLES[args.role]
    target=folder/RESULT_PATH/slug
    target.mkdir(parents=True,exist_ok=True)
    payload=args.run/"packets"/slug
    for key in ready:
        (target/key).mkdir(exist_ok=True)
        for name in ("metrics.csv","draw_metrics.csv.gz","receipt.json"):
            shutil.copyfile(payload/key/name,target/key/name)
    shutil.copyfile(payload/"manifest.json",target/"manifest.json")
    supplements = payload/"historical_precision"
    if supplements.is_dir():
        shutil.copytree(supplements,target/"historical_precision",dirs_exist_ok=True)
    for src in (HERE/"plan.json",args.run/"launch.json",args.run/"inputs.lock.json",args.run/"GATE_STATUS.json"):
        shutil.copyfile(src,folder/src.name)
    text(folder/"REPORT_JA.md",f"# {args.role} 著者用成果\n\n担当{len(ready)}系列の評価を収録。\n"
         "NetMHCstabpanの実測判定はFAIL。探索的に許可されたBigMHCの評価です。\n"
         "行別予測、重み、マスクは含めていません。\n")
    paths=[f for f in folder.rglob("*") if f.is_file() and f.name!="SHA256SUMS.txt"]
    output=args.downloads/f"PanStab_FullEL_{args.role}.{datetime.now(JST).strftime('%Y%m%d%H%M')}.zip"
    put(status,save_verified(folder,output,paths))
    if args.role=="Z690-1":
        put(args.run/"private_transfer_receipt.json",save_verified(folder,args.downloads/PACKETS_NAME,paths))


def early_handoff(args, marker, packets, bad, remote_sha, precision_evidence):
    from report import early_report
    from results import RESULT_PATH, integrated, publish
    from handoff import save_verified
    from protocol import SEEDS
    keys = {f"{arm}_{seed}" for arm in ("A","H") for seed in SEEDS}
    if bad or not keys<=set(packets) or set(precision_evidence)!=set(PLAN["legacy_a"]):
        return
    state = args.run/"h_vs_a_zip.json"
    folder = args.run/"h_vs_a"
    if not state.is_file():
        folder = integrated(args.run,packets,bad,remote_sha,precision_evidence,early=True)
        early_report(folder,marker)
        subprocess.run([args.plot_python,str(HERE/"report.py"),str(folder)],check=True,
                       env={**worker_env(),"MPLCONFIGDIR":str(args.run/"private/matplotlib")})
        files = early_public_files(folder)
        local = args.downloads/f"PanStab_FullEL_H_vs_A.{datetime.now(JST).strftime('%Y%m%d%H%M')}.zip"
        pack = save_verified(folder,local,files)
        put(state,{**pack,"published":None})
    if public_allowed(args.run,"bigmhc_integrated") and not read(state).get("published"):
        files = early_public_files(folder)
        commit = publish(args.run,"h_vs_a",{RESULT_PATH/"h_vs_a"/p.name:p for p in files})
        relative = RESULT_PATH/"h_vs_a"
        base = "https://github.com/hase62/stability-label-curation"
        put(state,{**read(state),"published":commit,"commit_url":f"{base}/commit/{commit}",
                   "result_url":f"{base}/tree/{commit}/{relative}",
                   "csv_url":f"{base}/blob/{commit}/{relative}/PAIRED_BOOTSTRAP.csv"})


def early_public_files(folder):
    names = {"ABSOLUTE_METRICS.csv","ABSOLUTE_METRICS_SEED_MEAN.csv","PAIRED_BY_SEED.csv",
             "PAIRED_BOOTSTRAP.csv","REPORT_JA.md","VERIFIED_REMOTE_INPUTS.json"}
    files = [p for p in folder.iterdir() if p.name in names or
             (p.name.startswith("FIGURE_") and p.suffix==".csv") or
             (p.name.startswith(("PAIRED_","ABSOLUTE_")) and p.suffix==".pdf")]
    need(names<=set(p.name for p in files),"Incomplete H versus A handoff")
    return files


def public_allowed(run,scope):
    path=run/"private"/"PUBLICATION_APPROVAL.json"
    if not path.is_file():
        return False
    approved=read(path)
    return (approved.get("experiment")==EXPERIMENT and approved.get("scope",{}).get(scope) is True
            and approved.get("implementation_commit")==read(run/"launch.json")["implementation_commit"]
            and bool(approved.get("written_evidence_reference")))


def cycle(args, integrate=True):
    from bridge import verify_a
    from baseline_precision import collect_local, merge
    from results import (RESULT_PATH, collect_tree, evaluate, integrated, publish, published_tree, tagged_result, validate_packet)
    from report import historical, manuscript
    from handoff import PACKETS_NAME, inspect_zip, save_verified
    import tempfile
    m=launch(args.run)
    lock=read(args.run/"inputs.lock.json")
    role=args.role
    slug=ROLES[role]
    local=args.run/"packets"/slug
    local.mkdir(parents=True,exist_ok=True)
    ready, errors=[], {}
    for key in assigned(role):
        if not (args.run/"workers"/key/"predictions_complete.json").is_file():
            continue
        try:
            if not (local/key/"receipt.json").is_file():
                evaluate(args.run,key,role,m,lock)
            validate_packet(local/key,role,key,m,lock)
            ready.append(key)
            status=args.run/"packet_status"/f"{key}.json"
            if not status.is_file():
                put(status,{"state":"local","at":stamp()})
        except (ValueError,OSError,KeyError) as exc:
            errors[key]=str(exc)
    net_error=None
    directory=RESULT_PATH/slug
    packets=verify_a(args.run,lock)
    # A precision supplements are derived once on the machine that already owns the historical vectors.
    for key,owner in PLAN["legacy_a"].items():
        if owner==slug:
            try:
                collect_local(args.run,key,packets[key],local/"historical_precision"/key)
            except (KeyError,ValueError,OSError) as exc:
                errors[f"{key}_precision"]=str(exc)
    supplement_files = {directory/f.relative_to(local):f for f in
                        (local/"historical_precision").rglob("*") if f.is_file() and
                        f.name in {"receipt.json","draw_metrics.csv.gz"}}
    if ready:
        manifest=local/"manifest.json"
        put(manifest,{"experiment":EXPERIMENT,"role":role,"implementation":m["implementation_commit"],
                      "keys":{k:sha(local/k/"receipt.json") for k in ready}})
        if public_allowed(args.run,"bigmhc_packets"):
            records={directory/k/f:local/k/f for k in ready for f in ("metrics.csv","draw_metrics.csv.gz","receipt.json")}
            records.update(supplement_files)
            records[directory/manifest.name]=manifest
            try:
                commit=publish(args.run,slug,records)
                for key in ready:
                    put(args.run/"packet_status"/f"{key}.json",{"state":"remote","at":stamp(),"main_commit":commit})
            except (OSError,ValueError,subprocess.SubprocessError) as exc:
                net_error=f"GitHub publication: {type(exc).__name__}"
    if set(ready)==set(assigned(role)):
        machine_handoff(args,ready,m)
    bad={}
    precision_roots = []
    precision_evidence = {}
    local_tree = args.run/"packet_views"
    local_view = local_tree/directory
    local_view.parent.mkdir(parents=True,exist_ok=True)
    if not local_view.is_symlink():
        local_view.symlink_to(local,target_is_directory=True)
    precision_roots.append(local_tree)
    try:
        _,remote_sha,tree=published_tree(args.run)
        remote,bad=collect_tree(tree,m,lock)
        precision_roots.append(tree)
        packets.update(remote)
    except (OSError,ValueError,subprocess.SubprocessError) as exc:
        remote_sha=None
        net_error=f"Remote collection: {type(exc).__name__}"
    for key in ready:
        record=validate_packet(local/key,role,key,m,lock)
        if key in packets and packets[key][3]!=record[3]:
            bad[key]="Conflicting authenticated local and public packet"
        packets[key]=record
    incoming=args.downloads/PACKETS_NAME
    if role=="Z790" and incoming.is_file():
        try:
            with tempfile.TemporaryDirectory(prefix="remote-packets-",dir=args.run) as tmp:
                path=Path(tmp)
                inspect_zip(incoming,path)
                private,issues=collect_tree(path,m,lock)
                precision_evidence.update(merge(packets,[path]))
                need(set(private)==set(assigned("Z690-1")) and not issues,"Private role packet set is incomplete")
                for key,record in private.items():
                    if key in packets and packets[key][3]!=record[3]:
                        bad[key]="Conflicting authenticated private and public packet"
                    packets[key]=record
        except (OSError,ValueError,KeyError) as exc:
            bad["private_handoff"]=str(exc)
    try:
        more = merge(packets,precision_roots)
        need(all(precision_evidence.get(k,h)==h for k,h in more.items()),"Conflicting public/private A precision draws")
        precision_evidence.update(more)
    except (ValueError,OSError,KeyError) as exc:
        bad["historical_precision"] = str(exc)
    receipt={"historical_A_precision_draws":sorted(precision_evidence),"verified":sorted(packets),"missing":sorted(KEYS-set(packets)),
         "rejected":bad,"local_evaluation_issues":errors,"main":remote_sha,"at":stamp(),"error":net_error}
    put(args.run/"collection.json",receipt)
    if not integrate or role!="Z790":
        return
    early_handoff(args,m,packets,bad,remote_sha,precision_evidence)
    if set(packets)!=KEYS or bad:
        return
    folder=args.run/"integrated"
    state=args.run/"integrated_zip.json"
    if not state.is_file() or read(state).get("historical_A_precision_draws")!=precision_evidence:
        folder=integrated(args.run,packets,bad,remote_sha,precision_evidence)
        historical(folder)
        manuscript(folder,lock,m)
        subprocess.run([args.plot_python,str(HERE/"report.py"),str(folder)],check=True,
                       env={**worker_env(),"MPLCONFIGDIR":str(args.run/"private/matplotlib")})
        for src in (HERE/"plan.json",args.run/"launch.json",args.run/"preflight/A_REUSE_MANIFEST.json"):
            shutil.copyfile(src,folder/src.name)
        shutil.copyfile(args.run/"GATE_STATUS.json",folder/"GATE_STATUS.json")
        shutil.copyfile(HERE/"EXPLORATORY_RELEASE.md",folder/"EXPLORATORY_RELEASE.md")
        review = roots().project_runs_dir/EXPERIMENT/"preflight/EXPLORATORY_RELEASE_REVIEW.json"
        shutil.copyfile(review,folder/"EXPLORATORY_RELEASE_REVIEW.json")
        shutil.copyfile(HERE/"FULL_RELEASE.md",folder/"FULL_RELEASE.md")
        for name in ("SOURCE_AND_LICENSE_MANIFEST.json","MASK_COVERAGE_BY_STRATUM.csv","GATE_REPORT.json",
                     "STABILITY_VALIDATION_STRATA.csv","STABILITY_VALIDATION_COVERAGE.csv"):
            shutil.copyfile(roots().project_runs_dir/EXPERIMENT/"private"/name,folder/name)
        text(folder/"REPRODUCTION.md","See the pinned implementation and private handoff contract. "
             "No weights, raw predictions or direct stability benchmark are included.\n")
        target=args.downloads/f"PanStab_FullEL_Integrated.{datetime.now(JST).strftime('%Y%m%d%H%M')}.zip"
        pack=save_verified(folder,target,[p for p in folder.iterdir() if p.is_file() and p.name!="SHA256SUMS.txt"])
        put(state,{**pack,"published":None,"historical_A_precision_draws":precision_evidence})
    if ((args.run/"integrated_publication_confirmed.json").exists()):
        return
    if public_allowed(args.run,"bigmhc_integrated") and len(precision_evidence)==len(PLAN["legacy_a"]):
        release=("ABSOLUTE_METRICS.csv","ABSOLUTE_METRICS_SEED_MEAN.csv","PAIRED_BY_SEED.csv",
                 "PAIRED_BOOTSTRAP.csv","FIGURE_ABSOLUTE_METRICS_SOURCE.csv",
                 "FIGURE_PAIRED_AP_SOURCE.csv","FIGURE_PAIRED_AUROC_SOURCE.csv",
                 "FIGURE_PAIRED_PPV10_SOURCE.csv","FIGURE_PAIRED_PPV20_SOURCE.csv",
                 "HISTORICAL_COMPARISON.csv","REPRODUCTION.md","A_REUSE_MANIFEST.json",
                 "VERIFIED_REMOTE_INPUTS.json","METHODS_RESULTS_EN.md","REPORT_JA.md")
        f={RESULT_PATH/"integrated"/name:folder/name for name in release if (folder/name).is_file()}
        f.update({RESULT_PATH/"integrated"/p.name:p for p in folder.glob("*.pdf")})
        commit=publish(args.run,"integrated",f)
        tag=tagged_result(args.run,commit)
        put(args.run/"integrated_publication_confirmed.json",{"commit":commit,"tag":tag,"at":stamp()})
        put(state,{**read(state),"published":commit})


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
    parser.add_argument("--run",type=Path,default=roots().project_runs_dir/EXPERIMENT/"all18")
    parser.add_argument("--downloads")
    parser.add_argument("--teacher-python",default=sys.executable)
    parser.add_argument("--plot-python",default=sys.executable)
    parser.add_argument("--gpu",type=int)
    parser.add_argument("--key",choices=sorted(KEYS))
    parser.add_argument("--legacy-prepared",type=Path,default=roots().project_runs_dir/"full-el-im-20261220-v1/prepared")
    args=parser.parse_args()
    if args.command in {"release-masks","release-exploratory"}:
        raise ValueError("Those launch authorizations are retired. Use the new campaign release.")
    args.run=args.run.resolve()
    need(args.run.is_relative_to(roots().project_runs_dir),"Keep this experiment under project RUNS")
    args.downloads=downloads(args.downloads)
    if args.command=="release-campaign":
        from campaign import release
        need(args.role=="Z790","The coordinator issues this release")
        with exclusive(args.run/"locks/campaign_stage.lock"):
            release(args.run,args.downloads,args.legacy_prepared)
        return
    if args.command in {"audit","validate-stability","release-masks"}:
        need(args.role=="Z790","Only the designated, licensed Z790 performs predictor work")
        actual=subprocess.check_output(["powershell.exe","-NoProfile","-NonInteractive","-Command",
                                     "[Environment]::MachineName"],text=True).strip()
        need(actual.casefold()=="z790","Wrong physical host for licensed prediction")
        from validation import stage,validated_stability,validation_zip,release_masks,source_manifest
        with exclusive(args.run/"locks"/"prepare.lock"):
            frozen,rows,panel,known,audit=stage(args.run,args.legacy_prepared)
            if args.command=="audit":
                print("Verified old baseline, population and external-panel inventory",flush=True)
                return
            report,ids=validated_stability(args.run,args.legacy_prepared,frozen,rows,panel,known,audit)
            put(args.run/"private/SOURCE_AND_LICENSE_MANIFEST.json",source_manifest(args.run))
            receipt=args.run/"validation_zip.json"
            if not receipt.exists() or read(receipt).get("gate_report_sha256")!=sha(args.run/"private/GATE_REPORT.json"):
                print(validation_zip(args.run,args.downloads,report),flush=True)
            if args.command=="release-masks":
                print(release_masks(args.run,args.downloads,frozen,report,ids),flush=True)
        return
    if args.command=="import-masks":
        from campaign import machine
        from handoff import install_transfer
        need(args.role=="Z690-1" and machine().casefold()==args.role.casefold(),"Import on the designated receiver")
        with exclusive(args.run/"locks"/"prepare.lock"):
            install_transfer(args.run,args.downloads/CAMPAIGN_ZIP,args.legacy_prepared,campaign=True)
        return
    if args.command=="status" and not (args.run/"launch.json").exists():
        from report import progress
        print(progress(args.run,args.role,args.downloads))
        return
    launch(args.run)
    need(read(args.run/"GATE_STATUS.json").get("campaign_scope")=="all_18","Use the all-series campaign handoff")
    if args.command=="verify":
        verify(args)
    elif args.command=="smoke":
        from training import smoke
        from report import gpu_info
        gpu=next(x for x in gpu_info() if int(x[0])==args.gpu)
        need(os.environ.get("CUDA_VISIBLE_DEVICES")==gpu[1],"Smoke CUDA visibility must use the assigned UUID")
        smoke(args.run)
        cert=args.run/"preflight/smoke.json"
        put(args.run/"preflight"/f"smoke-{args.gpu}.json",{**read(cert),"uuid":gpu[1]})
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
        if args.key==H123:
            from campaign import launch_old_action
            need(args.command=="infer","H/123 fit remains in its original run")
            raise SystemExit(launch_old_action(args.run,"infer",args.gpu))
        from training import fit, infer
        (fit if args.command=="fit" else infer)(args.run,args.key,str(args.gpu))


if __name__=="__main__":
    main()
