# Stability-guided curation of human HLA-I immunogenicity training labels

## Study data and reproducibility

The following workflows reproduce results from the EL20→IM30 peptide–HLA half-life weighting study.

- **Figures and tables.** The [source-data index](manuscript/source_data/index.tsv) maps the tables, figures and Graphical TOC to the published aggregates. [Render the published figures on CPU](#render-the-published-figures-on-cpu) to generate Main Figures 1–2 and Supplementary Figures S1–S10.
- **Table 2 from saved scores.** The [Table 2 recheck release](https://github.com/hase62/stability-label-curation/releases/tag/hla-manuscript-recheck-v1) uses saved scores and specified public inputs to reproduce all 20 mean paired AP differences and their conditional 95% intervals on CPU. This workflow needs neither retraining nor new inference.
- **Table S13.** The [IMPROVE distance-threshold guide](docs/IMPROVE_DISTANCE_SENSITIVITY.md) describes the aggregate data and CPU reanalysis with saved IM30 scores.
- **EL20→IM30 from original inputs.** The [execution guide](docs/HLA_EL20_IM30_REPRODUCTION.md) documents the [pinned sources](configs/hla_reproduction/sources.json), environments, training and evaluation, and [output lineage](configs/hla_reproduction/output_lineage.csv). An independent run that retrains all 18 model trajectories from a clean checkout and verifies the final numerical results has not been performed.

### Check out the study version

To reproduce the version of record for this analysis, check out the study tag:

```sh
git clone --branch el20-im30-v1.0.3 --single-branch https://github.com/hase62/stability-label-curation.git
cd stability-label-curation
python3 scripts/hla_reproduction/run.py plan
```

The plan shows all 29 stages, including the independent S9 thermostability and S10 hard-filtering workflows.

### Render the published figures on CPU

From a checkout of the manuscript version, use a Python environment with
[the rendering dependencies](configs/hla_reproduction/requirements-render.txt).
The following command generates Main Figures 1–2 and Supplementary Figures
S1–S10 as PDFs, plus a figure-to-source map. Choose a new or empty output directory outside the checkout.

```sh
python3 scripts/hla_reproduction/render_published.py manuscript/source_data ../hla-figures-from-public-csv
```

The [source index](manuscript/source_data/index.tsv) maps both main tables, all
13 supplementary tables, the 12 PDFs and the Graphical TOC numerics to the
published CSVs. Main Table 1 and four absolute-metric figures share
[one source table](manuscript/source_data/ABSOLUTE_AP_SOURCE.csv).
Main Table 2 and Main Figure 2 share
[the paired AP source table](manuscript/source_data/ALL_FIVE_PAIRED_CONTRASTS_AP_SOURCE.csv).
Display rounding uses the precision of the manuscript item. The CSVs preserve
the recorded values and any missing historical intervals. The rendering
command does not need models, row-level scores, training receipts or a GPU.


## Earlier development protocols

See the [development history](docs/PROJECT_DEVELOPMENT_HISTORY.md) for earlier tasks, environment notes and archival recovery. The manuscript workflows are listed above.

The [distributed EL20→IM30 follow-up](experiments/el20_im30_followup/README.md) records the frozen comparisons, native execution source, machine assignments and paired aggregation.
