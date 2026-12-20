# Expanded BigMHC EL20 → IM30 benchmark

This is the 21-fit full-el-im-20261220-v1 experiment. The design crosses A, selective
low-stability EL-positive removal H and matched random removals R1–R5 with seeds 42, 123 and 456.
The ordered device queues are in [plan.json](plan.json). See the [input lock](inputs.lock.json)
for input, initial-model, bootstrap and derived-file authentication.

## Inputs and environment

Obtain the pinned BigMHC v4 archive, DTU Stab file, IMPROVE files and the four pinned BigMHC source
modules plus allele encodings from [the source catalog](../../configs/hla_reproduction/sources.json).
Use the documented locations under project DATA and verify the recorded hashes.
The existing acquire command in scripts/hla_reproduction/run.py resolves direct catalog URLs.
BigMHC is subject to the upstream Academic License. Each host obtains authorized bytes locally.

Use CPython 3.13.5 with the wheel versions in [requirements.lock](../el20_im30_followup/requirements.lock)
and CUDA 13.0. For historical input reconstruction supply a CPU interpreter with
[the teacher lock](../../configs/hla_reproduction/requirements-teacher.txt).
The reporting interpreter requires NumPy and Matplotlib. Use a separate interpreter if needed.
The assessment cohorts and split membership are reproduced from their pinned source releases.
An authenticated historical input cache under project DATA can save time. All 21 models start
from seeded fresh initializations.

## Run the fixed implementation

Keep earlier working trees and experimental runs in place. Read the launch marker from public
main, then use its implementation commit. On the appropriate machine:

```bash
role=Z790                              # Z690-1 on the two-GPU machine
wd="$HOME/codex/runs/stability-label-curation/full-el-im-20261220-v1"
repo="$HOME/codex/repos/stability-label-curation"
experiment=experiments/full_el_im_20261220
mkdir -p "$wd"
git -C "$repo" fetch origin main
git -C "$repo" show "origin/main:$experiment/launch.json" > "$wd/launch.json"
implementation=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["implementation_commit"])' "$wd/launch.json")
git -C "$repo" worktree add --detach "$wd/source" "$implementation"
export PYTHONDONTWRITEBYTECODE=1 CUBLAS_WORKSPACE_CONFIG=:4096:8
python_gpu=/path/to/verified/gpu/venv/bin/python
python_teacher=/path/to/verified/teacher/venv/bin/python
python_plot=/path/to/verified/plot/venv/bin/python
cmd=("$python_gpu" "$wd/source/$experiment/run.py")
"${cmd[@]}" prepare --role "$role" --run "$wd" --teacher-python "$python_teacher"
"${cmd[@]}" verify --role "$role" --run "$wd"
CUDA_VISIBLE_DEVICES=0 "${cmd[@]}" smoke --role "$role" --run "$wd"
"${cmd[@]}" start --role "$role" --run "$wd" --plot-python "$python_plot"
"${cmd[@]}" status --role "$role" --run "$wd"
```

Start and resume launch at most one manager per GPU UUID and one local result publisher/collector.
The managers run detached from the launching shell. A machine-specific logon task may call
resume using the same frozen checkout, Python and arguments. Training writes an authenticated
model, optimizer, RNG and sampler-order generation at each completed epoch. Resume restores the
last authenticated boundary. A nontransient failure is recorded and the lane advances to the next
locally assigned key. Retain the failure evidence during diagnosis. A completed fit is reused for
inference retries. Completed predictions are reused for assessment or publication retries.
Collect handles an immediate pass when the collector is available. Z790's finalize uses the
complete validated public input set.

## Evaluation and publication

Training uses the pinned native length-grouped sampler and FP32 optimization. Rows within Hamming
distance two of fixed IMPROVE peptides or exactly matching frozen Neo are excluded on the training
side. Assessment uses the previous frozen 9-mer cohorts in their original order. Model weights and
row-level data stay in private project storage. Public packets carry point estimates, aligned
component-bootstrap draw metrics and aggregate authentication receipts. Three seed contrasts
are paired by seed and calculated before pooling. The random-arm reference is the mean of five
metric estimates. The shared percentile intervals condition on the fitted models and fixed masks.

The results/z790 and results/z690_1 directories on public main receive authenticated packets.
The integrated directory receives released numeric tables and figure sources after all 21 fits
and 84 cohort-by-endpoint evaluations pass. Windows Known Downloads receives progress updates,
the machine ZIP when the local fits finish, and the integrated ZIP on Z790.
