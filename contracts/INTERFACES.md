# Interfaces: REACT-EEG × FLYCNS × Universal Brain Model

Contracts for the parallel build (M0). Every JSON payload carries a `schemaVersion`; the schemas in
`schemas/` are the source of truth and this file only summarises them. To change a contract, bump its
`schemaVersion`, update the schema, its example and both tests, and say what changed in the PR.

Checks: `python -m pytest contracts/tests -q` and `npx vitest run test/contracts.test.js`. Both validate
every example and reject a list of known-bad payloads (so a schema that accepts everything fails). They also
run the C3 arithmetic JSON Schema cannot express: block sizes, alignment and overlap in `somata.bin`, and
the transform check point.

Current versions: C1 `sim-job/1`, C1-ml `embed/1`, C2 `sim-sidecar/1`, **C3 `assets/2`**, C4 `sim-clock/1`.

Related documents:
- `contracts/WP2-HANDOFF.md`: the WP2 handoff (verification table, the 16 places the debrief was wrong).
- `services/flysim-svc/export/README.md` on `wp2/roi-export` (PR #10): how to run WP2's exporter and its tests.
- `services/fly-assets/README.md` on `wp3/fly-assets` (PR #11): the asset builder.
- The original debrief is **stale** on the C3 binary layout, the synapse response, the license and the
  transform. Where it disagrees with this file, this file wins.

## Work packages

| WP | Owns | Reads |
|---|---|---|
| WP1 sim service | `services/flysim-svc/` (job queue, C1) | FLYCNS at a pinned SHA, as a library. No edits to `flycns/*.py` or anything in `registry.MODEL_FILES`. |
| WP2 dataset export | `services/flysim-svc/export/` (ROI proxy, EDF+, `spikes.h5`, C2) | WP1 spikes, WP3 `roi_synapses.parquet` |
| WP3 asset builder | `services/fly-assets/` (C3, `roi_synapses.parquet`) | neuPrint, GCS (user-triggered only) |
| WP4 3D viewer | `src/connectome3d/**`, lazy-loaded | C3, C4 |
| WP5 REACT integration | `src/sim-client.js`, `src/sim-analysis.js`, `src/sim-clock.js`, small hooks in `App.jsx` | C1, C2, C4 |
| WP6 UBM sidecar | `services/react-eeg-ml/`, `src/ml-client.js`, `src/ml-features.js` | C1-ml |
| WP7 shell/security | `src-tauri/` (sidecar launch, CSP, localhost binding, per-launch token) | all services |

Process model: Tauri starts each sidecar on demand; it binds `127.0.0.1:<random port>` and prints one line
`{"port":…,"token":…}` to stdout. Every request carries `Authorization: Bearer <token>`. Only WP3 makes
outbound calls (neuPrint, GCS), and only when the user starts them.

neuPrint token: read from `NEUPRINT_TOKEN`, then `NEUPRINT_APPLICATION_CREDENTIALS`, then the OS keychain
(service `neuprint.janelia.org`, user `token`), the order fly-assets uses. It is never written to disk by
any REACT-EEG service.

**Known conflict, FLYCNS side (flagged, not changed here):** FLYCNS `flycns/windows.py` reads
`NEUPRINT_TOKEN`, then falls back to a plain-text `~/.neuprint_token`. `scripts/setup.py` writes that file
(`save_token`, mode 0600 / user-only ACL). `fit/roi_membership.py`, `scripts/fetch_*.py` and
`viz/cascade_3d.py` read it. That breaks the env/keychain-only rule for any run that reaches FLYCNS's fetch
scripts. `windows.py` is not in `registry.MODEL_FILES`, so changing it would not force a refreeze, but it
is FLYCNS's code and the change belongs in a FLYCNS PR (proposed: keychain before the file, and stop
writing the file). Until then, WP1/WP3 must pass the token in `NEUPRINT_TOKEN` and never call
`flycns.windows.save_token`.

## C1 sim jobs — `schemas/c1-sim.schema.json` (`sim-job/1`)

```
POST /v1/sim/jobs                    jobRequest   -> 202 jobAccepted
GET  /v1/sim/jobs/{id}               -> jobStatus  (queued | running | done | error | cancelled)
GET  /v1/sim/jobs/{id}/units         -> units
GET  /v1/sim/jobs/{id}/spikes?t0=&t1= -> application/octet-stream (below)
POST /v1/sim/jobs/{id}/export        -> exportResult
```

Binary spike chunk (little-endian):

| Header | Meaning |
|---|---|
| `X-Units` | number of units (length of `/units`) |
| `X-T0` | chunk start, seconds (float64 as decimal text) |
| `X-Count` | number of spikes in the body |

Body: `X-Count` records of 8 bytes, `[uint32 unitIndex][float32 tRel]`, sorted by time, where
`t = X-T0 + tRel`. Times are relative to the chunk start because float32 seconds lose precision as a run
gets longer: the gap between adjacent float32 values passes the 0.1 ms sim step at t = 2048 s.

Changes from the debrief, with the reason:

- **Stimulus by cell type.** `CNSModel` picks stimulated cells by exact type name
  (`flycns/model.py`). `stimulus.types` is the supported selector; `stimulus.bodyIds` stays in the
  schema, but WP1 answers 422 until per-cell stimulus can be done without editing model files.
- **`onMs`/`offMs` are absolute times** from t = 0. WP1 rejects `offMs > durationMs`.
- **`dtMs` is 0.1 or 0.05.** FLYCNS reads dt from `FLYCNS_DT_MS` at import time, so a job with a
  different dt needs its own worker process.
- **Silencing** is not a FLYCNS feature. WP1 does it by dropping the silenced cells' outgoing edges
  before building the model, and records that it did.
- **`units[]` gains `silenced` and `somaIndex`.** `somaIndex` is the row in C3 `somata.bin`, so the
  3D view can map spikes to somata without a bodyId lookup. `side` is MaleCNS `somaSide`.
- **bodyId is an integer that may exceed 2³².** JS code must not put it in a `uint32`.

C1-ml (`embed/1`, `react-eeg-ml`) is in the same schema file (`embedRequest`, `embedResponse`).
`revision` must be a pinned commit or tag, never `main`.

## C2 SIM sidecar — `schemas/c2-sim-sidecar.schema.json`

The envelope is exactly what `buildAnnotationSidecar()` writes (`schemaVersion`, `pipelineVersion`,
`appVersion`, `sourceFilename`, `exportedAt`, `annotationCount`, `annotations`), so
`parseAnnotationSidecar()` reads its annotations unchanged. The `simulation` block (`sim-sidecar/1`)
carries the provenance (FLYCNS SHA, `model_hash`, data MANIFEST digest, seed, dt), the stimulus as run,
the signal model and all its parameters, per-channel ROI, neuron and synapse counts, the licenses, and a
plain notice that the data are simulated and the signal is a proxy.

`simulation.dataManifestDigest` = sha256 of FLYCNS `data/MANIFEST.json` at `flycnsSha`, with CRLF
normalised to LF. That is the value FLYCNS's own `registry.model_state()["files"]["data/MANIFEST.json"]`
reports, so a Windows and a Linux checkout give the same digest. It is **not** the fly-assets manifest
digest; that one is C3 `assetsManifestDigest`.

`licenses.connectome`: `MaleCNS v1.0 CC-BY 4.0 (https://creativecommons.org/licenses/by/4.0/) - cite Berg et
al. 2026, Cell 189:5504`. Confirmed: male-cns.janelia.org/download says the dataset is "licensed under CC-BY"
and links that phrase to the 4.0 deed. The "(verify)" note is gone.

The exporter is Python, so it cannot call `sidecar.js`. The app passes its three version strings
in the export request; WP5 should run the file back through `parseAnnotationSidecar()` on import and treat
a version mismatch as an error.

## C3 assets — `schemas/c3-assets.schema.json` (`assets/2`)

```
GET /v1/assets/manifest              -> manifest
GET /v1/assets/somata.bin            -> binary, layout declared in manifest.somata.blocks
GET /v1/assets/skeleton/{bodyId}.swc -> SWC text
GET /v1/assets/synapses?pre=&post=   -> { schemaVersion, synapses: [...], truncated }
```

**somata.bin** (little-endian, struct-of-arrays):

| Block | dtype × components | Notes |
|---|---|---|
| `xyz` | float32 × 3 | scene µm (transform below applied) |
| `bodyId` | **uint64** × 1 | offset padded up to a multiple of 8 when needed |
| `superclassIdx` | uint8 × 1 | index into `manifest.superclasses`; 255 = unknown |

- Rows are **sorted by bodyId ascending**.
- **Neurons with no finite soma position are omitted.** Their C1 `somaIndex` is `null`.
- **`somaIndex` = row number in somata.bin.** It is not the order of a job's units.
- `somata.bytes` must be ≥ the end of the last block (offset + count × components × dtype size). Every block
  offset is aligned to its dtype size, blocks do not overlap, and all three have the same `count`. The tests
  enforce these, because JSON Schema can't.

**Transform** (voxel → scene µm):

```
scene_um = axes(voxel * 0.008) - offset          axes = "+x-z+y", offset in scene µm
voxel    = inverse_axes(scene_um + offset) / 0.008
```

The steps run in this order:
1. Scale: 8 nm voxels to µm.
2. Permute and flip: scene x = +source x, scene y = −source z, scene z = +source y.
3. Subtract `offset`, which is already in the scene frame.

Every manifest carries `transform.check`, one worked point, so each client can test its own implementation.
Worked example: voxel (50000, 30000, 20000) → µm (400, 240, 160) → axes (400, −160, 240) → minus offset
(300, 200, 150) → **(100, −360, 90)**.

**Synapses** is an object `{schemaVersion, synapses, truncated}`, not a bare array. The server caps the list
(fly-assets: 5000) and sets `truncated: true` when it hits the cap.

**Digests.** `assetsManifestDigest` = sha256 of the raw bytes of the `MANIFEST.json` fly-assets writes next to
`roi_synapses.parquet`. It was called `dataManifestDigest` in `assets/1`, which collided with C2's field
of the same name.

**WP3 → WP2, not served to the browser:** `roi_synapses.parquet`, long format, columns
`bodyId int64, roi str, pre int32, post int32`, one row per neuron per *primary* ROI with a nonzero count,
from neuPrint `roiInfo` (the same source `fit/roi_membership.py` uses). FLYCNS's existing
`data/roi_membership.parquet` keeps only each neuron's dominant ROI, so it cannot drive per-ROI
signals.

## C4 time-sync bus — `schemas/c4-sim-clock.schema.json` (`sim-clock/1`)

`{ tSec, playing, rate, source: "trace" | "3d", seq, jobId? }` on a small in-app emitter
(`src/sim-clock.js`). A view drops messages whose `source` is itself, and drops a message whose `seq`
is not newer than the last one it saw from that source. EDF t = 0 is sim t = 0.

## Change log

### C3 `assets/1` → `assets/2` (9 Dec 2026, after WP3 PR #11)

| Change | Why |
|---|---|
| `dataManifestDigest` renamed `assetsManifestDigest` | It meant a different file than C2's `dataManifestDigest`. |
| `transform.axes` fixed to `"+x-z+y"`; formula and order stated; `transform.check` required | "p_um = (p_vox * scale - offset) with axes permuted" did not say which frame the offset is in. |
| `somata`: sorted by bodyId, no-soma cells omitted, somaIndex = row, bytes ≥ end of last block, aligned and non-overlapping blocks, `name` limited to the three blocks, at most 3 blocks | Written down, and enforced by tests. The old example claimed `bytes: 32` for blocks that end at byte 42. |
| `synapses.schemaVersion` → `assets/2` | Same file, same version. |
| Example license: "(verify)" removed | CC-BY 4.0 confirmed on male-cns.janelia.org/download. |

### Description-only, no version bump

- C1 `unit.somaIndex`: says rows are bodyId-sorted and null means the cell isn't in somata.bin.
- C2 `simulation.dataManifestDigest`: defined as FLYCNS's CRLF-normalised hash of `data/MANIFEST.json`.
- C2 example license string updated. The schema never constrained that text.
