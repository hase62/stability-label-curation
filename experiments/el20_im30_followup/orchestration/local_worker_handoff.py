"""Keep worker artifacts in local Downloads and publish only compact summaries."""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time
import zipfile

from capture_runtime import dump, read_json, sha
from collect_three import PUBLIC, git, remote_sha
from coord_cutover import acquire_exclusive

STAMP = "202612070056"
MACHINES = {"WIN":"WIN_WSL2","SSH":"SSH_LINUX"}
BASENAME = "el20-im30-replication-202612062305"


def downloads():
    if shutil.which("powershell.exe"):
        ps = "(New-Object -ComObject Shell.Application).Namespace('shell:Downloads').Self.Path"
        path = subprocess.check_output(["powershell.exe", "-NoProfile", "-NonInteractive",
                                        "-Command", ps], text=True).strip()
        if not path:
            raise ValueError("Windows Known Downloads is unavailable")
        return Path(subprocess.check_output(["wslpath","-u",path],text=True).strip())
    if shutil.which("xdg-user-dir"):
        path = Path(subprocess.check_output(["xdg-user-dir","DOWNLOAD"],text=True).strip())
        if path != Path.home() and path.is_absolute():
            return path
    return Path.home()/"Downloads"


def stop_legacy_relay(root):
    """Stop only this actor's legacy WIN receipt relay. Preserve its trainer."""
    export = os.fsencode(root/"export")
    found = []
    if root.name != BASENAME+"-WIN_WSL2":
        return found
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            parts = (proc/"cmdline").read_bytes().split(b"\0")
            scripts = [p for p in parts if p.endswith(b"/code/return_relay.py")]
            if len(scripts) != 1 or export not in parts:
                continue
            study = Path(os.fsdecode(scripts[0])).parent.parent/"study.json"
            if read_json(study)["machine"] != "WIN_WSL2":
                continue
            os.kill(int(proc.name),signal.SIGTERM)
            found.append(int(proc.name))
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    return found


def copy_checked(src,dst,digest):
    if dst.is_file():
        if sha(dst) != digest:
            raise ValueError(f"Previously saved file differs: {dst}")
        return
    with tempfile.TemporaryDirectory(prefix=".copy-", dir=dst.parent) as tmp:
        staged = Path(tmp)/dst.name
        shutil.copyfile(src,staged)
        if sha(staged) != digest or dst.exists():
            raise ValueError(f"Local copy changed: {dst}")
        staged.rename(dst)


def epoch_table(root, fitrows, target):
    fields = ("arm","seed","stage","epoch","train_update_BCE","validation_AP",
              "validation_AUROC","macro_HLA_AP","IM_full_fit_BCE","weighted_BCE","wall_seconds")
    output = []
    keys = set()
    for fit in fitrows:
        arm, seed = fit["arm"], fit["seed"]
        if fit["status"] != "COMPLETE":
            continue
        for file in sorted((root/"attempts"/f"{arm}_{seed}"/"metrics/epochs").glob(f"{arm}_{seed}_*.json")):
            raw = read_json(file)
            parts = file.stem.removeprefix(f"{arm}_{seed}_").rsplit("_",1)
            if len(parts)!=2 or not parts[1].isdigit():
                continue
            stage,epoch = raw.get("stage",parts[0]),int(raw.get("epoch",parts[1]))
            values = {k:raw.get(k) for k in fields}
            values.update(arm=arm,seed=seed,stage=stage,epoch=epoch)
            key = arm,seed,stage,epoch
            if key in keys:
                raise ValueError(f"Duplicate local epoch: {key}")
            keys.add(key)
            output.append(values)
    with target.open("x",newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields,lineterminator="\n")
        writer.writeheader()
        writer.writerows(output)


def author_zip(path, entries):
    checksums = {name:sha(p) for name,p in entries.items()}
    with zipfile.ZipFile(path,"x",zipfile.ZIP_DEFLATED,compresslevel=6) as z:
        for name,p in entries.items():
            z.write(p,name)
        z.writestr("SHA256SUMS.txt","".join(f"{h}  {n}\n" for n,h in sorted(checksums.items())))
    with zipfile.ZipFile(path) as z:
        if z.testzip() is not None or set(z.namelist()) != set(checksums)|{"SHA256SUMS.txt"}:
            raise ValueError("Author package verification failed")
        for name,digest in checksums.items():
            with z.open(name) as stream:
                if hashlib.file_digest(stream,"sha256").hexdigest()!=digest:
                    raise ValueError(f"Corrupt author member {name}")


