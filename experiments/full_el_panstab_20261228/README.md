# Pan-specific stability and matched full-length EL deletion

**The December 28 mask handoff is on [execution hold](EXECUTION_HOLD.md).**

The [preregistration](PREREGISTRATION.md) retains its measured validation decision.
The [exploratory amendment](EXPLORATORY_RELEASE.md) separately governs the current
execution. The fixed GPU lanes contain 18 new fits. Three
authenticated A fits, frozen IMPROVE/Neo cohorts and paired component draws come from the
preceding Full EL study. The previous packets remain identified by their original experiment.

## Inputs

Use the project data/runs paths from the earlier Full EL experiment. All legacy prepared files
must match the SHA-256 values in the pinned Full EL input lock. If the local cache is absent,
regenerate it with the old worktree pinned to
`e4b6b8ddf2dcccc0b14f4621445d1d63cb70f8ab`, the old launch marker and
`run.py prepare --role <role> --run <legacy_run> --teacher-python <teacher-python>`.
Retain both published and local old outputs.

Use the documented legacy runtime. The Z790-only predictor obtains the author-licensed
NetMHCstabpan 1.0 package from [DTU](https://services.healthtech.dtu.dk/services/NetMHCstabpan-1.0/9-Downloads.php)
and installs it under the new experiment software data directory. Its release-specific README
specifies the official model-data archive. The binaries, model and test fixture files stay at
the authorized site. The 1.0cstatic standalone executable is invoked with these site settings
and options, checked against its own help and fixtures:

```text
NMHOME=<official install directory>
NETMHCstabpan=<official install directory>/Linux_x86_64
TMPDIR=<private run temporary directory>
<official binary> -p -a HLA-A02:01 -f <peptide file> -l <length> -s -1 -t -99.9
```

Preserve the site authorization evidence, executable and model SHA-256, exact-allele coverage,
and stability-only fixture verification in the private `PREDICTOR_CONTRACT.json`. Use the keys
checked by [predictor.py](predictor.py). The frozen SHA-256, row counts and schema for the measured
candidate panels are in [gate.py](gate.py). The IPD-IMGT/HLA FASTA is pinned to v3.64.0-alpha with
its digest in [hla_audit.py](hla_audit.py). DTU's mature-chain contact coordinates and BigMHC's
multiple sequence alignment coordinates are distinct. The use of the same canonical allele in
both representations is verified without mapping either to a substitute allele.

## Local evaluation and authenticated runtime

Commands use the exact Python from the previous Full EL GPU environment and the host's Known
Downloads. Run `python run.py audit --role Z790` to check baseline A, the input population and
independent panel coverage. With the real fixture and software receipts in place,
`python run.py validate-stability --role Z790` verifies cached batches or scores the frozen
inputs, assesses the measured and engineering gates, and writes a private validation ZIP.
The measured source review records the checked panel and DTU digests and the evidence for
quantitative, unmodified pMHC measurements and independent study origin. Missing provenance is
carried as unresolved. Gate and benchmark details remain private.

Z790 runs `release-exploratory --role Z790` from the pinned, verified implementation
on public main. The command authenticates the previous validation ZIP and fixed masks,
then exports and imports the author-only handoff. It does not run the stability predictor
or select new masks. Z690-1 uses `import-masks --role Z690-1` with the unchanged
`PanStab_FullEL_Masks.202612281357.zip` in Windows Known Downloads. The handoff
supplies the exact source commit, frozen assignments, and input placement. It uses
the preceding full EL prepared directory through `--legacy-prepared` when needed.
The role must match the physical Windows host.

After importing the authentic handoff:

1. Run `verify --role <role>`.
2. Run `CUDA_VISIBLE_DEVICES=<GPU-UUID> python run.py smoke --role <role> --gpu <physical-index>`
   for each assigned GPU.
3. Run `start --role <role> --plot-python <pinned-plot-python>`. Use the same arguments with
   `resume` only after an actual interruption. No Windows startup task is required.

The independent collector validates each completed packet. GitHub publication of downstream
BigMHC outcomes requires confirmed written scope in the private publication approval record.
The Z690-1 fallback is the fixed author-mediated packet ZIP documented in
[handoff.py](handoff.py). Scoring, masked data, validation output, checkpoints and proprietary
software stay private. Final integration requires 21 authenticated packets and 84 conditions.
AP, AUROC and precision at 10 and 20 use the fixed paired draws. Z790 and Z690-1
recover precision draws for their own historical A packets from their original
EL20/IM30 prediction files, without invoking a model. Authors can transfer those
aggregate draws through the same private packet ZIP. A-dependent precision intervals
require all three historical A precision supplements. If recovery fails, the report
retains point estimates and identifies the unavailable intervals. The precision
intervals for H versus the random contrasts have no dependency on A.

The pipeline writes the integrated report, figures and source data to the author
ZIP. [The public results directory](results/) holds permitted releases once
available. Approval for the downstream BigMHC tables does not authorize publication
of the licensed predictor, its predictions or its numerical validation.


### GitHub transport update for the December 28 mask handoff

The first sealed checkout includes a remote archive reader that rejects a
Git-generated ancestor directory. Keep using the commit in `IMPLEMENTATION.json`
for training and evaluation. Use `collect_pinned.py` from the separately published
operations checkout to attach the corrected GitHub transport. It leaves the archived
scientific runner, scores and recorded implementation commit intact.

After an authorized release supersedes the hold, verify the handoff and run the GPU
smoke check from the pinned source. The operations launcher supports the following form:

```bash
python collect_pinned.py --source <pinned_checkout>/experiments/full_el_panstab_20261228 \
  start --role Z690-1 --plot-python <pinned_plot_python>
```

If the lanes are already running, stop only the old collector after identifying the
PID from `supervisors/postprocess.json`. Start the new collector using the same
wrapper and `postprocess` instead of `start`. It obtains the same exclusive
collection lock. For the coordinator, use `--role Z790`.
