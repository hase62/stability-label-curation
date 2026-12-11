# Peptide–HLA stability and neoepitope immunogenicity

This study evaluated whether stability-informed supervision during eluted-ligand training, or transfer from measured thermal stability, improved neoepitope ranking over matched controls.

## Study data and reproducibility

| Find | Start here |
| --- | --- |
| Original weighting experiment and historical analyses | [Figure and table source-data index](manuscript/source_data/index.tsv). The fixed version is [el20-im30-v1.0.3](https://github.com/hase62/stability-label-curation/tree/el20-im30-v1.0.3). |
| Expanded EL20–IM30 comparisons | [Follow-up results and source guide](experiments/el20_im30_followup/results/README.md). The fixed version is [el20-im30-all-interventions-v1.0.0](https://github.com/hase62/stability-label-curation/tree/el20-im30-all-interventions-v1.0.0). |
| Numerical verification and figures | [Check and render published results](#check-and-render-published-results). |
| Reuse the workflow or add a comparison | [Study inputs and execution](#study-inputs-and-execution). |
| Data access and reuse conditions | [Versioned source manifest](configs/hla_reproduction/sources.json) and [follow-up input restoration](experiments/el20_im30_followup/DATA_RESTORATION.md). |

### Check and render published results

- **Original Table 2:** the [CPU recheck release](https://github.com/hase62/stability-label-curation/releases/tag/hla-manuscript-recheck-v1) uses saved scores and specified public inputs to reproduce the 20 mean paired AP contrasts and conditional intervals.
- **Original Figures 1–2 and S1–S10:** install the [rendering dependencies](configs/hla_reproduction/requirements-render.txt) and run the command below. The [source-data index](manuscript/source_data/index.tsv) also covers the original tables and the IMPROVE distance-threshold analysis. The [threshold sensitivity guide](docs/IMPROVE_DISTANCE_SENSITIVITY.md) documents its CPU reanalysis.

  ```sh
  python3 scripts/hla_reproduction/render_published.py manuscript/source_data ../study-figures
  ```

- **Follow-up Tables 3, S14, S15 and Figures 3 and S11:** the [follow-up results guide](experiments/el20_im30_followup/results/README.md) identifies the source records and their interpretation. Per-seed absolute metrics and all paired contrasts are available as CSVs.

### Study inputs and execution

The [original execution guide](docs/HLA_EL20_IM30_REPRODUCTION.md) records the data sources, fixed splits, model fitting, evaluation and [expected output lineage](configs/hla_reproduction/output_lineage.csv). Its 29-stage plan includes the historical thermal-transfer and random-deletion analyses. To list it on the baseline version:

```sh
git clone --branch el20-im30-v1.0.3 --single-branch https://github.com/hase62/stability-label-curation.git
cd stability-label-curation
python3 scripts/hla_reproduction/run.py plan
```

The [follow-up execution guide](experiments/el20_im30_followup/README.md) describes the additional interventions, evaluation and provenance. Some derived inputs are required to reproduce the exact training runs. Follow the source and input-restoration links above for the license and access conditions of each upstream component. An independent clean-checkout refit of all original model trajectories has yet to be verified.

For subsequent work, deposit new public numerical sources with the relevant experiment, update its results index and link it here. Use a new tag to identify a new frozen version.

### Historical records

[Development history](docs/PROJECT_DEVELOPMENT_HISTORY.md) records earlier exploration and implementation. The [follow-up results guide](experiments/el20_im30_followup/results/README.md) identifies the worker-input commits preserved in Git history.
