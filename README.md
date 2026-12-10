# REACT EEG

Rapid Electroencephalographic Audit of Cortical Trends

Desktop EEG review, de-identification, and live acquisition. Import EDF, annotate (ACNS/ILAE), run ICA/DSP analysis, and stream live from PiEEG hardware — a Tauri app with HIPAA Safe Harbor de-id and auto-updates.

started R&D Oct 2024 - full build in may 2026. Hello, future Jayson.

---

## Overview

REACT EEG is a biometric data acquisition and storage platform built as a web application with React. It runs in any modern browser and auto-deploys to GitHub Pages. Three core modules:

| Tab | Purpose |
|-----|---------|
| LIBRARY | File repository - ingest, search, filter, manage, export de-identified EDF recordings |
| REVIEW | Waveform viewer - EEG playback with montage switching, digital filters, annotations, pattern table |
| ACQUIRE | Live recording - real-time acquisition with device selection, impedance checking, pattern table |

## De-Identification Naming Convention

All files use a PHI-free naming scheme:

```
REACT-[StudyType]-[SubjectHash]-[YYYYMMDD]-[Seq].edf
```

Example: `REACT-BL-A7F3-20260309-001.edf`

- StudyType: `BL` (Baseline), `PI` (Post-Injury), `PS` (Post-Season), `FU` (Follow-Up), `RT` (Routine), `LT` (Long-Term), `NCV`, `TCD`, `AUTO` (Autonomic)
- SubjectHash: 4-character hex derived from salted hash of internal subject ID
- Seq: Sequential recording number per subject/day

Subject IDs follow a guided format like FB-001, SC-042, or OT-003. The app includes a dropdown legend with 13 sport codes plus Other / General for non-sport patients.

## Features

### Library
- Stats dashboard showing total records, verified count, unique subjects, storage
- Table and grid views with sort/filter by study type, status, and free-text search
- Ingest modal with guided Subject ID input and live de-identified filename preview
- Inline status controls per record - Pending, Verified, Flagged
- Three-dot edit menu per record with Open in Review, Open File Location, Delete with confirmation
- Export modal to select a subject by hash and bundle all their EDF and annotation files
- 5 test records on first launch marked with green dot indicator

### EEG Systems
- 10-20 Standard with 21 electrodes
- HD-40 High Density with 40 electrodes
- 10-10 Extended with 75+ electrodes
- System compatibility enforcement - a 10-20 recording cannot be viewed in HD-40 or 10-10 montages due to insufficient data
- Higher-density recordings can always be viewed in lower-density systems

### Montages (per EEG system)
- Bipolar Longitudinal (Double Banana)
- Bipolar Transverse
- Referential (Cz Reference)
- Average Reference
- Each montage has system-specific channel derivations
- Trace count changes when switching between 10-20, HD-40, and 10-10
- **Custom Montage Builder** — build a bipolar montage from any two leads (A − B), regardless of standard pairings. Saved montages persist in the browser and are reusable across recordings; they appear at the bottom of the montage dropdown with a Build/Edit button beside it.
- **Automatic montage selection** — each recording's structure is detected from its channel labels when it opens. Referential files (`Fp1`, `Fc3.`, `EEG Fp1-Ref`, `Fp1-LE`, `Fp1-A1`) open in the classic double banana when the full 10-20 set is present, otherwise in the adaptive banana; files that already store derivations (`FP1-F7`, `Fpz-Cz`) open As Recorded. Referenced labels are matched to their electrode, so montages populate regardless of how the file names its reference.

### Filters (Real DSP)
- LFF (High-Pass): Off, 0.1, 0.3, 0.5, 1, 1.6, 5, 10 Hz
- HFF (Low-Pass): 15, 30, 35, 40, 50, 70, 100 Hz, Off
- Notch: Off, 50 Hz, 60 Hz
- All filters use Butterworth approximation algorithms
- Per-channel filter overrides via Pattern Table

### Pattern Table (Review + Acquire)
- Nihon Kohden-style trace configuration panel
- Channels grouped by region - Left/Right Parasagittal, Left/Right Temporal, Midline, Other
- Per-channel toggle visibility, individual sensitivity, per-channel LFF override, per-channel HFF override
- Color indicator per trace
- Show All and Reset Filters bulk actions
- Footer with visible/total/hidden counts and custom filter count

### Right-Click Channel Menu
- Right-click any channel on the waveform canvas
- Show or Hide channel
- Per-channel sensitivity adjustment
- Works in both Review and Acquire

### Annotation System
- 9 annotation types - Spike, Sharp Wave, Seizure, Artifact, Arousal, Sleep Spindle, K-Complex, Eye Movement, Note
- Click-to-place on waveform with popup at click position
- Free-text notes per annotation
- Jump-to-annotation from sidebar
- Export annotations as JSON sidecar file, EDF is never modified

