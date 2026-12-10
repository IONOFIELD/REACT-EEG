# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""C3 synapse payload. Coordinates are the presynaptic site, already in scene µm.

``nt`` is the presynaptic cell's transmitter (consensus, else predicted), the
same string FLYCNS stores on an edge before ``SIGN_MAP``. It is not the sign.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from fly_assets import SCHEMA_VERSION
from fly_assets.schemautil import validate

# One neuron can have more sites than a browser should take in one response.
SYNAPSE_CAP = 5000


def cap_synapses(rows: list[dict], cap: int = SYNAPSE_CAP) -> dict:
    if cap < 1:
        raise ValueError("cap must be positive")
    ordered = sorted(
        rows,
        key=lambda row: (row["pre"], row["post"], row["xyz"][0], row["xyz"][1], row["xyz"][2], row["roi"] or ""),
    )
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "synapses": ordered[:cap],
        "truncated": len(ordered) > cap,
    }
    validate("synapses", payload)
    return payload


def select_synapses(rows: list[dict], pre: int | None, post: int | None, cap: int = SYNAPSE_CAP) -> dict:
    if pre is None and post is None:
        raise ValueError("pre or post is required")
    chosen = [
        row
        for row in rows
        if (pre is None or row["pre"] == pre) and (post is None or row["post"] == post)
    ]
    return cap_synapses(chosen, cap)


def _roi_value(value):
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    if isinstance(value, str):
        return value or None
    if isinstance(value, (list, tuple)):
        if len(value) == 1 and isinstance(value[0], str):
            return value[0]
        return None
    return None


def _nt_value(value):
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    if isinstance(value, str) and value.strip():
        return value.strip().lower()
    return None


def payload_from_connection_frame(frame: pd.DataFrame, transform, nt_by_body: dict, cap: int = SYNAPSE_CAP) -> dict:
    """``transform`` maps a (N, 3) voxel array to scene micrometres."""
    needed = {"bodyId_pre", "bodyId_post", "x_pre", "y_pre", "z_pre"}
    missing = needed - set(frame.columns)
    if missing:
        raise ValueError(f"synapse frame is missing {sorted(missing)}")
    if frame.empty:
        return cap_synapses([], cap)
    voxels = frame[["x_pre", "y_pre", "z_pre"]].to_numpy(dtype=np.float64)
    scene = np.asarray(transform(voxels), dtype=np.float64).astype(np.float32)
    rows = []
    roi_col = frame["roi_pre"] if "roi_pre" in frame.columns else [None] * len(frame)
    for i, rec in enumerate(frame.itertuples(index=False)):
        pre = int(rec.bodyId_pre)
        post = int(rec.bodyId_post)
        if pre < 1 or post < 1:
            raise ValueError(f"synapse bodyId must be positive, got {pre} -> {post}")
        xyz = [float(v) for v in scene[i]]
        rows.append(
            {
                "pre": pre,
                "post": post,
                "xyz": xyz,
                "roi": _roi_value(roi_col.iloc[i] if hasattr(roi_col, "iloc") else roi_col[i]),
                "nt": _nt_value(nt_by_body.get(pre)),
            }
        )
    return cap_synapses(rows, cap)
