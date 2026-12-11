# Three-host aggregate results

AP and AUROC contrasts pair seeds and use 10,000 common component draws.
The intervals are conditional on these trained fits and the frozen evaluation cohorts.

- `MATCHED_METRICS_BY_SEED.csv` contains the point estimates.
- `PAIRED_BOOTSTRAP.csv` contains the paired mean contrasts and intervals.
- `FOREST_AP_SOURCE.csv` is the figure source.
- `VERIFIED_BRANCH_INPUTS.json` pins both result branches and their metric artifact hashes.

Row-level scores, checkpoints and local author archives remain in the originating machines.

## Manuscript figures and tables

For each item, select the AP rows in [PAIRED_BOOTSTRAP.csv](PAIRED_BOOTSTRAP.csv). Population codes combine cohort, subset and stage.

| Manuscript item | Source selection |
| --- | --- |
| Figure 3 and Table 3 | Full IMPROVE and Neo: UP-UP_perm, H-R_mean and AUX-AUX_perm. HLA-A*02:01 IMPROVE: T-P. Both stages. |
| Figure S11 | Full IMPROVE and Neo: H-A, R_mean-A and H-R_mean. Both stages. |
| Table S14 | Full IMPROVE and Neo: UP-A, H-A, R_mean-A and AUX-A. HLA-A*02:01 IMPROVE: T-A and T-D. Both stages. |
| Table S15 | Full IMPROVE and Neo: T-P, T-A and T-D. Both stages. |

Figure 3 and Figure S11 use AP percentage points. The CSV and tables use the original AP scale. For thermal arms, the pre-IM stage labeled EL20 in the CSV follows thermal transfer from the EL20 parent. [MATCHED_METRICS_BY_SEED.csv](MATCHED_METRICS_BY_SEED.csv) provides absolute metrics by seed. The aggregate forest plots in this directory display the broader set of comparisons.

## Execution provenance

The integrated release includes 39 distinct follow-up arm–seed keys and three existing reference fits. [The selected execution sources](SELECTED_EXECUTION_SOURCES.csv) identify the source of each key. [The verification manifest](VERIFIED_BRANCH_INPUTS.json) records the paths and hashes of the worker summaries. The WIN [worker snapshot](https://github.com/hase62/stability-label-curation/tree/6828191eb7312a13dbbeb3f5e9891bbaf8ac760f/worker_results/win) and SSH [worker snapshot](https://github.com/hase62/stability-label-curation/tree/155f6371c2420a4039cb1b1b742d13cf5df5ad13/worker_results/ssh) are fixed Git commits. The branch names in the verification manifest describe the original collection.