### Waveform Controls
- Epoch duration: 5, 10, 15, 20, 30 seconds per page (default 10s)
- Global sensitivity (gain scaling)
- Keyboard navigation: left/right arrow for epoch paging, +/- for sensitivity, Esc to cancel
- Epoch scrubber slider

### Device Management (Acquire Tab)
- Input Source dropdown grouped by protocol
- BrainFlow: OpenBCI Cyton 8/16ch, Ganglion, g.tec Unicorn, ANT Neuro eego, Neurosity Crown, Muse 2, BrainBit, Enophone
- WebSocket bridge: **piEEG (Raspberry Pi HAT) 8/16ch** — a local Python/BrainFlow → WebSocket bridge streams samples and impedance into the browser, recorded straight to EDF. Configure the bridge URL (default `ws://localhost:8765`) in the device panel.
- LSL: Generic auto-discover, Natus Xltek, Nihon Kohden, BioSemi ActiveTwo via LSL bridge
- File Import: EDF / EDF+ (BDF/BDF+ planned — 24-bit decode not yet implemented; BDF files will be rejected)
- Simulated: 19ch and 32ch test signal generators
- Connection flow: Select, Configure, Connect, Impedance check, Ready, Record
- Impedance check with per-electrode color coding
- FDA-cleared device indicator when clinical hardware is connected

### Record Status Workflow
- Pending is the default for all new recordings
- Verified is auto-set when a pending record is opened in Review, can also be set manually
- Flagged is manually set for recordings needing attention
- Status editable from both Library and Review tabs

### Review Tab File Picker
- Click the filename at the top of the Review tab
- Dropdown lists all records in the library
- Switch files without returning to Library

