"""Private ZIP validation and staging. No publication of masks or licensed material."""
from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tempfile
import zipfile

from inputs import SHARED, authenticate_prior, check_mask_members, install_shared, old_lock, positive_rows, verified_sampler
from protocol import ARMS, H123_GATE, HERE, PLAN, digest, execution_gate, git, launch, need, put, read, sha, stamp
from results import zip_report

MASK_NAME="PanStab_FullEL_Masks.202612281357.zip"
PACKETS_NAME="PanStab_FullEL_Z690-1_Packets.202612281357.zip"
MASK_MEMBERS={"GATE_STATUS.json","IMPLEMENTATION.json","plan.json","inputs.lock.json","masks.json",
    "mask_source_ids.json","mask_id_hashes.json","sampler.json","population_flow.json","mask_quota.json",
    "old_input_sha256.json","README_TRANSFER.md"}


def inspect_zip(path, destination, expected=None, limit=200_000_000):
    with zipfile.ZipFile(path) as archive:
        infos=archive.infolist()
        files={i.filename for i in infos}
        need(len(infos)==len(files) and len(infos)<1000 and sum(i.file_size for i in infos)<=limit,
             "ZIP membership, duplicate or size limit violation")
        for info in infos:
            p=PurePosixPath(info.filename)
            need(not p.is_absolute() and ".." not in p.parts and "\\" not in info.filename
                 and not info.is_dir() and not info.flag_bits&1 and
                 (info.external_attr>>16)&0o170000 in (0,0o100000),"Unsafe ZIP member")
        need("SHA256SUMS.txt" in files,"Missing included checksums")
        if expected is not None:
            need(files==expected|{"SHA256SUMS.txt"},"ZIP allowlist differs")
        rows=[line.split("  ",1) for line in archive.read("SHA256SUMS.txt").decode().splitlines()]
        checks={name:h for h,name in rows}
        need(len(rows)==len(checks) and set(checks)==files-{"SHA256SUMS.txt"},"Bad included checksum manifest")
        need(archive.testzip() is None,"ZIP CRC did not validate")
        for name,h in checks.items():
            data=archive.read(name)
            need(hashlib.sha256(data).hexdigest()==h,f"Member SHA-256 differs: {name}")
            path=destination/name
            path.parent.mkdir(parents=True,exist_ok=True)
            with path.open("xb") as f:
                f.write(data)
            need(sha(path)==h,"Re-extraction differs")
    return checks


def save_verified(folder, path, files, check=None):
    """Publish a complete verified ZIP by atomic rename within Known Downloads."""
    with tempfile.TemporaryDirectory(prefix=".panstab-zip-",dir=path.parent) as temp:
        partial=Path(temp)/path.name
        receipt=zip_report(folder,partial,files)
        with tempfile.TemporaryDirectory(prefix="zip-readback-",dir=folder.parent) as opened:
            members=inspect_zip(partial,Path(opened))
            need(set(members)=={str(f.relative_to(folder)) for f in files},"ZIP contains unexpected member")
            if check:
                check(Path(opened))
        need(not path.exists(),f"Refusing to overwrite finalized ZIP {path.name}")
        partial.rename(path)
    win=subprocess.check_output(["wslpath","-w",str(path)],text=True).strip()
    command='(Get-FileHash -LiteralPath '+("'"+win.replace("'","''")+"'")+' -Algorithm SHA256).Hash'
    windows_sha=subprocess.check_output(["powershell.exe","-NoProfile","-NonInteractive","-Command",command],
                                        text=True).strip().lower()
    need(windows_sha==receipt["sha256"]==sha(path),"Windows SHA-256 verification failed")
    return {**receipt,"path":win,"windows_sha256":windows_sha,"verified_at":stamp()}


