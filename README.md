# Peptide–HLA stability and neoepitope immunogenicity

We tested whether stability-informed supervision during eluted-ligand training or transfer from measured thermal stability improved neoepitope immunogenicity ranking over matched controls.

## Study data and reproducibility

The current manuscript contains **Tables 1–3, Figures 1–4, Supplementary Tables S1–S15, and Supplementary Figures S1–S10**. Use the two fixed versions below to obtain the analysis inputs and source data corresponding to each part of the manuscript.

| Manuscript items | Fixed Git tag | Source data and analysis guide |
| --- | --- | --- |
| Tables 1–2 and S1–S13, Figures 1–2 and S1–S10 | [`el20-im30-v1.0.3`](https://github.com/hase62/stability-label-curation/tree/el20-im30-v1.0.3) | [Source-data index](https://github.com/hase62/stability-label-curation/blob/el20-im30-v1.0.3/manuscript/source_data/index.tsv) and [original execution guide](https://github.com/hase62/stability-label-curation/blob/el20-im30-v1.0.3/docs/HLA_EL20_IM30_REPRODUCTION.md) |
| Tables 3, S14, S15 and Figures 3–4 | [`el20-im30-all-interventions-v1.0.0`](https://github.com/hase62/stability-label-curation/tree/el20-im30-all-interventions-v1.0.0) | [Published metrics and figure data](https://github.com/hase62/stability-label-curation/tree/el20-im30-all-interventions-v1.0.0/experiments/el20_im30_followup/results), [figure-by-figure and table-by-table guide](experiments/el20_im30_followup/results/README.md), and [follow-up analysis workflow](experiments/el20_im30_followup/README.md) |

The follow-up uses the original unit-weight fits as references and evaluates additional stability-informed interventions under the same EL20→IM30 framework.

### Verify the reported results

- **Table 2.** The [CPU recheck release](https://github.com/hase62/stability-label-curation/releases/tag/hla-manuscript-recheck-v1) reconstructs the 20 mean paired AP contrasts and conditional intervals from saved scores and the specified public inputs.
- **Figures 1–2 and S1–S10.** Check out the baseline tag and install the [rendering dependencies](configs/hla_reproduction/requirements-render.txt). Run `python3 scripts/hla_reproduction/render_published.py manuscript/source_data ../study-figures` from the repository root. The [distance-threshold guide](docs/IMPROVE_DISTANCE_SENSITIVITY.md) documents the Table S13 reanalysis.
- **Tables 3, S14, S15 and Figures 3–4.** Use the [follow-up results guide](experiments/el20_im30_followup/results/README.md) to find the contrasts, populations, endpoints, and units in the archived CSVs.

### Refit with the study inputs

After cloning, check out the tag for the analysis you want to run. For the baseline, `python3 scripts/hla_reproduction/run.py plan` lists the 29 stages from input restoration through training, evaluation, and figure generation. The [follow-up analysis workflow](experiments/el20_im30_followup/README.md) identifies the additional training and evaluation entry points.

The [baseline source manifest](configs/hla_reproduction/sources.json) and [follow-up input restoration notes](experiments/el20_im30_followup/DATA_RESTORATION.md) give upstream acquisition and access conditions. Exact refitting of the follow-up also requires certain derived inputs and the relevant parent checkpoints retained by the authors.

For subsequent work, add new public numerical sources to the corresponding experiment, update its results index and link it here. Use a new tag to identify a new frozen version.

[Development history](docs/PROJECT_DEVELOPMENT_HISTORY.md)

### Expanded EL20 → IM30 follow-up

The [full EL benchmark](experiments/full_el_im_20261220/README.md) fixes a separate
21-fit experiment using the eligible BigMHC v4 EL and IM training populations.

The [PanStab full-length exploratory follow-up](experiments/full_el_panstab_20261228/README.md)
links its fixed experiment, execution amendment, and result tables when released.
