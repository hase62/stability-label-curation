"""Shared paths, deterministic manifests and immutable experiment checks."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import csv
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "src"))
from stability_label_curation.paths import resolve_paths

PLAN = json.loads((HERE / "plan.json").read_text())
EXPERIMENT = PLAN["experiment"]
ARMS = ("A", "H", "R1", "R2", "R3", "R4", "R5")
SEEDS = (42, 123, 456)
KEYS = {f"{arm}_{seed}" for arm in ARMS for seed in SEEDS}
FIT_KEYS = KEYS - set(PLAN["legacy_a"])
GATE_PASS = {"PASS", "PASS_WITH_EXTRAPOLATION"}
H123_GATE = "EXPLORATORY_RELEASE_H123_ONLY"
H123_SCOPE = {"host":"Z790","fits":["H_123"],"transfer_allowed":False}
COHORTS = {"IMPROVE": (7788, 227, 38, "patient_peptide_component"),
           "Neo": (267, 57, 265, "cluster_id")}
ROLES = {"Z790": "z790", "Z690-1": "z690_1"}
JST = timezone(timedelta(hours=9))
UPSTREAM = "199e890fa69a63646730bcecea0a520e08ca4f02"
EXPECTED = REPO / "configs/hla_reproduction/expected.json"


def roots():
    common = Path(git("rev-parse","--path-format=absolute","--git-common-dir"))
    return resolve_paths(repository_root=common.parent if common.name==".git" else REPO)


def sha(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def need(ok, explanation):
    if not ok:
        raise ValueError(explanation)


def text(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
        temp.write(value)
        temp.flush()
        os.fsync(temp.fileno())
    Path(temp.name).replace(path)


def put(path, value):
    text(path, json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n")


def rows(path):
    with Path(path).open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def table(path, values, fields=None):
    from io import StringIO
    out = StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=fields or list(values[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(values)
    text(path, out.getvalue())


def git(*args, cwd=REPO):
    return subprocess.check_output(["git", "-C", str(cwd), *map(str,args)], text=True).strip()


def stamp():
    return datetime.now(JST).isoformat(timespec="seconds")


def assigned(role):
    return [key for lane in PLAN["roles"][role] for key in lane]


def validate_plan():
    keys = []
    need(set(PLAN["roles"]) == set(ROLES), "Wrong roles")
    for role, queue in PLAN["roles"].items():
        need(len(queue) == (1 if role == "Z790" else 2), "Wrong physical GPU count")
        for lane in queue:
            need(len(lane) == 6 and {k.split("_")[0] for k in lane} == set(ARMS[1:]) and all(lane.count(k)==1 for k in lane), "Wrong lane assignment")
            need(all(sum(k.endswith(f"_{s}") for k in lane)==2 for s in SEEDS), "Unbalanced lane seeds")
            keys.extend(lane)
    need(len(keys) == len(set(keys)) == 18 and set(keys) == FIT_KEYS, "Wrong experimental roster")


def vendor(data):
    catalog = read(REPO/"configs/hla_reproduction/official_bigmhc_files.json")
    expected = {p["path"]:p["sha256"] for p in catalog["files"]}
    bases = (data/"bigmhc_source"/UPSTREAM,data/"hla_reproduction/bigmhc"/UPSTREAM)
    base = next((p for p in bases if (p/"src/bigmhc.py").is_file()),bases[0])
    result = {}
    for name in ("bigmhc","dataset","encseq","mhcuid"):
        key = f"src/{name}.py"
        result["source_"+name] = base/key
        need(sha(base/key)==expected[key], f"Upstream digest mismatch {name}")
    p = data/"bigmhc_v4/pseudoseqs.csv"
    result["reference"] = p if p.is_file() else base/"data/pseudoseqs.csv"
    need(sha(result["reference"])==expected["data/pseudoseqs.csv"], "Unverified receptor vectors")
    return result


def downloads(override=None):
    if override:
        return Path(override).resolve()
    p = subprocess.check_output(["powershell.exe","-NoProfile","-NonInteractive","-Command",
        '(New-Object -ComObject Shell.Application).Namespace("shell:Downloads").Self.Path'], text=True).strip()
    return Path(subprocess.check_output(["wslpath","-u",p],text=True).strip())


@contextmanager
def exclusive(path):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def checkpoint_storage():
    return {"recent": 2, "endpoints": PLAN["epochs"], "retain_all_receipts": True}


def execution_gate(status):
    if status.get("status") in GATE_PASS:
        return
    mode = status.get("status")
    if mode == H123_GATE:
        need(status.get("execution_scope") == H123_SCOPE
             and status.get("local_amendment_sha256") == sha(HERE/"Z790_H123_ONLY.md"),
             "The local exploratory authorization is limited to H/123 on Z790")
    need(mode in {"EXPLORATORY_RELEASE", H123_GATE}
         and status.get("measured_gate") == "FAIL"
         and status.get("engineering_pass") is True
         and status.get("scope") == EXPERIMENT
         and status.get("amendment_sha256") == sha(HERE/"EXPLORATORY_RELEASE.md")
         and status.get("checkpoint_storage") == checkpoint_storage()
         and all(isinstance(status.get(k), str) and len(status[k]) == 64
                 and all(c in "0123456789abcdef" for c in status[k])
                 for k in ("measured_gate_sha256", "validation_zip_sha256")),
         "No authenticated measured pass or separate exploratory execution authorization")


def launch(lockroot):
    where = lockroot/"launch.json"
    if not where.is_file():
        where = HERE/"launch.json"
    need(where.is_file(), "No verified launch handoff. Check the execution authorization before starting.")
    launch = read(where)
    need(launch["experiment"]==EXPERIMENT and launch["status"]=="FROZEN", "No frozen launch")
    need(launch["plan_sha256"]==sha(HERE/"plan.json"), "Plan differs")
    need(launch["inputs_lock_sha256"]==sha(lockroot/"inputs.lock.json"), "Input lock differs")
    for name,h in launch["files"].items():
        path = HERE/name
        need(path.is_relative_to(HERE) and ".." not in Path(name).parts and sha(path)==h, f"Code differs: {name}")
    need(git("rev-parse","HEAD")==launch["implementation_commit"], "Execute from the fixed implementation snapshot")
    need(not git("status","--porcelain","--untracked-files=no"), "Fixed checkout contains tracked modifications")
    gate = lockroot/"GATE_STATUS.json"
    need(launch["gate_sha256"]==sha(gate), "Execution authorization digest differs")
    status = read(gate)
    execution_gate(status)
    need(launch["implementation_commit"]==status["implementation_commit"], "Gate belongs to another implementation")
    measured = lockroot/"private/GATE_REPORT.json"
    if status["status"] in {"EXPLORATORY_RELEASE", H123_GATE} and measured.is_file():
        need(sha(measured)==status["measured_gate_sha256"] and read(measured)["status"]=="FAIL",
             "Local preregistered measured gate differs")
    need(read(lockroot/"inputs.lock.json")["legacy_lock_sha256"]==PLAN["old_lock_sha256"],"Wrong parent")
    return launch
