#!/usr/bin/env bash
set -euo pipefail
umask 077
base=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cd "$base"
sha256sum -c --status PAYLOAD_SHA256SUMS.txt
machine=$(python3 -c 'import json;print(json.load(open("study.json"))["machine"])')
batch=202612062305
[[ "$machine" == WIN_WSL2 || "$machine" == SSH_LINUX ]]
root="$HOME/codex/runs/stability-label-curation/el20-im30-replication-$batch-$machine"
envdir="$HOME/codex/data/stability-label-curation/el20-im30-replication-$batch/runtime"
commit=$(python3 -c 'import json;print(json.load(open("study.json"))["orchestration_commit"])')
repo="$HOME/codex/repos/stability-label-curation-multihost-$commit"
mkdir -p "$root/receipts" "$root/attempts" "$HOME/codex/repos"
exec 7>"$root/start.lock"
flock 7
if [[ ! -f "$repo/VERIFIED_SOURCE_COMMIT" ]]; then
    [[ ! -e "$repo" ]] || { echo "Incomplete isolated code path $repo"; exit 1; }
    mkdir "$repo"
    tar --no-same-owner --no-same-permissions -xf "$base/assets/code-snapshot.tar" -C "$repo"
    printf '%s\n' "$commit" > "$repo/VERIFIED_SOURCE_COMMIT"
fi
[[ $(cat "$repo/VERIFIED_SOURCE_COMMIT") == "$commit" ]]
py=$(bash "$base/install_environment.sh" "$envdir")
if [[ "${1:-}" == --environment-only ]]; then exit 0; fi
if ! flock -n "$root/supervisor.lock" true; then
    echo "Already active: $root"
    exit 0
fi
if [[ -f "$root/SUPERVISOR.json" ]] && python3 -B - "$root" <<'PY'
import json,os,sys
from pathlib import Path
r=Path(sys.argv[1]); d=json.loads((r/"SUPERVISOR.json").read_text())
p=Path("/proc")/str(d["pid"])/"cmdline"
a=p.read_bytes().split(b"\0") if p.is_file() else []
raise SystemExit(0 if os.fsencode(r) in a and any(x.endswith(b"/host_supervisor.py") for x in a) else 1)
PY
then
    echo "Existing supervisor: $root"
    exit 0
fi
if [[ "$machine" == WIN_WSL2 ]]; then
    setsid flock -n "$root/return-relay.lock" "$py" -B -u "$base/code/return_relay.py" "$base" "$root/export" </dev/null >>"$root/return-relay.log" 2>&1 7>&- &
fi
pidlog="$root/supervisor.$(date -u +%Y%m%dT%H%M%SZ).log"
setsid bash -c 'set -e; py=$1; base=$2; root=$3; repo=$4;
    "$py" -B -u "$base/code/host_supervisor.py" "$base" "$root" "$repo" "$py" &&
    bash "$base/publish_worker_results.sh" "$base" "$root"' bash "$py" "$base" "$root" "$repo" </dev/null >"$pidlog" 2>&1 7>&- &
pid=$!
printf '%s\n' "$pid" > "$root/dispatch.pid"
for ((i=0; i<45; i++)); do
    if ! kill -0 "$pid" 2>/dev/null; then
        tail -25 "$pidlog" >&2
        exit 1
    fi
    if find "$root/attempts" -name live_train.log -exec grep -m1 -E 'EPOCH_COMPLETE|TM_PASS_COMPLETE' {} \; | head -1 | grep -q .; then
        printf 'Training progress observed. %s\n' "$root"
        exit 0
    fi
    sleep 2
done
printf 'Supervisor launched; awaiting an idle GPU or the first verified batch. %s\n' "$pidlog"