def build_handoff(root, role, dest):
    export = root/"export"
    public = root/"public_fragment"
    manifest = read_json(public/"RESULTS_MANIFEST.json")
    if manifest["machine"] != MACHINES[role] or len(manifest["results"]) != 15:
        raise ValueError("Worker results do not match role and scope")
    sidecar = export/f"Return_{role}.{STAMP}.sha256"
    match = re.fullmatch(rf"([a-f0-9]{{64}})  (Return_{role}\.([0-9]{{12}})\.zip)\n",sidecar.read_text())
    if not match:
        raise ValueError("Invalid local archive receipt")
    digest, name, date = match.groups()
    if sha(export/name) != digest:
        raise ValueError("Local worker archive digest differs")
    output = dest/f"Paper_Result.{date}"
    output.mkdir(parents=True,exist_ok=True)
    inventory = output/"LOCAL_ARTIFACT_INVENTORY.json"
    if inventory.is_file():
        checks = read_json(inventory)
        for item in checks["files"]:
            p=output/Path(item["downloads_relative_path"]).name
            if sha(p) != item["sha256"] or p.stat().st_size != item["bytes"]:
                raise ValueError(f"Existing Downloads handoff differs: {p}")
        return output

    copy_checked(export/name, output/name, digest)
    author = output/f"Paper_{role}.{date}.zip"
    with tempfile.TemporaryDirectory(prefix=".author-",dir=output) as temp:
        wk=Path(temp)
        epochs=wk/"LEARNING_CURVES.csv"
        epoch_table(root,manifest["results"],epochs)
        copy_checked(epochs,output/epochs.name,sha(epochs))
        entries={epochs.name:epochs,"RESULTS_MANIFEST.json":public/"RESULTS_MANIFEST.json"}
        for fit in manifest["results"]:
            if fit["status"]!="COMPLETE":
                continue
            prefix=f"{fit['arm']}_{fit['seed']}"
            entries[f"fits/{prefix}/metrics.json"]=public/"fits"/prefix/"metrics.json"
        staged=wk/author.name
        author_zip(staged,entries)
        copy_checked(staged,author,sha(staged))
    files=[dict(downloads_relative_path=f"{output.name}/{p.name}",bytes=p.stat().st_size,
                sha256=sha(p),kind=kind) for p,kind in ((author,"AUTHOR_ZIP"),(output/name,"PRIVATE_WORKER_ARCHIVE"))]
    dump(inventory,dict(machine=MACHINES[role],batch="202612062305",files=files))
    with (output/"LOCAL_PATHS.txt").open("x") as f:
        for item in files:
            p=dest/item["downloads_relative_path"]
            windows=shutil.which("powershell.exe")
            printable=subprocess.check_output(["wslpath","-w",os.fspath(p)],text=True).strip() if windows else str(p)
            f.write(f'{item["sha256"]}  {item["bytes"]}  {printable}\n')
    return output


def publish_inventory(root, role, output):
    # The fit supervisor owns the initial push. Append only after its exact
    # assigned manifest is visible on its own branch.
    ref=f"refs/heads/results/el20-im30-{role.lower()}"
    prev=remote_sha(PUBLIC,ref)
    if prev is None:
        return False
    with tempfile.TemporaryDirectory(prefix=".worker-public-",dir=root) as temp:
        repo=Path(temp)
        git("init",cwd=repo)
        git("fetch","--depth","1","--no-tags",PUBLIC,ref,cwd=repo)
        if git("rev-parse","FETCH_HEAD",cwd=repo).decode().strip()!=prev:
            return False
        git("switch","--detach",prev,cwd=repo)
        dest=repo/"worker_results"/role.lower()
        if sha(dest/"RESULTS_MANIFEST.json")!=sha(root/"public_fragment/RESULTS_MANIFEST.json"):
            raise ValueError("Result ref no longer matches this worker's frozen manifest")
        for name in ("LOCAL_ARTIFACT_INVENTORY.json","LEARNING_CURVES.csv"):
            item=dest/name
            if item.exists() and sha(item)!=sha(output/name):
                raise ValueError(f"Different result metadata already published: {name}")
            if not item.exists():
                shutil.copyfile(output/name,item)
            git("add","-f","--",item,cwd=repo)
        if not git("diff","--cached","--name-only",cwd=repo).strip():
            return True
        git("-c","user.name=EL20-IM30 worker","-c","user.email=el20-im30-worker@users.noreply.github.com",
            "commit","-m",f"Record {role} local archives and epoch-level figure data",cwd=repo)
        head=git("rev-parse","HEAD",cwd=repo).decode().strip()
        git("-c","credential.helper=","-c","credential.helper=!gh auth git-credential",
            "push",PUBLIC,f"HEAD:{ref}",cwd=repo)
        return remote_sha(PUBLIC,ref)==head


def main(a):
    os.umask(0o077)
    if not a.root.is_dir() or a.root.name!=BASENAME+"-"+MACHINES[a.role]:
        raise ValueError("Expected local worker-run directory for this role")
    if a.stop_legacy_relay:
        print("Stopped legacy relay PIDs:",stop_legacy_relay(a.root),flush=True)
    if a.disconnect_only:
        return
    dest=(a.downloads or downloads()).resolve()
    dest.mkdir(parents=True,exist_ok=True)
    with acquire_exclusive(a.root/"local-downloads.lock"):
        while True:
            try:
                if (a.root/"export"/f"Return_{a.role}.{STAMP}.sha256").is_file() and (
                    a.root/"public_fragment/RESULTS_MANIFEST.json").is_file():
                    result=build_handoff(a.root,a.role,dest)
                    print(f"Verified local Downloads artifacts: {result}",flush=True)
                    if not a.publish or publish_inventory(a.root,a.role,result):
                        return
            except (OSError,subprocess.SubprocessError) as e:
                if not a.watch:
                    raise
                print(f"Local export or GitHub will retry: {type(e).__name__}",flush=True)
            if not a.watch:
                return
            time.sleep(60)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("role",choices=tuple(MACHINES))
    p.add_argument("root",type=lambda x:Path(x).resolve())
    p.add_argument("--downloads",type=Path)
    p.add_argument("--watch",action="store_true")
    p.add_argument("--publish",action="store_true")
    p.add_argument("--stop-legacy-relay",action="store_true")
    p.add_argument("--disconnect-only",action="store_true")
    main(p.parse_args())
