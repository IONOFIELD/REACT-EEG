# Interfaces: REACT-EEG × FLYCNS × Universal Brain Model

Contracts for the parallel build (M0). Every JSON payload carries a `schemaVersion`; the schemas in
`schemas/` are the source of truth and this file only summarises them. To change a contract, bump its
`schemaVersion`, update the schema, its example and both tests, and say what changed in the PR.

Checks: `python -m pytest contracts/tests -q` and `npx vitest run test/contracts.test.js`. Both validate
every example and reject a list of known-bad payloads (so a schema that accepts everything fails).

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
outbound calls (neuPrint, GCS), and only when the user starts them. The neuPrint token comes from the
environment or the OS keychain and is never written to a file in either repo.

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

The exporter is Python, so it cannot call `sidecar.js`. The app passes its three version strings
in the export request; WP5 should run the file back through `parseAnnotationSidecar()` on import and treat
a version mismatch as an error.

## C3 assets — `schemas/c3-assets.schema.json` (`assets/1`)

```
GET /v1/assets/manifest              -> manifest
GET /v1/assets/somata.bin            -> binary, layout declared in manifest.somata.blocks
GET /v1/assets/skeleton/{bodyId}.swc -> SWC text
GET /v1/assets/synapses?pre=&post=   -> synapses (capped; truncated flag)
```

`somata.bin` is struct-of-arrays so each block can be viewed as a typed array without copying:
`xyz float32[N×3]`, `bodyId uint64[N]`, `superclassIdx uint8[N]` (255 = unknown), with byte offsets in
the manifest. The debrief had `uint32 bodyId`; uint64 avoids overflow if any MaleCNS bodyId passes 2³².
Transform: voxel × 0.008 = µm (8 nm voxels), then the stated offset and axis order.

**WP3 → WP2, not served to the browser:** `roi_synapses.parquet`, long format, columns
`bodyId int64, roi str, pre int32, post int32`, one row per neuron per *primary* ROI with a nonzero count,
from neuPrint `roiInfo` (the same source `fit/roi_membership.py` uses). FLYCNS's existing
`data/roi_membership.parquet` keeps only each neuron's dominant ROI, so it cannot drive per-ROI
signals.

## C4 time-sync bus — `schemas/c4-sim-clock.schema.json` (`sim-clock/1`)

`{ tSec, playing, rate, source: "trace" | "3d", seq, jobId? }` on a small in-app emitter
(`src/sim-clock.js`). A view drops messages whose `source` is itself, and drops a message whose `seq`
is not newer than the last one it saw from that source. EDF t = 0 is sim t = 0.