def check_transfer(extracted, prepared, frozen):
    need(sha(extracted/"plan.json")==sha(HERE/"plan.json"),"Transferred plan changed")
    need(read(extracted/"old_input_sha256.json")==frozen["prepared"],"Legacy prepared inventory changed")
    lock=read(extracted/"inputs.lock.json")
    m=read(extracted/"IMPLEMENTATION.json")
    status=read(extracted/"GATE_STATUS.json")
    execution_gate(status)
    need(m["gate_sha256"]==sha(extracted/"GATE_STATUS.json") and
         m["implementation_commit"]==status["implementation_commit"]==git("rev-parse","HEAD"),
         "Transfer authorization or implementation differs")
    need(m["inputs_lock_sha256"]==sha(extracted/"inputs.lock.json") and m["plan_sha256"]==sha(extracted/"plan.json")
         and lock["legacy_lock_sha256"]==PLAN["old_lock_sha256"],"Transfer does not bind locked inputs")
    for name,h in m["files"].items():
        need(".." not in Path(name).parts and not Path(name).is_absolute() and sha(HERE/name)==h,
             "Transferred implementation differs")
    for n in ("environment","initial_state","sources","cohorts"):
        need(lock[n]==frozen[n],f"Transfer changed invariant {n}")
    for name in SHARED:
        need(sha(prepared/name)==lock["prepared"][name]==frozen["prepared"][name],f"Wrong same-host data {name}")
    for name in ("masks.json","mask_id_hashes.json","sampler.json","population_flow.json"):
        need(sha(extracted/name)==lock["prepared"][name],f"Wrong transferred file {name}")
    rows=positive_rows(prepared,frozen["sources"]["bigmhc_v4"])
    ids=read(extracted/"mask_source_ids.json")
    positions=read(extracted/"masks.json")
    check_mask_members(rows,ids,positions,replay=status["status"] not in {"EXPLORATORY_RELEASE", H123_GATE})
    need({a:digest(ids[a]) for a in ARMS}==lock["mask_ids"]==read(extracted/"mask_id_hashes.json"),
         "Mask IDs do not match the input lock")
    need(digest(verified_sampler(prepared,positions))==digest(read(extracted/"sampler.json")),"Sampler verification failed")
    return lock


def install_transfer(run, zip_path, prior, *, campaign=False):
    frozen=authenticate_prior(prior)
    install_shared(run,prior,frozen)
    with tempfile.TemporaryDirectory(prefix="handoff-",dir=run) as temp:
        extracted=Path(temp)
        extra = {"Z690-1_ASSIGNMENT.json","PUBLICATION_SCOPE.json"} if campaign else set()
        inspect_zip(zip_path,extracted,MASK_MEMBERS|extra)
        need(read(extracted/"GATE_STATUS.json")["status"] != H123_GATE, "Use the restricted Z790 launcher for this ZIP")
        lock=check_transfer(extracted,run/"prepared",frozen)
        if campaign:
            from campaign import H123_IMPLEMENTATION, H123, RECEIVER
            from protocol import EXPERIMENT, assigned
            m = read(extracted/"IMPLEMENTATION.json")
            status = read(extracted/"GATE_STATUS.json")
            need(status["status"]=="EXPLORATORY_RELEASE" and status["campaign_scope"]=="all_18"
                 and status["continuation_sha256"]==sha(HERE/"FULL_RELEASE.md")
                 and m["fit_implementations"]=={H123:H123_IMPLEMENTATION},"Incomplete continuation authorization")
            need(read(extracted/"Z690-1_ASSIGNMENT.json")=={
                 "host":RECEIVER,"keys":assigned(RECEIVER),"lanes":PLAN["roles"][RECEIVER],
                 "authorization":"EXPLORATORY_RELEASE","fits":12},"Receiver assignment differs from fixed plan")
            approval = read(extracted/"PUBLICATION_SCOPE.json")
            need(approval["experiment"]==EXPERIMENT and approval["implementation_commit"]==m["implementation_commit"]
                 and approval["scope"]=={"bigmhc_packets":True,"bigmhc_integrated":True,
                    "licensed_software_or_models":False,"masks_or_individual_rows":False,
                    "netmhcstabpan_benchmark":False} and approval.get("written_evidence_reference"),
                 "Unexpected publication scope")
            record = run/"private/PUBLICATION_APPROVAL.json"
            if not record.exists():
                put(record,approval)
            need(read(record)==approval,"Different publication scope already installed")
        for name in ("masks.json","mask_id_hashes.json","sampler.json","population_flow.json"):
            dest=run/"prepared"/name
            if not dest.exists():
                shutil.copyfile(extracted/name,dest)
            need(sha(dest)==lock["prepared"][name],f"Frozen prepared file exists with other bytes: {name}")
        for original,new in (("IMPLEMENTATION.json","launch.json"),("GATE_STATUS.json","GATE_STATUS.json"),
                             ("inputs.lock.json","inputs.lock.json")):
            dest=run/new
            if not dest.exists():
                shutil.copyfile(extracted/original,dest)
            need(sha(dest)==sha(extracted/original),f"Frozen handoff file already differs: {new}")
    launch(run)
    put(run/"preflight/prepared.json",{k:v for k,v in lock.items() if k not in {"initial_state","environment"}})
    return lock
