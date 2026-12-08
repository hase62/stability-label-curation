"""Overlay six authorized keys on the existing WIN runtime and fixed assets."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import zipfile

KEYS = (("R4",456),("UP",456),("AUX",123),("T",456),("D",42),("P",123))
RUN_REL = "codex/runs/stability-label-curation/el20-im30-replication-202612062305-WIN_WSL2"
DEFAULT_PY = "codex/data/stability-label-curation/el20-im30-replication-202612062305/runtime/venv/bin/python"
PUBLIC = "https://github.com/hase62/stability-label-curation.git"


def sha(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(p):
    return json.loads(p.read_text())


def serialized(v):
    return json.dumps(v, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def input_source(delta, base, manifest, rel):
    if rel in manifest["delta_paths"]:
        return delta/"files"/rel
    reuse = Path(manifest["base_paths"][rel])
    if reuse.is_absolute() or ".." in reuse.parts:
        raise ValueError("Unsafe existing asset location")
    return base/"training_preview"/reuse


def bundle(delta, base):
    manifest = read(delta/"WIN_EXTRA6.json")
    if sha(base/"PAYLOAD_SHA256SUMS.txt") != manifest["win_payload_manifest_sha256"]:
        raise ValueError("Wrong previously delivered WIN package")
    old = read(base/"study.json")
    if old["machine"]!="WIN_WSL2" or sha(base/old["runtime"])!=old["runtime_sha256"]:
        raise ValueError("Existing WIN fixed runtime binding differs")
    if any(old[k]!=manifest[k] for k in ("owner_matrix_sha256","protocol_sha256","release_sha256",
                                        "runtime_sha256","evaluation_manifest")):
        raise ValueError("WIN inputs or scientific contract differs")
    entries=manifest["keys"]
    if tuple((row["arm"],row["seed"]) for row in entries)!=KEYS:
        raise ValueError("Wrong WIN supplemental allocation")
    for rel, item in manifest["files"].items():
        name=Path(rel)
        if name.is_absolute() or ".." in name.parts or str(name)!=item["root_path"]:
            raise ValueError("Unsafe file location")
        p=input_source(delta,base,manifest,rel)
        if not p.is_file() or p.is_symlink() or p.resolve()!=p or p.stat().st_size!=item["bytes"] or sha(p)!=item["sha256"]:
            raise ValueError(f"Input mismatch: {rel}")
    return manifest,old


def git(*args,cwd=None):
    return subprocess.check_output(["git",*map(str,args)],cwd=cwd,text=True,stderr=subprocess.STDOUT)


def publish(delta, root, cfg, manifest):
    # Keep the original branch and original manifest; each completed key is
    # independently visible under the disjoint supplemental namespace.
    fit_dir=root/"public_fragment/fits"
    receipts=root/"receipts"
    keys=[]
    for arm,seed in KEYS:
        p=receipts/f"{arm}_{seed}.json"
        if p.is_file() and (r:=read(p))["status"]=="COMPLETE":
            prefix=f"{arm}_{seed}"
            paths=fit_dir/prefix
            m=read(paths/"metrics.json")
            if m["draws_artifact_sha256"]!=sha(paths/"draw_metrics.npz"):
                raise ValueError("Computed array receipt differs")
            proof=next(row for row in manifest["keys"] if (row["arm"],row["seed"])==(arm,seed))
            keys.append(dict(arm=arm,seed=seed,status="COMPLETE",input_sha256=proof["input_sha256"],
                             score_hashes=r["score_hashes"]))
    if not keys:
        return
    ref="refs/heads/results/el20-im30-win"
    last=None
    for _ in range(4):
        try:
            with TemporaryDirectory(prefix=".git-delta-",dir=root) as t:
                temp=Path(t)
                git("init",cwd=temp)
                found=git("ls-remote",PUBLIC,ref).split()
                source=ref if found else "refs/heads/main"
                git("fetch","--depth","1","--no-tags",PUBLIC,source,cwd=temp)
                git("checkout","--detach","FETCH_HEAD",cwd=temp)
                target=temp/"worker_results/win/extra6"
                target.mkdir(parents=True,exist_ok=True)
                proof=target/"RESULTS_MANIFEST.json"
                if proof.is_file():
                    previous=read(proof)
                    if previous["authorization_sha256"]!=sha(delta/"WIN_EXTRA6.json"):
                        raise ValueError("An incompatible supplemental queue already exists")
                    old={(r["arm"],r["seed"]):r for r in previous["results"]}
                    if any(k not in {(r["arm"],r["seed"]) for r in keys} for k in old):
                        raise ValueError("Refusing to remove previously published results")
                proof.write_text(serialized(dict(machine="WIN_WSL2",batch=cfg["batch"],
                    owner_matrix_sha256=cfg["owner_matrix_sha256"],protocol_sha256=cfg["protocol_sha256"],
                    input_release_sha256=cfg["release_sha256"],
                    authorization_sha256=sha(delta/"WIN_EXTRA6.json"),results=keys)))
                git("add","-f","--",proof,cwd=temp)
                for row in keys:
                    key=f"{row['arm']}_{row['seed']}"
                    dest=target/"fits"/key
                    dest.mkdir(parents=True,exist_ok=True)
                    for n in ("metrics.json","draw_metrics.npz"):
                        p=fit_dir/key/n
                        q=dest/n
                        if q.exists() and sha(p)!=sha(q):
                            raise ValueError(f"Previously published supplemental result differs: {key}")
                        if not q.exists():
                            q.write_bytes(p.read_bytes())
                        git("add","-f","--",q,cwd=temp)
                if not git("diff","--cached","--name-only",cwd=temp).strip():
                    return
                git("-c","user.name=EL20-IM30 worker","-c","user.email=el20-im30-worker@users.noreply.github.com",
                    "commit","-m","Record independently validated WIN supplemental keys",cwd=temp)
                git("-c","credential.helper=","-c","credential.helper=!gh auth git-credential",
                    "push",PUBLIC,f"HEAD:{ref}",cwd=temp)
                return
        except subprocess.CalledProcessError as error:
            last=error
            time.sleep(3)
    print(f"Supplemental results kept locally. Git exited {last.returncode}.",flush=True)


def main(a):
    delta,base=a.delta,a.base
    manifest,cfg=bundle(delta,base)
    sys.path.insert(0,str(base/"code"))
    from host_supervisor import fit_one, busy, devices
    from worker_key import own_gpu, stage
    man={"files":manifest["files"],"tm":manifest["tm"]}
    proof={"seal_sha256":manifest["parent_protocol_seal_sha256"]}
    if a.verify_only:
        if a.verify_only=="files":
            print("WIN_DELTA_OVERLAY_FILES_PASS")
            return
    if a.repo is None:
        a.repo=Path.home()/f"codex/repos/stability-label-curation-multihost-{cfg['orchestration_commit']}"
    root=a.root
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    baseline=Path.home()/RUN_REL
    lock_file=baseline/"supervisor.lock"
    if not a.verify_only and not lock_file.is_file():
        raise ValueError("Start the original WIN package before appending the supplemental keys")
    (root/"receipts").mkdir(exist_ok=True)
    (root/"export").mkdir(exist_ok=True)
    overlay=root/"overlay"
    if not overlay.exists():
        with TemporaryDirectory(prefix=".overlay-",dir=root) as temporary:
            temp=Path(temporary)/"overlay"
            for rel in manifest["files"]:
                src=input_source(delta,base,manifest,rel)
                target=temp/"training_preview"/rel
                target.parent.mkdir(parents=True,exist_ok=True)
                try:
                    os.link(src,target)
                except OSError:
                    import shutil
                    shutil.copyfile(src,target)
            (temp/"evaluation").symlink_to(base/"evaluation",target_is_directory=True)
            (temp/"code").symlink_to(base/"code",target_is_directory=True)
            temp.rename(overlay)
    if a.verify_only=="loaders":
        for r in manifest["keys"]:
            key=f"{r['arm']}_{r['seed']}"
            dest=root/"tests"/key
            stage(overlay/"training_preview",dest,a.repo,proof,man,r)
            (dest/"cohorts").mkdir()
            import shutil
            for cohort in ("IMPROVE","Neo"):
                n=f"{cohort}_identities.jsonl"
                shutil.copyfile(base/"evaluation"/n,dest/"cohorts"/n)
            subprocess.run([str(a.python),"-B",str(base/"code/verify_payload_inputs.py"),
                            "one",str(dest),r["arm"],str(r["seed"])],check=True)
        return

    # The original WIN supervisor owns this lock across fitting and inference.
    # The supplemental queue starts only at that natural boundary, with both
    # GPUs available to this same local scheduler.
    with lock_file.open("r+") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        original=baseline/"public_fragment/RESULTS_MANIFEST.json"
        if not original.is_file():
            raise ValueError("The original WIN dispatch has not reached its natural boundary")
        from concurrent.futures import ThreadPoolExecutor
        parked=[r for r in manifest["keys"] if not (root/"receipts"/f"{r['arm']}_{r['seed']}.json").exists()]
        active={}
        visible=devices()
        if not visible:
            raise ValueError("No eligible physical RTX 4090")
        with ThreadPoolExecutor(max_workers=len(visible)) as pool:
            while parked or active:
                completed=False
                for uuid,future in list(active.items()):
                    if future.done():
                        future.result()
                        del active[uuid]
                        completed=True
                if completed:
                    publish(delta,root,cfg,manifest)
                from worker_key import normalize_uuid
                occupied=busy()
                for _,uuid in visible:
                    if not parked or uuid in active or normalize_uuid(uuid) in occupied:
                        continue
                    env,_=own_gpu(a.python,read(base/cfg["runtime"]),uuid)
                    row=parked.pop(0)
                    active[uuid]=pool.submit(fit_one,overlay,cfg,{**row,"seed":str(row["seed"])},
                                              root,a.repo,a.python,uuid,env,proof,man,row)
                if parked or active:
                    time.sleep(12)
        publish(delta,root,cfg,manifest)
        save_local(root,base,manifest,a.downloads)


def save_local(root,base,manifest,downloads):
    # Only local artifacts. No relay or copying to an external service.
    from datetime import datetime, timedelta, timezone
    role="WIN"
    date=datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d%H%M")
    if downloads is None:
        ps="(New-Object -ComObject Shell.Application).Namespace('shell:Downloads').Self.Path"
        win=subprocess.check_output(["powershell.exe","-NoProfile","-NonInteractive","-Command",ps],
                                    text=True).strip()
        if not win:
            raise ValueError("Windows Known Downloads was not resolved")
        downloads=Path(subprocess.check_output(["wslpath","-u",win],text=True).strip())
    dest=downloads/f"Extra6_WIN.{date}"
    dest.mkdir(parents=True)
    all_data={}
    summary={}
    for row in manifest["keys"]:
        name=f"{row['arm']}_{row['seed']}"
        rec=root/"receipts"/f"{name}.json"
        val=read(rec)
        summary[f"status/{rec.name}"]=rec
        if val["status"]=="COMPLETE":
            fit=root/"public_fragment/fits"/name
            summary[f"metrics/{name}.json"]=fit/"metrics.json"
            all_data[f"draws/{name}.npz"]=fit/"draw_metrics.npz"
            for item in (root/"attempts"/name/"private/predictions").glob("*.jsonl"):
                all_data[f"private_predictions/{item.name}"]=item
    listing=[]
    for n,files in ((f"Paper_WIN_Extra6.{date}.zip",summary),
                    (f"Private_WIN_Extra6.{date}.zip",{**summary,**all_data})):
        p=dest/n
        hashes={m:sha(s) for m,s in files.items()}
        with zipfile.ZipFile(p,"x",zipfile.ZIP_DEFLATED,compresslevel=5) as z:
            for m,s in files.items():
                z.write(s,m)
            z.writestr("SHA256SUMS.txt","".join(f"{h}  {x}\n" for x,h in sorted(hashes.items())))
        with zipfile.ZipFile(p) as z:
            assert z.testzip() is None
            for member,h in hashes.items():
                with z.open(member) as f:
                    assert hashlib.file_digest(f,"sha256").hexdigest()==h
        listing.append((n,p.stat().st_size,sha(p)))
    (dest/"INVENTORY.json").write_text(serialized(dict(machine=role,files=listing)))
    print(dest,flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--delta",type=lambda v:Path(v).resolve(),default=Path(__file__).resolve().parent)
    p.add_argument("--base",type=lambda v:Path(v).resolve(),required=True)
    p.add_argument("--root",type=Path,default=Path.home()/(RUN_REL+"-extra6"))
    p.add_argument("--python",type=Path,default=Path.home()/DEFAULT_PY)
    p.add_argument("--repo",type=Path)
    p.add_argument("--downloads",type=Path)
    p.add_argument("--verify-only",choices=("files","loaders"))
    main(p.parse_args())
