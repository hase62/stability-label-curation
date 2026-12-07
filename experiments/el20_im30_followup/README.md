# Distributed EL20→IM30 follow-up

The frozen contract contains 39 arm and seed keys. The signed-off routing in [OWNERSHIP.tsv](OWNERSHIP.tsv) assigns 9 to COORD_WSL2 and 15 each to WIN_WSL2 and SSH_LINUX. The three existing baseline A fits are reference conditions outside this queue.

[The frozen contract](FROZEN_CONTRACT.json) defines the interventions, lifecycle, cohort restrictions and comparisons. `frozen/` and `native_src/` record the source used for training and inference. `FROZEN_SOURCE_SHA256.json` identifies the byte-level inputs and transitive scientific source checked by the original run seal. [requirements.lock](requirements.lock) and [WHEEL_SOURCES.json](WHEEL_SOURCES.json) pin the Python dependencies. Runnable private host payloads also carry a runtime lock and the approved assignment and input manifests.

The host payload start command is `bash ./start.sh`. It verifies bundled artifacts, installs the pinned dependencies offline and routes assigned work to matching idle GPUs. `orchestration/verify_payload_inputs.py` checks the scoped payload with the native CPU loaders. The main trainer and scorer entry points are `frozen/train_main.py --arm ARM --seed SEED` and `frozen/infer_main.py --arm ARM --seed SEED`. They consume a sealed per-key run layout assembled by `orchestration/worker_key.py`. Interrupted fits are held for review when an authenticated complete fit is unavailable.

`orchestration/distributed_metrics.py` computes point estimates and per-draw AP/AUROC using shared component samples. `orchestration/merge_draws.py RETURNS FROZEN_CONTRACT.json OWNERSHIP.tsv OUTPUT.csv` verifies all keys, ownership and draw identity before computing seed-paired intervals. The frozen individual-score implementation is in `frozen/evaluate_followup.py`.

The origin-host scripts `orchestration/collect_three.py` and `orchestration/integrate_three.py` verify the worker return manifests against the assigned result branches and then run the original fixed-cohort analysis and the independent per-draw reconciliation.

See the repository's [versioned data-source list](../../configs/hla_reproduction/sources.json) and the main [reproduction guide](../../README.md) for upstream acquisition and existing baseline reconstruction. The follow-up additionally needs the sealed matched sampler receipts, hard-filter identity lists, Teacher rank inputs and the Measured Tm inputs and EL20 parent checkpoints for its assigned keys. Their exact versions are recorded by the private per-key input manifests. Observation-level data, predictions, weights and portable worker bundles are retained separately with the research data. This source publication records the dispatch contract. Final results require completed fits and verified returned artifacts.

The [input restoration notes](DATA_RESTORATION.md) track the versioned upstream material and the sealed derived inputs needed for exact reproduction.