## Dataset Browser
Search the [neoxai](https://github.com/neowalter/neoxai) catalog of open EEG/BCI datasets (CC-BY-4.0, curated by neowalter) without leaving REACT EEG. Open it from **Library → Datasets**.
- Open-access EDF datasets on hosts that allow in-app downloads (currently Zenodo, e.g. the Helsinki neonatal EEG set) load into Review one file at a time, only when you ask.
- For hosts that block in-app downloads (such as PhysioNet), download an `.edf` from the official page, then use **Open downloaded file**.
- Datasets that require registration, a data use agreement or an application link to their official access page only.

Files come straight from each dataset's official host and go through the normal de-identifying import. Nothing is cached, mirrored or uploaded, and each recording keeps the dataset's license and citation. Works offline from a bundled catalog snapshot.

## Signal Generation

Waveforms are currently algorithmically generated with realistic characteristics:
- Delta (0.5-4 Hz), Theta (4-8 Hz), Alpha (8-13 Hz), Beta (13-30 Hz) bands
- Stronger alpha power in occipital channels
- More muscle artifact in frontal channels
- Synthetic QRS complex on EKG channel
- Occasional spike-like transients
- All filters are real DSP applied to the signal data

## Tech Stack

- React 18 with functional components, hooks, and Canvas API
- Vite for build tooling
- IBM Plex Mono typography
- Canvas API for waveform rendering with real-time DSP
- GitHub Actions for auto-deploy to GitHub Pages

## File Structure

```
react-eeg/
├── .github/workflows/deploy.yml
├── src/
│   ├── App.jsx
│   └── main.jsx
├── index.html
├── package.json
├── vite.config.js
├── .gitignore
└── README.md
```

## Getting Started

### Run Locally

```bash
git clone https://github.com/YOUR_USERNAME/react-eeg.git
cd react-eeg
npm install
npm run dev
```

Open http://localhost:5173/REACT-EEG/ in your browser.

### Testing

```bash
npm test          # vitest run (single pass)
npm run test:watch
```

**The suite uses only REAL data — no synthetic fixtures anywhere.** Every DSP/EDF test reads a
bundled public-domain PhysioNet recording from [`public/seed-edfs/`](public/seed-edfs/) (see
`test/seed-fixtures.js`). Those files are **committed to the repo**, so a fresh clone can run the
tests immediately — no fetch step. If a seed is missing (e.g. deleted locally), the suite **fails
loudly** with a restore hint rather than silently skipping:

```bash
git checkout -- public/seed-edfs/
```

## Research embeddings (Universal Brain Model)

Optional, local, and **research-only**. REACT EEG does not diagnose, monitor, or decide anything about a person. [Meta's Universal Brain Model](https://github.com/facebookresearch/universal-brain) card says the same: clinical diagnosis, monitoring, and any decision about an individual are out of scope. The embeddings are features for research, not a result to act on.

The spike lives in [`react-eeg-ml/`](react-eeg-ml/) and is not part of `npm install`, the Vite bundle, or the desktop build. A thin client, [`src/ml-client.js`](src/ml-client.js), can call it. Nothing in the Review UI calls it yet.

| Piece | License | In this repo? |
| --- | --- | --- |
| This app, including `react-eeg-ml/` and `src/ml-client.js` | AGPL-3.0-or-later | Yes |
| Model code (`pip install universal-brain`) | MIT | No |
| Weights ([`facebook/universal-brain-tiny`](https://huggingface.co/facebook/universal-brain-tiny), and the small / base checkpoints) | **CC BY-NC 4.0** | **No. Not bundled.** You download them yourself (the first local run fetches the pinned `v0.1` revision into your Hugging Face cache). Non-commercial use only. |

The helper listens on `127.0.0.1` only. It reads an EDF path you give it and returns embeddings to that same machine. Recordings, samples, and embeddings are not uploaded. Installing Python packages and downloading the weights are the only network steps. EEG is still PHI-class data: keep the files and the vectors local, and don't paste them into a hosted chat.

What the mapper will and won't accept:

- Scalp labels (`Fp1`, `EEG Fp1-Ref`, `Fc3.`) are placed with MNE's **10-05** montage (`colin27_1005`, formerly `standard_1005`), which includes 10-20, then transformed from MNE's head frame into **MNI305** metres. These EDFs do not store digitized coordinates, so the standard montage is the position source.
- Legacy temporal names `T3/T4/T5/T6` alias to `T7/T8/P7/P8` when the montage only has the modern spelling. The current 10-05 montage still lists `T3`–`T6` themselves, so an eegmat file keeps those names and their positions.
- ECG, EOG, EMG, and annotation channels are dropped.
- A **bipolar or derived-only** recording (`FP1-F7`, Sleep-EDF's `Fpz-Cz`) is refused with an error. A difference of two electrodes has no single position, and this spike does not try to invert a montage. `EEG A2-A1` on the eegmat seeds is dropped for the same reason; the other 19 channels are referential and are kept.

Preprocessing is the model's, not a copy of it: 200 Hz, band-pass 0.1–75 Hz, notch at 50 and 60 Hz (the extractor also notches harmonics), 8 s windows, then a mean-pooled vector per window. Pinned checkpoint: `facebook/universal-brain-tiny` @ `v0.1` (`666e42d5bd724131ad33e6d50315abd2fe0b6d8b`).

Install, the localhost API, and the demo command are in [`react-eeg-ml/README.md`](react-eeg-ml/README.md). The demo file is `public/seed-edfs/MAT-S00-rest.edf`.

```bash
react-eeg-ml/.venv/bin/python -m react_eeg_ml --edf public/seed-edfs/MAT-S00-rest.edf
```

### Deploy to GitHub Pages

1. Push this repo to GitHub
2. Go to Settings then Pages then Source and select GitHub Actions
3. Auto-deploys on every push to main

Your app will be live at https://YOUR_USERNAME.github.io/react-eeg/

If your repo name is different from react-eeg, update the base value in vite.config.js to match your repo name.

## Roadmap

- EDF file parser integration for real waveform data from .edf files
- BrainFlow hardware integration for real-time acquisition
- Encrypted subject identity lookup database
- ZIP export bundling actual EDF and annotation files
- Desktop application packaging via Tauri
- User authentication and role-based access
- EDF+ export from acquisition recordings
- Waveform comparison view for baseline vs post-injury overlay
- Batch operations for multi-file status update and bulk export
- 10-20 head map visualization with electrode positions
- Spectral analysis with FFT power spectrum per channel

## Data Sources

The bundled demo library (`public/seed-edfs/`) contains **real, public-domain human EEG**,
re-named to REACT's PHI-free convention and header-scrubbed. Per-file provenance, licenses and
citations are in [`public/seed-edfs/manifest.json`](public/seed-edfs/manifest.json) (each file
references its dataset via `source`).

**PhysioNet EEG Motor Movement/Imagery Dataset (EEGMMIDB)** — 64-channel BCI2000, eyes-open /
eyes-closed baselines and motor/imagery tasks. License: ODC-By 1.0.
- Schalk, G., McFarland, D.J., Hinterberger, T., Birbaumer, N., Wolpaw, J.R. *BCI2000: A
  General-Purpose Brain-Computer Interface (BCI) System.* IEEE TBME 51(6):1034-1043, 2004.
- Goldberger, A.L., et al. *PhysioBank, PhysioToolkit, and PhysioNet.* Circulation
  101(23):e215-e220, 2000. https://physionet.org/content/eegmmidb/1.0.0/

**PhysioNet EEG During Mental Arithmetic Tasks (eegmat)** — 23-channel 10-20 @ 500 Hz, resting
baseline and serial-subtraction arithmetic. License: CC BY 4.0.
- Zyma, I.; Tukaev, S.; Seleznov, I.; Kiyono, K.; Popov, A.; Chernykh, M.; Shpenkov, O.
  *Electroencephalograms during Mental Arithmetic Task Performance.* Data 2019, 4, 14.
  https://doi.org/10.3390/data4010014
- Goldberger, A.L., et al. *PhysioBank, PhysioToolkit, and PhysioNet.* Circulation
  101(23):e215-e220, 2000. https://physionet.org/content/eegmat/1.0.0/

---

Built for biometric data acquisition and storage. Not a diagnostic tool.
