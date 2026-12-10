# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Print channel mapping and embedding shapes for one local EDF.

Research only. The checkpoint is downloaded into the local Hugging Face cache
on first use and is not written into this repository. Signal stays on this machine.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time

from react_eeg_ml.channels import RecordingRejected, prepare_recording
from react_eeg_ml.constants import MODEL_ID, PINNED_REVISION, PINNED_REVISION_TAG, WEIGHTS_LICENSE


def _print_mapping(channels: list[dict]) -> None:
    print("channel mapping (10-05 montage → MNI305 metres):")
    for ch in channels:
        pos = ch.get("mni305")
        pos_s = ""
        if pos:
            pos_s = "  mni305=[{:.4f}, {:.4f}, {:.4f}]".format(*pos)
        canonical = ch.get("canonical") or "-"
        print(
            f"  [{ch['index']:02d}] {ch['action']:4} {canonical:6} {ch['kind']:22} "
            f"{ch['label']!r}{pos_s}"
        )
        print(f"       {ch['reason']}")


def _print_embed_summary(payload: dict, timing: dict) -> None:
    meta = payload["metadata"]
    shape = payload["shape"]
    print()
    print(f"model: {meta['modelId']}  revision: {meta['revision']} ({PINNED_REVISION_TAG})")
    print(f"weights license: {meta['weightsLicense']}  bundled: {meta['weightsBundled']}")
    print(f"pipeline: {meta['mlPipelineVersion']}  device: {meta['device']}")
    print(
        f"preprocess: {meta['sampleRateHz']:.0f} Hz, "
        f"band-pass {meta['bandpassHz']}, notch {meta['notchHz']}, "
        f"window {meta['windowSec']:.0f} s, pooling {meta['pooling']}"
    )
    print(
        f"recording: {meta['sourceFilename']}  {meta['durationSec']:.2f} s at "
        f"{meta['nativeSampleRateHz']:.0f} Hz native"
    )
    print(f"kept channels ({meta['channelCount']}): {', '.join(payload['keptChannels'])}")
    print(f"windows: {meta['windowCount']}  dropped tail: {payload['droppedTailSec']:.2f} s")
    print(f"preprocessed x shape: {meta['preprocessedShape']}  tokens: {meta['tokenShape']}")
    print(f"pooled embedding shape: {shape}")
    print(f"positions: {meta['positionsSource']}  max |Δ| m: {meta['positionMaxAbsDiffMetres']}")
    # Norms show the run produced non-zero features without dumping the vectors.
    import numpy as np
    emb = np.asarray(payload["embeddings"], dtype=np.float64)
    norms = np.linalg.norm(emb, axis=1)
    print(
        "window L2 norms: "
        + ", ".join(f"{n:.3f}" for n in norms)
        + f"  mean={norms.mean():.3f}  std-of-dims[0]={emb[0].std():.4f}"
    )
    print(
        f"runtime: load {timing['loadSec']:.1f} s, embed {timing['embedSec']:.1f} s "
        f"(CPU, includes the model's preprocessing)"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Research-only: map an EDF onto MNI305 and, unless --map-only, "
            f"embed it with {MODEL_ID} ({WEIGHTS_LICENSE}, not bundled)."
        )
    )
    parser.add_argument("--edf", required=True, help="Path to a local .edf")
    parser.add_argument(
        "--labels", nargs="*", default=None,
        help="Optional channel labels in file order. Defaults to the EDF header.",
    )
    parser.add_argument(
        "--map-only", action="store_true",
        help="Print the channel mapping and do not load the model.",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="Print the embedding JSON (vectors included) instead of the summary.",
    )
    args = parser.parse_args(argv)
    labels = args.labels if args.labels else None
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("HF_HUB_VERBOSITY", "error")
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("vector_quantize_pytorch").setLevel(logging.ERROR)
    logging.getLogger("neuralset").setLevel(logging.WARNING)

    if args.map_only:
        t0 = time.perf_counter()
        try:
            prepared = prepare_recording(args.edf, labels)
        except RecordingRejected as exc:
            print(f"rejected ({exc.code}): {exc.message}", file=sys.stderr)
            if exc.channels:
                _print_mapping(exc.channels)
            return 2
        _print_mapping(prepared.channel_dicts())
        kept = [d.canonical for d in prepared.classification.kept]
        print()
        print(f"kept {len(kept)}: {', '.join(kept)}")
        print(f"duration {prepared.duration_sec:.2f} s at {prepared.sample_rate_hz:.0f} Hz")
        print(f"map-only runtime: {time.perf_counter() - t0:.2f} s")
        return 0

    from react_eeg_ml.embed import timed_embed
    t_wall = time.perf_counter()
    try:
        payload, timing = timed_embed(args.edf, labels)
    except RecordingRejected as exc:
        print(f"rejected ({exc.code}): {exc.message}", file=sys.stderr)
        if exc.channels:
            _print_mapping(exc.channels)
        return 2
    except Exception as exc:
        from react_eeg_ml.embed import load_error_message
        print(load_error_message(exc), file=sys.stderr)
        return 3

    if args.json:
        print(json.dumps(payload))
    else:
        _print_mapping(payload["channels"])
        _print_embed_summary(payload, timing)
        print(f"wall clock: {time.perf_counter() - t_wall:.1f} s")
        print(f"pinned revision: {PINNED_REVISION}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
