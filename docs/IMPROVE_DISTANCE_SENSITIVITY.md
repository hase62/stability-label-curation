# IMPROVE Hamming-distance sensitivity (Table S13)

[Source data](../manuscript/source_data/IMPROVE_DISTANCE_THRESHOLD_S13.csv) give the observation counts, three-seed point estimates and conditional intervals for the post hoc analysis. They cover three populations (minimum Hamming distance 3, 2 or 1), the two newly eligible distance bands, and the three paired threshold comparisons. The contrast is two-sided weighting minus within-HLA shuffling at IM30. Unweighted model AP and AUROC are shown for the same observations.

The three nested populations contain 7,788 (227 positive), 9,303 (266 positive) and 10,467 (304 positive) observations. The IMPROVE row eligibility rules and exact-peptide exclusion against the published BigMHC IM test split were fixed. The minimum distance was computed across EL fitting, EL validation, IM fitting, the IM epoch-selection subset, and the earlier IM development subset. The distance ≥3 rows and their saved component assignments were carried forward. The analysis reused saved scores for distance ≥3 and scored only the distance-two and distance-one additions with the nine existing IM30 checkpoints (A, W_two and W_two_perm, seeds 42, 123 and 456).

## Check against saved scores on CPU

Use the [CPU environment](../configs/hla_reproduction/requirements-cpu.txt) and the authenticated, label-joined IMPROVE ≥1 evaluation export from the original sensitivity run, or an authorized minimal recheck export. The repository supplies the aggregate CSV and reanalysis code. The row-level input must be obtained separately if it has not been cleared and deposited for redistribution. The source datasets and upstream licensing conditions are listed in the [source manifest](../configs/hla_reproduction/sources.json). The earlier Table 2 release covers only the original cohort and cannot supply scores for the distance-one or distance-two additions.

From the repository root:

```sh
PYTHONPATH=src python3 scripts/hla_reproduction/recheck_improve_distances.py /path/to/ge1_joined.jsonl
```

The original JSONL input contains one record per observation in frozen source order. The code needs `source_id`, `label`, `minimum_fitting_selection_distance`, `peptide`, `study_DOI`, `patient`, `patient_peptide_component` (for distance ≥3), and `scores` (nine binary64 probabilities keyed by arm and seed, for example `A_42` and `W_two_perm_456`). An authorized export may instead use the same labels, distances, scores, and sorted component codes under `component_ge1`, `component_ge2`, and `component_ge3`. Each code is needed on rows eligible at its own threshold. The optional `--export-private-check-input /path/to/check.jsonl.gz` writes this minimal file locally after numerical verification. It omits original row identifiers, sequences, alleles, study identifiers and patient identifiers. Labels, distance bands, and group membership still require redistribution review.

## Component resampling

The distance ≥3 cohort retains the archived components. Components at ≥2 and ≥1 link observations with a shared peptide or a shared patient within a study and take the transitive closure. Preserve the evaluation row order and the component ordering because they determine which components receive the draws from the fixed generator. For each threshold pair, the bootstrap draws the larger cohort's components with replacement and uses the same observation multiplicities for its nested subset. The distance-two-only interval uses the components from the ≥2 population restricted to the distance-two rows and resamples the represented components. The distance-one-only analysis was descriptive. Each bootstrap uses 10,000 attempts with Python `Random(262742)`. Replicates lacking either outcome class in a required cohort are omitted. The reported intervals are unadjusted percentile intervals conditional on the fitted models and their fixed shuffle assignments.

The checker verifies the census, seed estimates, contrasts and published interval endpoints against the source CSV at an absolute tolerance of `1e-10`. Model fitting and new inference are unnecessary when those saved scores are available.
