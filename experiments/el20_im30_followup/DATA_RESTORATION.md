# Restore versioned inputs

Use the repository's [source manifest](../../configs/hla_reproduction/sources.json) for originals and digests. The exact scientific inputs for this follow-up were fixed before fitting. They are not deposited with the public run source.

| Input | Version and recovery |
| --- | --- |
| BigMHC EL/IM and Neo | Mendeley v4, DOI 10.17632/dvmz6pkzvb.4. Acquire the exact `datasets.zip` from the publisher. Follow the repository's reproduction guide for the fixed split and verify the resulting table hashes against the approved scoped input manifest. |
| IMPROVE | Source commit `c67094276b52358b5202ad9e5597acd87888ea1d`. Obtain the versioned upstream files. Prepare the 7,788-row frozen cohort with the versioned manifest and compare the order, labels and component definition. The 267-row Neo benchmark retains the fixed original row order. |
| H/R masks | Recover the original Task 2.41-B matched H/R1–R5 identity masks. The masks were reused across seeds. Verify the counts and hashes against the declared input files. |
| Sampler | Recover the existing baseline A EL20 and IM30 epoch receipts for the same seed. The scoped manifest identifies each receipt by digest. The H/R fit uses the actual filtered population; the fixed IMPROVE/Neo evaluation remains unchanged. |
| Kinetic-stability Teacher | The DTU NetMHCstabpan 1.0 source and original Ridge configuration are pinned in the project. Recover the authenticated original frozen reconstruction and EL-positive rank source. Use the source digest and intervention code to check all derived arrays and permutations. |
| Measured Tm | Obtain the exact Jappe A*02:01 Supplementary Data 3 workbook. Restore the measured panel, EL decoy selection, existing arm-specific targets and order receipts through the authenticated Measured Tm gates. Match the EL20 parent tensor map to the same A seed (42, 123 or 456) and verify the hash. Temperature is the original measurement; it is separate from kinetic half-life. |
| Upstream BigMHC runtime | Retrieve the native modules and reference listed in `official_bigmhc_files.json` at `199e890fa69a63646730bcecea0a520e08ca4f02` under its academic license; verify the checksums. |
| Existing fusion reference | The Task 2.40 prediction freeze binds MixMHCpred v3.0 and SPEARMINT Stage 3 scores to IMPROVE. Restore the frozen native/rank/fusion score files from an authorized copy and verify the receipt. No analogous authenticated Neo SPEARMINT scores are bundled. |

Dataset and checkpoint manifests may require access through the authors' approved environment. Byte-for-byte regeneration depends on those exact study inputs. Public aggregate rechecking uses paired metric draws and does not require those inputs or model weights.
