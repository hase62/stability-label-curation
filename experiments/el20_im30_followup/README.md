# EL20→IM30 follow-up experiments

The follow-up evaluates high-rank upweighting, low-rank deletion, auxiliary rank prediction, and transfer from measured thermal stability against matched controls. The [frozen contract](FROZEN_CONTRACT.json) defines the 39 arm–seed combinations, training stages, candidate populations, and contrasts. The three original unit-weight fits serve as reference conditions.

## Study inputs and execution

Use [el20-im30-all-interventions-v1.0.0](https://github.com/hase62/stability-label-curation/tree/el20-im30-all-interventions-v1.0.0) for the frozen follow-up code and results. The [input restoration notes](DATA_RESTORATION.md) specify acquisition and access conditions, including the derived inputs and EL20 parent checkpoints needed for exact refitting. The [versioned source manifest](../../configs/hla_reproduction/sources.json) lists upstream datasets and software.

The scientific implementation is in `frozen/` and `native_src/`. [FROZEN_SOURCE_SHA256.json](FROZEN_SOURCE_SHA256.json) records the frozen source hashes, and [requirements.lock](requirements.lock) pins the Python dependencies. The per-arm training and scoring entry points are `frozen/train_main.py --arm ARM --seed SEED` and `frozen/infer_main.py --arm ARM --seed SEED`. They consume the sealed per-key run layout. For metric computation and component resampling, see [frozen/evaluate_followup.py](frozen/evaluate_followup.py).

When multiple completed fits existed for a given arm and seed, a fixed verification and selection rule determined which fit contributed to the aggregate. Selection was independent of performance.

## Manuscript source data

The [results guide](results/README.md) maps manuscript figures and tables to the numerical source files and documents the interpretation of the stages and units. See the [study overview](../../README.md) for the source data and code of the original weighting experiments.
