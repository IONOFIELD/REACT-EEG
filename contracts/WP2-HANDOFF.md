# M0 + WP2 handoff: REACT-EEG × FLYCNS (9 Dec 2026)

> Committed to `wp0/contracts` on 9 Dec 2026 because other work packages referenced it and it existed only as
> a chat attachment. It records the state at WP2's first commit. Since then C3 moved to `assets/2`
> (see `contracts/INTERFACES.md`, "Change log"). The WP2 code's own guide is
> `services/flysim-svc/export/README.md` on `wp2/roi-export` (PR #10).

Base: REACT-EEG `main` 4a491f2 (v21.3.2). FLYCNS read at `main` bbc931c (gen 5), which was the default because no SHA was named.
Branches (now pushed as draft PRs #9 and #10):

- `wp0/contracts` (e4db77b): C1–C4 schemas, examples, validators, `contracts/INTERFACES.md`
- `wp2/roi-export` (77dabbe, stacked on it): `services/flysim-svc/export/`


## How it was verified

| Check | Result |
|---|---|
| REACT vitest, full suite (existing + new contracts test) | 316 / 316 pass (was 285 before; +31) |
| Contracts, Python (jsonschema, draft 2020-12) | 31 / 31: every example validates; 16 known-bad payloads rejected |
| Contracts, JS (Ajv strict) | same 31 cases pass |
| ROI proxy on the 10-neuron toy graph | area = synapse count (±0.1%), peak at spike + τ (±1 ms), superposition, 1:3 split, post-side, fraction weighting, conservation over a cascade, bodyId > 2³², input rejection |
| Anti-aliasing | 625 Hz train folded to 375 Hz: FIR alias is 760× lower than naive decimation |
| End effects | steady 500 Hz drive stays within 1% to the last sample (zero padding overshot ~9%; fixed with line padding) |
| EDF+ via pyedflib | labels, a.u., 1 kHz, transducer "SIMULATED…", samples within 1 LSB, TALs exact |
| EDF+ via REACT's own code | `parseEDFHeader` + `parseEDFWindow` (src/edf.js) and the TAL parser cut unchanged from App.jsx: labels, rate, records, data within 1 LSB, 2 stim annotations at 0.2/0.7 s |
| spikes.h5 | reloads with temporaldata 0.1.6; spikes, bodyIds, stim interval identical |
| C2 sidecar | validated before any file is written; a contract error leaves the folder empty |
| Scale (throwaway random data, not committed) | 170k units, 2M spikes, 80 ROIs, 10 s → 2.6 s wall |

**Not run:** FLYCNS itself (needs a neuPrint token and the 1.1 GB data), the REACT UI, Tauri, `roi-psp-proxy/1`.

## What in debrief sections 4–6 turned out wrong

1. **File naming.** The real convention (deid.js `generateFilename`, App.jsx `decodeReactFilename`) is `SOURCE[-SEXAGE]-TYPE-HASH-YYYY0101-SEQ.edf` with a year-only date, not `REACT-[StudyType]-…`. SIM files are now `FLYCNS-SIM-<6hex>-20260101-001.edf`.
2. **Study types live in App.jsx** (`STUDY_TYPES` and `STUDY_TYPE_ORDER`: BL/PI/FU/RT/LT), not deid.js. They are two-letter codes; `SIM` is three.
3. **There is already a better hook:** schema v16.0 records carry `sourceType` and `nonClinical`. SIM should be `sourceType: "simulation"`, `nonClinical: true`, which may need a SCHEMA_VERSION bump plus a `migrateRecord` step.
4. **A "SIMULATED" header tag would not survive import:** the de-id scrub overwrites the patient and recording fields. The exporter now also writes it into every channel's transducer field (not scrubbed), the file name and the sidecar.
5. **The test rule is stricter than stated.** `test/seed-fixtures.js` says synthetic signal data is forbidden *anywhere, including tests*. M2's "vitest test uses a small committed sim fixture" contradicts that. WP2 tests generate data at test time under `services/`, never under `test/` or `public/`. Your call (open question 1).
6. **CNSModel stimulates by cell type, not bodyId**, and has no silencing API. C1 now uses `stimulus.types`; `bodyIds` is reserved and returns 422. Silencing is done by dropping edges before the build.
7. **dt is read from `FLYCNS_DT_MS` at import**, so each dt needs its own worker process.
8. **No per-ROI synapse counts exist yet.** `roi_membership.parquet` keeps only the dominant ROI. WP3 must produce `roi_synapses.parquet` (bodyId, roi, pre, post) from neuPrint roiInfo.
9. **The "input-side" weighting fits the PSP proxy, not the rate proxy.** A spike releases transmitter at the cell's *output* synapses, so `roi-rate-alpha/1` defaults to `side="pre"`; `"post"` is still available.
10. **`export_brainsets.py` layout differs from 5(b):** `/units/id` is `"malecns:<bodyId>"`, the bodyId is in `/units/body_id`, side is `somaSide`, there is no primary ROI and no `/stim` group, and it records only ≤3,000 downstream cells, so the stimulated cells are excluded. The WP2 h5 keeps the id style and adds `primaryRoi`, `stimulated`, `silenced` and `/stim`.
11. **Provenance stamp** is `flycns.bench.stamp` (a `.stamp.json` beside the file), not `registry.stamp`.
12. **Binary spike stream:** float32 absolute seconds loses the 0.1 ms step after 2,048 s. C1 now sends times relative to a per-chunk `X-T0`.
13. **somata.bin `uint32 bodyId`** may overflow; C3 uses uint64, struct-of-arrays, with offsets declared in the manifest.
14. **Sidecar from Python:** it cannot call `sidecar.js`. The app passes its three version strings with the export request; WP5 should re-parse the file on import.
15. **EDF labels max 16 chars** → "ROI " leaves 12. Longer ROI names are shortened deterministically; the full name is in the sidecar.
16. Smaller: FLYCNS also has a `gen7/synapse-model-draft` branch. REACT *does* have an AGPL LICENSE file now.

## Open for WP5 / Jayson

- REACT's signal-presence floor and display gain assume µV; `a.u.` channels (synaptic events/s, often thousands) fall back to that.
- Stimulus markers exist both as EDF+ TALs and as sidecar Notes; on import they will show twice unless WP5 de-duplicates.
- Open questions 1–8 in the debrief are all still open.
