"""Fetch only the content allowed from the two public worker result branches."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess

from capture_runtime import dump, read_json, sha

PUBLIC = "https://github.com/hase62/stability-label-curation.git"
ROLES = {"WIN": "WIN_WSL2", "SSH": "SSH_LINUX"}
BATCH = "202612062305"
FIT_FILES = ("metrics.json", "draw_metrics.npz")


def expected_files(prefix):
    return {f"{prefix}_{stage}_{cohort}.jsonl" for stage in ("EL20", "IM30")
            for cohort in ("IMPROVE", "Neo")}


def git(*args, cwd=None):
    return subprocess.run(["git", *map(str, args)], cwd=cwd, capture_output=True,
                          check=True, timeout=120).stdout


def remote_sha(url, ref):
    rows = git("ls-remote", url, ref).decode().splitlines()
    if not rows:
        return None
    if len(rows) != 1:
        raise ValueError(f"Expected one remote ref for {ref}")
    commit, name = rows[0].split()
    if name != ref or not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError(f"Unexpected remote ref for {ref}")
    return commit


def branch_checkout(root, role, owners, protocol, owner_sha, release_sha, url=PUBLIC, extras=None):
    ref = f"refs/heads/results/el20-im30-{role.lower()}"
    commit = remote_sha(url, ref)
    if commit is None:
        return None
    dest = root/role/commit
    if (dest/"FETCHED.json").is_file():
        return dest
    if dest.exists():
        raise ValueError("Previous result directory was not certified")

    repo = root/f"objects-{role.lower()}"
    repo.mkdir(parents=True, exist_ok=True)
    if not (repo/"HEAD").is_file():
        git("init", "--bare", cwd=repo)
    git("fetch", "--no-tags", "--depth", "1", url, ref, cwd=repo)
    if git("rev-parse", "FETCH_HEAD", cwd=repo).decode().strip() != commit:
        return None

    prefix = f"worker_results/{role.lower()}"
    available = set(git("ls-tree", "-r", "--name-only", commit, prefix, cwd=repo).decode().splitlines())

    def item(name):
        full = f"{prefix}/{name}"
        if full not in available:
            raise ValueError(f"Missing {name} in {role} at {commit}")
        raw = git("show", f"{commit}:{full}", cwd=repo)
        limit = 3_000_000 if name.endswith(".npz") else 2_000_000
        if len(raw) > limit:
            raise ValueError(f"Result artifact is unexpectedly large: {name}")
        return raw

    manifests = {}
    for sub, allowed in (("",owners),("extra6/",set(extras["keys"]) if extras else set())):
        name = sub + "RESULTS_MANIFEST.json"
        if f"{prefix}/{name}" not in available or not allowed:
            continue
        info = json.loads(item(name))
        fitrows = {f"{r['arm']}_{r['seed']}": r for r in info["results"]}
        if (info["machine"], info["batch"], info["owner_matrix_sha256"], info["protocol_sha256"],
                info["input_release_sha256"]) != (ROLES[role], BATCH, owner_sha, protocol, release_sha):
            raise ValueError(f"Result authorizations differ for {role}")
        if len(info["results"]) != len(fitrows) or not set(fitrows) <= allowed:
            raise ValueError(f"Unexpected or duplicate assignment keys for {role}")
        if sub and (info["authorization_sha256"] != extras["authorization_sha256"] or
                    any(r["input_sha256"] != extras["keys"][key] for key,r in fitrows.items())):
            raise ValueError("Unauthorized WIN supplemental input digest")
        manifests[sub] = (info,fitrows)
    if not manifests:
        raise ValueError(f"Missing result manifest in {role} at {commit}")

    import tempfile
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".incoming-", dir=dest.parent) as t:
        staging = Path(t)/"results"
        staging.mkdir(mode=0o700)
        checked = {}
        faults = {}
        for sub,(info,fitrows) in manifests.items():
            for key, result in fitrows.items():
                if result["status"] != "COMPLETE":
                    continue
                try:
                    inputs = {n:item(f"{sub}fits/{key}/{n}") for n in FIT_FILES}
                    metadata = json.loads(inputs["metrics.json"])
                    if (metadata["arm"], metadata["seed"]) != (result["arm"], result["seed"]):
                        raise ValueError(f"Result artifact belongs to a different key: {key}")
                    import hashlib
                    if metadata["draws_artifact_sha256"] != hashlib.sha256(inputs["draw_metrics.npz"]).hexdigest():
                        raise ValueError(f"Unverified metric draws for {key}")
                    if sub:
                        expected = {n:(result["score_hashes"][n]) for n in expected_files(key)}
                        for row in metadata["rows"]:
                            n=f"{key}_{row['stage']}_{row['cohort']}.jsonl"
                            if row["saved_score_sha256"] != expected[n]:
                                raise ValueError(f"Prediction hash conflict: {key}")
                    out = staging/"fits"/key
                    out.mkdir(parents=True)
                    for name, content in inputs.items():
                        path = out/name
                        path.write_bytes(content)
                        checked[f"fits/{key}/{name}"] = {"sha256": sha(path), "bytes": path.stat().st_size}
                except (ValueError, KeyError) as exc:
                    faults[key] = str(exc)
        for name in ("LOCAL_ARTIFACT_INVENTORY.json", "LEARNING_CURVES.csv"):
            if f"{prefix}/{name}" in available:
                (staging/name).write_bytes(item(name))
                checked[name] = {"sha256": sha(staging/name), "bytes": (staging/name).stat().st_size}
        dump(staging/"FETCHED.json", dict(commit=commit, ref=ref, manifests={k or "base":v[0] for k,v in manifests.items()},
                                           artifacts=checked, rejected=faults))
        if remote_sha(url, ref) != commit:
            return None
        staging.rename(dest)
    return dest
