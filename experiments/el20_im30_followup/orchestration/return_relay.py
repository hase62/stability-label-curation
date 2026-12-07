"""Send completed WIN artifacts only to the locally matched private sync route."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

STAMP = "202612070056"
ROUTE = f"ReturnRoute.{STAMP}.id"


def find_route(marker):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        return None
    script = r"""
$info=Join-Path $env:LOCALAPPDATA 'Dropbox\info.json'
if(Test-Path -LiteralPath $info){(Get-Content -LiteralPath $info -Raw)}
"""
    p = subprocess.run([powershell,"-NoProfile","-NonInteractive","-Command",script],
                       capture_output=True,text=True,check=True,timeout=35)
    if not p.stdout.strip():
        return None
    routes = set()
    for account in json.loads(p.stdout).values():
        if not account.get("path"):
            continue
        root = subprocess.check_output(["wslpath","-u",account["path"]],text=True).strip()
        target = Path(root)/f"EL20IM30.{STAMP}"/"WIN"
        ticket = target/ROUTE
        if ticket.is_file() and ticket.read_text().strip() == marker:
            routes.add(target.resolve())
    if len(routes) > 1:
        raise ValueError("Multiple private return paths match this route")
    return next(iter(routes), None)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def publish(src, dst, expected=None):
    if dst.exists():
        if sha(dst) != (expected or sha(src)):
            raise ValueError(f"Conflicting return artifact {dst.name}")
        return
    stage = dst.with_name(f".{dst.name}.{os.getpid()}.partial")
    with stage.open("xb") as target, src.open("rb") as stream:
        shutil.copyfileobj(stream,target)
    if sha(stage) != (expected or sha(src)):
        raise ValueError(f"Return copy differs {dst.name}")
    stage.rename(dst)


def relay(base, export):
    marker = (base/ROUTE).read_text().strip()
    if not re.fullmatch("[0-9a-f]{64}",marker):
        raise ValueError("Unexpected route tag")
    receipt = f"Return_WIN.{STAMP}.sha256"
    while True:
        try:
            dest = find_route(marker)
            if dest is not None:
                ack = dest/f"Online_WIN.{STAMP}.txt"
                if not ack.exists():
                    with ack.open("x") as stream:
                        stream.write("Verified local WIN route tag.\n")
                if (export/receipt).is_file():
                    data = (export/receipt).read_text()
                    match = re.fullmatch(r"([0-9a-f]{64})  (Return_WIN\.[0-9]{12}\.zip)\n",data)
                    if not match:
                        raise ValueError("Invalid return receipt")
                    digest, name = match.groups()
                    if sha(export/name) != digest:
                        raise ValueError("Wrong local return digest")
                    publish(export/name,dest/name,digest)
                    publish(export/receipt,dest/receipt)
                    print("Verified private WIN delivery",flush=True)
                    return
        except (OSError, subprocess.SubprocessError) as e:
            print(f"Return transport will retry: {e.__class__.__name__}",flush=True)
        time.sleep(60)


if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("base",type=Path)
    p.add_argument("export",type=Path)
    a=p.parse_args()
    relay(a.base,a.export)
