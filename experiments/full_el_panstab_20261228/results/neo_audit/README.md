# Neo and IMPROVE cohort audit

This independent, CPU-only audit uses the archived evaluation cohorts and
finished saved predictions. It neither changes the PanStab study nor
redefines a cohort. [Japanese report](REPORT_JA.md).

## Read the tables

| File | Contents |
|---|---|
| NEO_LABEL_AUDIT.csv | Aggregate source-locator, label and historical selection checks |
| NEO_PROVENANCE_COVERAGE.csv | Authenticated previous crosswalk coverage and unresolved provenance |
| COHORT_DISTRIBUTION.csv | Class, length, locus and exact-HLA counts, with training-support strata |
| RESIDUE_DISTRIBUTION.csv | Marginal and per-position residue frequencies in HLA groups |
| SEQUENCE_SHIFT.csv | HLA mix, peptide length and sequence divergence |
| PEPTIDE_FEATURES.csv | Descriptive summaries for simple sequence features |
| BINDING_SCORE_DISTRIBUTION.csv | Quantiles of already released binding-related scores, plus feature coverage |
| HLA_STRATIFIED_AUROC.csv | Per-allele counts, AP and AUROC |
| HLA_PAIR_AUROC_DECOMPOSITION.csv | Pooled, within-HLA, between-HLA, and macro-HLA discrimination |
| OFFICIAL_NEO_SUBSET_METRICS.csv | Metrics of the stored publisher columns on 937, 281 and 267 rows |
| PREDICTION_INVENTORY.csv | Availability and SHA-256 checks for each requested vector |
| MANIFEST.json | Input identities, locked revisions, sources, environment and QA |

The HLA decomposition allocates each positive–negative pair to an exact-HLA
match or mismatch and credits a tied score with one half. Pooled AUROC equals
the pair-count-weighted within/between average. The macro average gives every
allele containing both classes equal weight. HLA cells without both classes
have undefined AUROC and stay blank. AP is the non-interpolated,
score-threshold version. AP is undefined without positives. No interval or
test is inferred from the number of pairs. Three-seed means require all three
vectors within a condition. Raw AP should be interpreted against each
cohort's own positive prevalence.

Training support is an exact allele count in the matching training scope.
The fixed low-support cutoff is 1–9 observations. Positive-support bins are
0, 1–4 and 5+. The 9-mer analysis holds sequence length fixed. Jensen–Shannon
divergence uses base-2 logs and is reported in bits, without taking the square
root. The conditional 9-mer summaries average within-allele divergence using
the evaluation row counts. Both populations must have at least ten rows for
the allele. This also limits the risk of reproducing an individual sequence
from the public residue profiles. Within exported residue groups, omitted
amino-acid rows have zero frequency. Allele/length composition and
same-allele sequence divergence are separate summaries. The latter is
descriptive and sensitive to finite sample size.

Publisher scores use higher raw scores and lower published percentile
ranks. The direction follows predictor definitions and column types, without
optimizing against labels. TransPHLA uses the paper's pre-softmax score. The
normalized MHCnuggets score is in the direction of stronger binding; the
release does not give the exact rescaling implementation. BigMHC EL, IM and
ELIM are distinct released outputs. These columns are distinct from the
separately saved current-checkpoint seven-model EL/IM ensemble.

## Reproduce

Use the project runs and data roots from this host. The audit uses Python
and NumPy, masks CUDA, and limits library thread counts before importing NumPy.
It opens no checkpoints and makes no predictions. The required files and
hashes are in the manifest. Archive and prediction files must be obtained
through their original access routes. The following command targets the new
audit run. Do not run it against the historical run paths.

```bash
nice -n 15 ionice -c3 python -B audit_neo.py \
  --runs "$PROJECT_RUNS" --data "$PROJECT_DATA" \
  --output "$PROJECT_RUNS/neo-cohort-audit-20270102/public" \
  --private "$PROJECT_RUNS/neo-cohort-audit-20270102/private" \
  --remote-snapshot fa6a7e188d8b0c915bfaff91cca4d1644a7d3322
```

The remote snapshot refers to the already retrieved read-only aggregate result
tree. Reproducing the full observed coverage also requires the historical
worktrees and Task 2.25 eligibility and provenance receipts. The public
directory contains no sequences, labels linked to rows, patient identifiers,
model scores linked to rows, or raw stability scores. Omit the optional
private output argument to skip local row-level checksums/results tables and
restricted aggregate stability output. The audit still applies all identity
and label verifications.

To draw the descriptive figure from the public CSV, run
`MPLBACKEND=Agg python -B plot_audit.py <aggregate-directory>` with Matplotlib.
