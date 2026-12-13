# flysim-svc/export (WP2)

Turns a FLYCNS run into files REACT-EEG can open: an EDF+ of per-neuropil "virtual electrodes",
`spikes.h5` (the ground truth), and a C2 sidecar (`contracts/schemas/c2-sim-sidecar.schema.json`).

**Everything here is simulated.** The traces are a model proxy, not a recording and not a biophysical
LFP. Every output says so: file name (`FLYCNS-SIM-…`), each channel's EDF transducer field, the EDF
patient field, the h5 `kind` attribute, and the sidecar `simulation.kind` and `notice`.

| File | Does |
|---|---|
| `roi_proxy.py` | `roi-rate-alpha/1`: spikes → alpha-kernel (τ 5 ms) synaptic-event rate per ROI at the sim rate → FIR anti-alias resample to 1 kHz. `roi-psp-proxy/1` is a stub with the formula and the open approximation written in its docstring. |
| `export_edf.py` | EDF+C writer (pyedflib), stimulus TALs, `spikes.h5` (temporaldata, same layout as FLYCNS `scripts/export_brainsets.py`), C2 sidecar, one-call `export_sim_dataset()`. Validates the sidecar against C2 before writing anything. |
| `bundle.py` | `export_run_bundle()`: everything `export_sim_dataset()` writes, plus `spikes.bin`, `units.json`, `analysis.json` and `bundle.json` (C5 `run-bundle/1`, every file with bytes + sha256, written last). **WP1 should call this one.** |
| `../analysis/analysis.py` | C5 `sim-analysis/1`: PSTH, latency (baseline-threshold), cascade (BFS over active cells), population (PCA), and `trials` (trial-aligned PSTH + latency, pooled over every trial in `stimulus.trials`). The reference implementation; REACT only renders it. |

Multi-trial stimuli: pass the full schedule as `sim["stimulus"]["trials"]` (C1/C2). Every trial is annotated in the EDF, written to `spikes.h5` `/stim`, and pooled in `analysis.json` `trials`. Default trial window: up to 200 ms before each onset, up to the next onset after it, so windows never overlap.
| `tools/react_parse.mjs` | Reads an EDF with REACT's own parsers (`src/edf.js`, plus the TAL parser cut unchanged from `App.jsx`) and prints JSON. Used by the tests. |
| `tests/` | 34 tests on a hand-built 10-neuron graph, built in code at test time. Nothing is committed as a data fixture, and nothing goes under REACT's `test/` or `public/`. |

## Run the tests

From `services/flysim-svc/`:

```
pip install -r export/requirements.txt
python -m pytest export/tests analysis/tests -q
```

`node` (18+) must be on PATH for the REACT-parser test; it is skipped otherwise.

## Inputs it expects from other packages

- **WP1:** spikes as `(unit_index, t_seconds)`, the units table (`bodyId, type, superclass, somaSide,
  primaryRoi, stimulated, silenced`), and the run's provenance (`flycnsSha`, `modelHash`,
  `dataManifestDigest`, `seed`, `dtMs`, `protocol`, `stimulus`, `silence`, `recordMode`).
  `dataManifestDigest` is FLYCNS's CRLF-normalised hash of `data/MANIFEST.json`
  (`registry.model_state()["files"]["data/MANIFEST.json"]`), not the fly-assets manifest (C3 `assetsManifestDigest`).
- **WP3:** `roi_synapses.parquet`, columns `bodyId, roi, pre, post`, one row per neuron per primary ROI
  from neuPrint `roiInfo`. FLYCNS's `data/roi_membership.parquet` has only the dominant ROI, so it is not
  enough.
- **The app:** its `schemaVersion`, `pipelineVersion` and `appVersion` (from `src/version.js`), passed
  with the export request, because Python cannot call `src/sidecar.js`.
