# Interfaces: REACT-EEG × FLYCNS × Universal Brain Model

Contracts for the parallel build (M0). Every JSON payload carries a `schemaVersion`; the schemas in
`schemas/` are the source of truth and this file only summarises them. To change a contract, bump its
`schemaVersion`, update the schema, its example and both tests, and say what changed in the PR.

Checks: `python -m pytest contracts/tests -q` and `npx vitest run test/contracts.test.js`. Both validate
every example and reject a list of known-bad payloads (so a schema that accepts everything fails). They also
run the C3 arithmetic JSON Schema cannot express: block sizes, alignment and overlap in `somata.bin`, and
the transform check point.

Current versions: C1 `sim-job/1`, C1-ml `embed/1`, C2 `sim-sidecar/1`, C3 `assets/2`, C4 `sim-clock/1`, **C5 `sim-analysis/1`, `sim-checks/1`, `run-bundle/1`**.

Model Lab spec (layout, panels, work split, acceptance tests): https://claude.ai/artifact/U9wtyvQn5TA9viAovJRrkE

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
POST /v1/sim/jobs/{id}/cancel        -> jobStatus  (a finished job is returned unchanged)
GET  /v1/sim/jobs/{id}/units         -> units
GET  /v1/sim/jobs/{id}/spikes?t0=&t1= -> application/octet-stream (below)
POST /v1/sim/jobs/{id}/export        exportRequest -> exportResult
```

Every route needs `Authorization: Bearer <token>`. WP1 binds 127.0.0.1 on an ephemeral port and prints one
line `{"port": …, "token": …}` on stdout at start. `jobStatus.provenance` (FLYCNS SHA, model hash, data
MANIFEST digest) appears once the job's worker has loaded FLYCNS; the same values are sent as
`X-Flycns-Sha`, `X-Model-Hash` and `X-Data-Manifest-Digest` headers.

**Multi-trial stimuli.** `stimulus.trials` lists every window that runs, in order and non-overlapping;
`trials[0]` equals `onMs`/`offMs`, the last `offMs` is at most `durationMs`. `stimulus.schedule` names what
made the schedule (e.g. `flycns.protocols.loom_protocol` and its parameters) and is provenance only.
- In a request, `trials` means "run each of these windows at `rateHz`".
- When WP1 runs a protocol's own schedule (loom with no stimulus block), it records the full schedule in
  `sim.stimulus.trials` and `schedule`, so the sidecar describes every trial, not only the first.
- `rateHz` is the nominal peak when the protocol scales rates per type (loom's lognormal gains).

**Export.** `exportRequest.roiSynapses` gives each recorded cell's synapse counts per neuropil
(`pre` = output, `post` = input). These are the weights of the virtual electrodes, and C2
`signalParams.weighting: "synapses"` claims they are real counts, so the service must not invent them: with
no `roiSynapses` and no synapse table in its data directory, it answers 422.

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

## C5 analysis, checks, run bundle — `schemas/c5-sim-analysis.schema.json`

Everything Model Lab shows is computed by the Python engine and saved in the run folder, so an exported run
opens without the engine running. REACT renders; it does not recompute.

**Run bundle** — one folder per run, every file named `<name>.<suffix>`, `<name>` = `FLYCNS-SIM-<6hex>-<YYYYMMDD>-<seq>`:

| Role | File | Contract |
|---|---|---|
| `edf` | `<name>.edf` | C2 (virtual electrodes) |
| `spikes-h5` | `<name>.spikes.h5` | temporaldata layout, the ground truth |
| `spikes-bin` | `<name>.spikes.bin` | layout below |
| `units` | `<name>.units.json` | C1 `units` (array of `unit`) |
| `analysis` | `<name>.analysis.json` | C5 `analysis` (`sim-analysis/1`), optional |
| `sidecar` | `<name>.sim.json` | C2 |
| — | `<name>.bundle.json` | C5 `bundle` (`run-bundle/1`): every file above with bytes + sha256, and the provenance |

`checks.json` (C5 `checks`, `sim-checks/1`) is per FLYCNS generation, not per run; it lives with the engine's
outputs and each check may point at the run it came from (`runRef`).

**`spikes.bin`** (little-endian; the C1 spike stream with a header, so the browser needs no HDF5 library):

| Offset | Type | Field |
|---|---|---|
| 0 | 8 bytes | magic `FLYSPK1\0` |
| 8 | uint32 | version = 1 |
| 12 | uint32 | nUnits (= length of `units.json`) |
| 16 | float64 | t0, seconds |
| 24 | uint32 | count (number of spikes) |
| 28 | uint32 | reserved = 0 |
| 32 | count × 8 bytes | `[uint32 unitIndex][float32 tRel]`, sorted by time, `t = t0 + tRel` |

A file longer than ~2,000 s must be split by the exporter into several files or a later version, because
float32 `tRel` loses the 0.1 ms step past 2,048 s (same reason as C1's `X-T0`).

**Analysis sections** (each optional; Model Lab shows a panel only when its section is present):

| Section | Holds | Rules the tests enforce |
|---|---|---|
| `psth` | rate (Hz) per group per bin; grouping neuropil, cellType or superclass | every `rateHz` has `nBins` values; baseline start < end; keys unique |
| `latency` | first-response latency per group under the `baseline-threshold` rule (rate > baseline mean + k·SD for m bins) | baseline start < end; `null` = never crossed |
| `cascade` | active subgraph: nodes (bodyId, hop, first spike) and edges (pre, post, synapses, sign) | every edge endpoint is a node; stimulated cells are hop 0; no edge jumps more than one hop; no hop > `maxHops` |
| `population` | PCA of binned group rates, one trajectory per condition | `explainedVariance` and every point have `components` values; variance sums ≤ 1 |
| `trials` | trial-aligned `psth` and `latency` for a stimulus with ≥ 2 trials: spikes cut into `[onset − preMs, onset + postMs)` around every onset and pooled; rate = spikes / (nUnits · nTrials · bin) | `onsetsMs` has `nTrials` ascending values; `psth.tStartMs = −preMs`; `nBins · binMs = preMs + postMs`; `latency.stimulusOnMs = 0`; whole-run `psth.tStartMs ≥ 0` |

**Checks**: one entry per pre-registered FLYCNS check (model value, published value, unit, pass rule, verdict,
citation, independent or tuned). `totals` must equal the counts of the entries, overall and for the
independent ones.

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

### C1/C2/C5 additions, no version bump (13 Dec 2026, after WP1 PR #17)

All new fields are optional, so every existing payload stays valid.

| Change | Why |
|---|---|
| C1/C2 `stimulus.trials[]` and `stimulus.schedule` | `loom_protocol` runs many trials; the stimulus object could name only the first, so the sidecar, Model Lab and latency saw one burst out of 20. |
| C5 `trials` section; `psth.tStartMs` may be negative there | Responses to a repeated stimulus are read trial-aligned and pooled. |
| C1 `POST …/cancel` route | WP1 implemented it; it was not written down. |
| C1 `exportRequest` | The export body had no schema. It also states that ROI weights must be real synapse counts. |
| C1 `jobStatus.provenance` | WP1 had the values only in headers. |
| C5 `runRef.modelHash` defined as the model-only hash (`registry.model_state()`, no scripts); `runRef.bundle` may be a FLYCNS results folder; optional `check.registration {file, hash}` for the per-benchmark registration hash; checks must share `source.modelHash` | WP9 (#15) had the registration hash in `runRef.modelHash`, so a check never matched the run bundle of the same frozen model. |

### C5 added (13 Dec 2026)

New schema file `c5-sim-analysis.schema.json` with `sim-analysis/1`, `sim-checks/1` and `run-bundle/1`; the
`spikes.bin` file layout. No existing contract changed.
