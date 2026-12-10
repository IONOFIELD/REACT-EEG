# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Run Universal Brain Model's own EEG preprocessor and pool one vector per window.

The processor (200 Hz, 0.1–75 Hz, notches at 50 and 60 Hz, robust scaling) is
the library's. This module only chooses 8 s windows, mean-pools tokens, and
checks that the positions the processor read off the montage match the MNI305
coordinates we report. Channel values never leave this process.
"""

from __future__ import annotations

import os
import time

import numpy as np

from react_eeg_ml.channels import (
    RecordingRejected,
    prepare_recording,
    window_starts,
)
from react_eeg_ml.constants import (
    MODEL_SIZE,
    WINDOW_SEC,
    active_revision,
    health_dict,
)

_STATE: dict = {"encoder": None, "processor": None, "revision": None, "error": None}


def _quiet_hub() -> None:
    # The weight download is the only network call. Don't phone home with telemetry.
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")


def get_models(revision: str | None = None):
    """Load the tiny EEG encoder and its processor on CPU. Cached after the first call."""
    _quiet_hub()
    rev = revision or active_revision()
    if _STATE["encoder"] is not None and _STATE["revision"] == rev:
        return _STATE["encoder"], _STATE["processor"]
    import logging
    import torch
    from universal_brain import load_encoder, load_processor

    logging.getLogger("neuralset").setLevel(logging.WARNING)
    try:
        from loguru import logger as _loguru
        _loguru.disable("vector_quantize_pytorch")
    except Exception:
        pass
    torch.set_grad_enabled(False)
    threads = max(1, min(4, os.cpu_count() or 1))
    torch.set_num_threads(threads)
    processor = load_processor(MODEL_SIZE, device="eeg", revision=rev)
    encoder = load_encoder(MODEL_SIZE, device="eeg", revision=rev, progress=False)
    encoder.to("cpu")
    encoder.eval()
    _STATE.update(encoder=encoder, processor=processor, revision=rev, error=None)
    return encoder, processor


def model_error() -> str | None:
    return _STATE["error"]


def models_loaded() -> bool:
    return _STATE["encoder"] is not None


def _positions_unknown(pos: np.ndarray) -> bool:
    if pos.size == 0:
        return True
    # NeuralSet writes 0 for an unknown recording and -0.1 for a missing channel.
    return bool(np.all(np.isclose(pos, 0.0) | np.isclose(pos, -0.1)))


def embed_edf(
    path: str,
    channel_labels: list[str] | None = None,
    *,
    window_sec: float | None = None,
    encoder=None,
    processor=None,
) -> dict:
    """Embed one local EDF. Returns JSON-ready metadata plus one pooled vector per window."""
    window = WINDOW_SEC if window_sec is None else float(window_sec)
    if abs(window - WINDOW_SEC) > 1e-6:
        raise RecordingRejected(
            "window",
            f"This spike uses the model's pretraining window of {WINDOW_SEC:.0f} s "
            f"(got {window}).",
        )

    prepared = prepare_recording(path, channel_labels)
    starts = window_starts(prepared.duration_sec, window)
    if not starts:
        raise RecordingRejected(
            "too-short",
            f"Recording is {prepared.duration_sec:.2f} s. The model needs at least "
            f"one {window:.0f} s window.",
            channels=prepared.channel_dicts(),
        )

    if encoder is None or processor is None:
        encoder, processor = get_models()

    import torch
    inputs = processor(prepared.raw, starts=starts, duration=window)
    x = inputs["x"]
    reported = np.array([d.mni305 for d in prepared.classification.kept], dtype=np.float64)
    got = inputs.get("channel_positions")
    positions_source = f"{prepared.montage_name}-head-frame-via-fsaverage-trans"
    max_abs = None
    if got is None:
        positions_source = "replaced-missing-processor-positions"
        inputs["channel_positions"] = _position_tensor(reported, x)
    else:
        proc = got.detach().cpu().numpy()
        # (windows, channels, 3) — the processor repeats one layout across windows.
        proc0 = proc[0] if proc.ndim == 3 else proc
        if proc0.shape != reported.shape or _positions_unknown(proc0):
            positions_source = (
                "replaced-unknown-or-mismatched-processor-positions"
                if proc0.shape == reported.shape
                else "replaced-processor-positions-shape-mismatch"
            )
            max_abs = None if proc0.shape != reported.shape else float(np.max(np.abs(proc0 - reported)))
            inputs["channel_positions"] = _position_tensor(reported, x)
        else:
            max_abs = float(np.max(np.abs(proc0 - reported)))
            if max_abs > 1e-4:
                positions_source = "replaced-processor-positions-disagreed-with-montage"
                inputs["channel_positions"] = _position_tensor(reported, x)
            else:
                positions_source = "model-processor-agreed-with-montage"

    with torch.no_grad():
        tokens = encoder(**inputs)
    pooled = tokens.mean(dim=1).detach().cpu().numpy().astype(np.float32)
    tail = prepared.duration_sec - (starts[-1] + window)
    if tail < 0:
        tail = 0.0

    kept = prepared.classification.kept
    meta = health_dict(loaded=True, revision=_STATE["revision"])
    meta.update({
        "sourceFilename": os.path.basename(prepared.source_path),
        "nativeSampleRateHz": prepared.sample_rate_hz,
        "durationSec": prepared.duration_sec,
        "channelCount": len(kept),
        "windowCount": len(starts),
        "droppedTailSec": round(float(tail), 4),
        "pooling": "mean",
        "tokenShape": list(tokens.shape),
        "preprocessedShape": list(x.shape),
        "positionsSource": positions_source,
        "montage": prepared.montage_name,
        "positionMaxAbsDiffMetres": None if max_abs is None else round(max_abs, 8),
        "embeddingDim": int(pooled.shape[-1]),
    })
    return {
        "embeddings": pooled.tolist(),
        "shape": [int(pooled.shape[0]), int(pooled.shape[1])],
        "windows": [
            {"index": i, "startSec": start, "durationSec": window}
            for i, start in enumerate(starts)
        ],
        "droppedTailSec": round(float(tail), 4),
        "channels": prepared.channel_dicts(),
        "keptChannels": [d.canonical for d in kept],
        "metadata": meta,
    }


def _position_tensor(reported: np.ndarray, x):
    import torch
    pos = torch.tensor(reported, dtype=x.dtype, device=x.device)
    return pos.unsqueeze(0).expand(x.shape[0], -1, -1).contiguous()


def load_error_message(exc: BaseException) -> str:
    """A short explanation when the optional stack or the weights cannot be loaded."""
    name = type(exc).__name__
    text = str(exc).strip() or name
    return (
        f"{name}: {text}. The tiny checkpoint is not bundled. Install the optional "
        "stack with `pip install -e react-eeg-ml` (Python 3.12+) on a machine that "
        f"can reach Hugging Face, revision {active_revision()}."
    )


def timed_embed(path: str, channel_labels: list[str] | None = None) -> tuple[dict, dict]:
    """Embed, returning the payload and ``{"loadSec", "embedSec"}`` measured on this call."""
    t0 = time.perf_counter()
    try:
        encoder, processor = get_models()
    except Exception as exc:
        _STATE["error"] = load_error_message(exc)
        raise
    load_sec = time.perf_counter() - t0
    t1 = time.perf_counter()
    payload = embed_edf(path, channel_labels, encoder=encoder, processor=processor)
    embed_sec = time.perf_counter() - t1
    payload["metadata"]["loadSec"] = round(load_sec, 3)
    payload["metadata"]["embedSec"] = round(embed_sec, 3)
    return payload, {"loadSec": load_sec, "embedSec": embed_sec}
