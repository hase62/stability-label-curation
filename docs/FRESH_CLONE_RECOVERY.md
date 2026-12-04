# Archival artifact recovery from local packages

This procedure restores earlier project artifacts. For the HLA manuscript, use
the [public reproduction workflows](../README.md#hla-manuscript-source-data-and-reproduction).

Use Python 3.11+ and the original archive obtained through an authorized channel.
Place each archive under the resolved project data directory in
`artifacts/packages/`, with the exact filename recorded in the
[artifact registry](../configs/artifact_registry.json). With the default workspace
this directory is `~/codex/data/stability-label-curation/artifacts/packages/`.

| Artifact ID | Contents |
|---|---|
| `gpu-inputs-23af9966` | 21 original GPU input files and provenance |
| `el-positive-scores-task2-13` | Two files containing the original positive-score sidecar and its manifest |
| `bigmhc-windows-checkpoints-task2-16w` | [Saved checkpoints and provenance](BIGMHC_CHECKPOINT_RECOVERY.md) |

From the repository root:

```sh
python3 -B scripts/restore_artifacts.py status gpu-inputs-23af9966 el-positive-scores-task2-13 bigmhc-windows-checkpoints --workspace-root "$HOME/codex"
python3 -B scripts/restore_artifacts.py restore gpu-inputs-23af9966 el-positive-scores-task2-13 bigmhc-windows-checkpoints --workspace-root "$HOME/codex"
python3 -B scripts/restore_artifacts.py verify gpu-inputs-23af9966 el-positive-scores-task2-13 bigmhc-windows-checkpoints --workspace-root "$HOME/codex"
```

The checkpoint short name is an alias for the canonical ID. The command checks
the archive SHA-256, member list and restored-file hashes. It reuses an
authenticated local package or cache, preserves matching destinations and
rejects wrong-hash collisions. It never trains a model. The CLI also supports a
non-writing `dry-run` and an optional receipt in project storage.

Private download locations are supplied out of band. If an owner authorizes
HTTPS acquisition, the registry accepts an environment variable reference.
Keep actual values out of Git and receipts. Old links in retained history
require revocation by the share owner independently of these registry changes.

The [historical reproducibility audit](REPRODUCIBILITY_AUDIT.md) records the
archive identities, tested recovery and limitations. The
[reconstruction plan](../configs/artifact_reconstruction_plan.json) records the
producing revisions and conditional regeneration recipes for other artifacts.
