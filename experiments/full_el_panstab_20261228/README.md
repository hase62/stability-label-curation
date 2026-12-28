# Pan-specific stability and matched full-length EL deletion

This follow-up runs only after the measured stability and engineering gates in
[the preregistration](PREREGISTRATION.md) pass. The fixed GPU lanes contain 18 new fits. Three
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

Execute `release-masks --role Z790` only from the verified implementation on public main
after both gates pass. The release-only handoff is a private author transfer. On both hosts,
`import-masks --role <role>` verifies and installs that immutable handoff against local frozen
arrays. The role must match the physical Windows host.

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
AP and AUROC use the fixed paired draw intervals. PPV@10/20 uses tie-averaged point estimates
and paired descriptive differences. A separate PPV bootstrap has not been implemented.
