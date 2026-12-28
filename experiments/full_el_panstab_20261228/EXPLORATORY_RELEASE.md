# Exploratory execution amendment

This amendment was frozen before the first PanStab intervention fit. The
[original preregistration](PREREGISTRATION.md) and its measured FAIL remain in
force as the record of qualification. The independent A/B 9-mer measurement
criterion lacked observations and the available records could not establish
training-source independence. Engineering coverage and the matched exclusion
checks passed. The frozen review did not find a sufficiently supported reverse
direction or demonstrated major leakage. Unresolved predictor training ancestry
and limited evidence for specific alleles and lengths constrain interpretation.

The amendment authorizes the fixed 18 intervention fits and three historical A
comparators as an exploratory BigMHC experiment. Its private receipt binds the
original gate and validation archive, the fixed inputs, the two machine
assignments, and this document's digest. It does not alter the measured
thresholds, ranking, masks, optimizer, evaluation cohorts or component draws.

## Checkpoint storage

Keep the two most recent authenticated epoch checkpoints per fit across both
stages. Also keep EL20 and IM30 permanently. Write and verify the replacement
before pruning any older body. Preserve every epoch receipt and log. Each
retirement has a separate journal with the retired file digest and replacement
evidence. Restore only authenticated state, including the optimizer, sampler
order and CPU/CUDA RNGs, at an epoch boundary. A corrupt retained file requires
investigation before restarting. Prior runs are outside this policy.

## Evaluation

The same fixed component draws and three seeds are used for each metric.
Within a seed, average the five random-arm metrics, then average paired
differences across seeds. Individual H minus R contrasts are also computed.
Precision at 10 and 20 averages boundary ties, including repeated draws of a
row. A resample with fewer observations than the cutoff contributes no precision
estimate. Conditional percentile intervals use valid paired draws; no interval
is reported when required input draw values are unavailable. Historical A
precision draws must be recovered from authenticated frozen scores. They must
match the original precision point estimates and AP/AUROC draws.
