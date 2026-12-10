# Three-host aggregate results

AP and AUROC contrasts pair seeds and use 10,000 common component draws.
The intervals are conditional on these trained fits and the frozen evaluation cohorts.

- `MATCHED_METRICS_BY_SEED.csv` contains the point estimates.
- `PAIRED_BOOTSTRAP.csv` contains the paired mean contrasts and intervals.
- `FOREST_AP_SOURCE.csv` is the figure source.
- `VERIFIED_BRANCH_INPUTS.json` pins both result branches and their metric artifact hashes.

Row-level scores, checkpoints and local author archives remain in the originating machines.
