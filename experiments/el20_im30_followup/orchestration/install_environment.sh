#!/usr/bin/env bash
set -euo pipefail
umask 077
base=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
envdir=${1:?Specify the isolated environment directory}
mkdir -p -- "$envdir"
exec 8>"$envdir/install.lock"
flock 8
pyroot="$envdir/python/cpython-3.13.5-linux-x86_64-gnu/bin/python3.13"
py="$envdir/venv/bin/python"
if [[ ! -f "$envdir/verified" ]]; then
    if [[ -e "$envdir/venv" || -e "$envdir/python" ]]; then
        printf 'Preserved incomplete environment at %s\n' "$envdir" >&2
        exit 1
    fi
    mkdir "$envdir/python" "$envdir/tools"
    tar --no-same-owner -xf "$base/assets/python-runtime.tar" -C "$envdir/python"
    tar --no-same-owner -xzf "$base/assets/uv-x86_64-unknown-linux-gnu.tar.gz" -C "$envdir/tools"
    uv="$envdir/tools/uv-x86_64-unknown-linux-gnu/uv"
    "$uv" venv --offline --python "$pyroot" "$envdir/venv"
    "$uv" pip sync --offline --no-cache --no-index --no-config --require-hashes \
        --python "$py" --find-links "$base/assets/wheels" "$base/requirements.lock" >&2
fi
CUDA_VISIBLE_DEVICES='' OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 "$py" -B - "$base/RUNTIME_LOCK.json" >&2 <<'PY'
import hashlib,importlib.metadata as md,json,platform,sys,torch
v=json.load(open(sys.argv[1]))
with open(sys._base_executable,"rb") as f:
 assert hashlib.file_digest(f,"sha256").hexdigest()==v["python_executable_sha256"]
assert platform.python_version()==v["python"]
assert str(torch.__version__)==v["torch"] and torch.version.cuda==v["cuda"] and torch.backends.cudnn.version()==v["cudnn"]
assert {d.metadata["Name"]:d.version for d in md.distributions()}=={k:x["version"] for k,x in v["packages"].items()}
assert not torch.cuda.is_available()
print("OFFLINE_RUNTIME_VERIFIED")
PY
if [[ ! -e "$envdir/verified" ]]; then sha256sum "$base/RUNTIME_LOCK.json" > "$envdir/verified"; fi
printf '%s\n' "$py"
