#!/usr/bin/env bash
set -euo pipefail
umask 077
base=${1:?}
root=${2:?}
export PATH="$HOME/.local/bin:$PATH"
role=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["short"].lower())' "$base/study.json")
branch="results/el20-im30-$role"
[[ -f "$root/public_fragment/RESULTS_MANIFEST.json" ]]
if ! command -v gh >/dev/null || ! gh auth status --hostname github.com >/dev/null 2>&1; then
    printf 'Saved private return and public summaries. GitHub authentication unavailable.\n' >&2
    exit 1
fi
repo_url=https://github.com/hase62/stability-label-curation.git
dir="$root/public_result_checkout"
if [[ ! -e "$dir" ]]; then git clone --quiet --depth 1 --branch main "$repo_url" "$dir"; fi
cd "$dir"
if git ls-remote --exit-code --heads origin "$branch" >/dev/null; then
    git fetch --quiet origin "$branch"
    git switch -C "$branch" FETCH_HEAD
else
    git switch -C "$branch"
fi
target="worker_results/$role"
mkdir -p "$target/fits"
cp "$root/public_fragment/RESULTS_MANIFEST.json" "$target/"
for fit in "$root/public_fragment/fits/"*; do
    [[ -d "$fit" ]] || continue
    id=$(basename "$fit")
    [[ "$id" =~ ^[A-Za-z0-9_]+$ ]]
    mkdir -p "$target/fits/$id"
    cp "$fit/metrics.json" "$fit/draw_metrics.npz" "$target/fits/$id/"
done
git add -- "$target"
git diff --cached --check
if ! git diff --cached --quiet; then
    git -c user.name='EL20-IM30 worker' -c user.email='el20-im30-worker@users.noreply.github.com' commit -m "Record $role per-fit common-draw summaries"
fi
git -c credential.helper= -c 'credential.helper=!gh auth git-credential' push origin "HEAD:refs/heads/$branch"
