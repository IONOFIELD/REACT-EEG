# react-eeg-ml

Optional, **research-only** local embeddings for [REACT EEG](../README.md). A small Python service loads [Universal Brain Model](https://github.com/facebookresearch/universal-brain) **tiny** on CPU, maps scalp channels onto the standard 10-05 montage in MNI305, and returns one pooled embedding per 8-second window.

This is not a diagnostic tool. The [model card](https://huggingface.co/facebook/universal-brain-tiny) puts clinical diagnosis, monitoring, and any decision about an individual out of scope. Do not use the embeddings that way.

## Licenses

| Piece | License | Shipped here? |
| --- | --- | --- |
| This folder | AGPL-3.0-or-later (same as REACT EEG) | Yes |
| `universal-brain` code | MIT | No. Installed with pip. |
| Weights `facebook/universal-brain-tiny` (and the small / base variants) | **CC BY-NC 4.0** | **No.** Not committed, not bundled in the app. Non-commercial use only. |

The first embedding run downloads the checkpoint from Hugging Face into the local Hub cache (`~/.cache/huggingface`). Nothing in that download is written back into this repository. Pin: tag `v0.1`, commit `666e42d5bd724131ad33e6d50315abd2fe0b6d8b`. Set `REACT_EEG_ML_REVISION` only when you mean to move the pin.

## Data stays on the machine

The service binds to **127.0.0.1:8766** and will not bind any other address. There is no upload route. You pass a filesystem path to a `.edf`; the process reads it and returns embeddings to the local caller. Recordings and embeddings are not sent anywhere. The only network use is installing the package and downloading the weights.

Treat the embeddings as sensitive. They are derived from EEG.

Python 3.12+, PyTorch (CPU is enough), and MNE. The model dependency is heavy (`universal-brain` 0.1.1 pulls the NeuroAI 0.5 stack). It is not required to build or test the REACT EEG app.

```bash
python3.12 -m venv react-eeg-ml/.venv
react-eeg-ml/.venv/bin/pip install -U pip
# CPU wheels, installed first. The stack below also depends on torchvision;
# a PyPI torchvision does not match this torch and fails at import
# ("operator torchvision::nms does not exist"). The last line puts the CPU
# builds back.
react-eeg-ml/.venv/bin/pip install torch torchvision torchaudio \
  --index-url https://download.pytorch.org/whl/cpu
react-eeg-ml/.venv/bin/pip install -e react-eeg-ml
react-eeg-ml/.venv/bin/pip install --force-reinstall torchvision torchaudio \
  --index-url https://download.pytorch.org/whl/cpu
```

## Map a file, then embed it

From the repository root, with the venv above:

```bash
# Channel mapping only. Does not download weights.
react-eeg-ml/.venv/bin/python -m react_eeg_ml --map-only \
  --edf public/seed-edfs/MAT-S00-rest.edf

# Load tiny on CPU and print shapes, positions, and runtime.
react-eeg-ml/.venv/bin/python -m react_eeg_ml \
  --edf public/seed-edfs/MAT-S00-rest.edf
```

`MAT-S00-rest.edf` is the PhysioNet eegmat resting baseline (23 header fields, 60 s, 500 Hz). The mapper keeps the 19 referential scalp electrodes and drops `EEG A2-A1` (a mastoid derivation, not one scalp site), `ECG ECG`, and `EDF Annotations`. Legacy `T3/T4/T5/T6` are aliased to `T7/T8/P7/P8` only when the montage lacks the old names. MNE's current 10-05 montage (`colin27_1005`, formerly `standard_1005`) still includes `T3`–`T6`, so this file keeps those labels and the positions that go with them.

A bipolar file (`FP1-F7`, `F7-T7`, …) is refused. Those labels are differences. The model needs one MNI305 position per channel, and this spike does not invert a montage.

Preprocessing is the model's own EEG preset, not a second implementation: 200 Hz, band-pass 0.1–75 Hz, robust scaling clipped at ±20, non-overlapping 8 s windows. The preset asks for notches at 50 and 60 Hz; the extractor also notches their harmonics. Tokens are mean-pooled to one vector per window.

## Service

```bash
react-eeg-ml/.venv/bin/react-eeg-ml-serve
```

| | |
| --- | --- |
| `GET /health` | Model id, pinned revision, weights license, `researchOnly`, `weightsBundled: false` |
| `POST /embed` | JSON `{"edfPath": "/abs/file.edf", "channelLabels": ["EEG Fp1", ...]}` |

`channelLabels` is optional and must line up with the file. The browser stub is [`src/ml-client.js`](../src/ml-client.js). It is not connected to the Review UI.

Label-only checks (no model, no weights):

```bash
cd react-eeg-ml && ../react-eeg-ml/.venv/bin/python -m unittest discover -s tests -t .
```

## What this spike does not do

It does not search a library, flag anomalies, or draw anything in Review. A later step could store these window vectors and show a similarity or distance strip next to the trace. That needs a separate design: the vectors are still biosignal-derived, the weights stay non-commercial, and the UI would have to say "research feature" in the same place the number appears.
