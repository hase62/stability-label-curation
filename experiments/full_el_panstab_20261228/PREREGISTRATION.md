# Measured stability gate and the full-length EL deletion follow-up

The immutable configuration is in [plan.json](plan.json). NetMHCstabpan 1.0 is the sole stability
predictor. The score is the displayed stability-only `Thalf(h)` in hours, with ascending source
row ID for tied scores. The independent reference is limited to verified quantitative kinetic
measurements on canonical human HLA-A/B/C. Assay and temperature are retained. The primary
comparison uses positive SPA measurements at 37 °C. One value per peptide, HLA, assay and
temperature is computed by the median of replicates. Same-peptide, single-substitution and
single-indel overlap with the public DTU stability corpus is excluded across alleles.
Absence of observable sequence overlap alone does not establish independent study provenance.

A/B 9-mer and A/B non-9-mer groups each require at least two evaluable strata with at least ten
unique observations per stratum, at least thirty observations combined, and equal-stratum
macro Spearman rho of at least 0.20. Apply the same criterion to HLA-C when it has adequate
coverage. Sparse HLA-C or 12–14-mer groups are reported as extrapolation. An adequately
populated secondary or length-specific group with macro rho at or below −0.20 supplies
evidence of an adverse direction. Missing coverage in either primary A/B group, unresolved
training-source independence, or a failed engineering gate stops training.

The official public DTU table contains measured data and is audited separately from the
extra artificial negatives described by the publication. Identities of augmentation sequences
are unknown unless a separately authenticated manifest attests to them. Public comparisons
use the historical EL/IM training data, frozen cohorts and shared draws. A is a read-only bridge
to the three prior Full EL runs. Native learning and metric kernels are unchanged.

Sources and acquisition

- [Official NetMHCstabpan downloads and terms](https://services.healthtech.dtu.dk/services/NetMHCstabpan-1.0/9-Downloads.php)
- [Official output format](https://services.healthtech.dtu.dk/services/NetMHCstabpan-1.0/3-Output_format.php)
- [Rasmussen et al., 2016](https://pubmed.ncbi.nlm.nih.gov/27402703/)
- [DTU publication supplements](https://services.healthtech.dtu.dk/suppl/immunology/NetMHCstabpan-1.0/)
- [IEDB](https://www.iedb.org/) and [fixed SPEARMINT measurement mirror](https://github.com/dhuvik/spearmint/tree/d548dee9b04dd0e3a9d7a50a593d2c030e31d2a5).
  The mirrored split names belong to SPEARMINT. No SPEARMINT model participates.
