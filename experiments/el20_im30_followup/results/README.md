# Follow-up aggregate results

AP and AUROC contrasts pair seeds and use 10,000 common component draws.
The intervals are conditional on these trained fits and the frozen evaluation cohorts.

- `MATCHED_METRICS_BY_SEED.csv` contains the point estimates.
- `PAIRED_BOOTSTRAP.csv` contains the paired mean contrasts and intervals.
- `FOREST_AP_SOURCE.csv` is the figure source.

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

## Verification records

The aggregate uses 39 distinct follow-up arm–seed combinations and three reference fits. The [verification manifest](VERIFIED_BRANCH_INPUTS.json) records the source artifact hashes. The [execution provenance table](SELECTED_EXECUTION_SOURCES.csv) records the verified fit selected for each combination.
