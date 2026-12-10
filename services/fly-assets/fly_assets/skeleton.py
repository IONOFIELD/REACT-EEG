# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""SWC text in the C3 scene frame.

neuPrint ``fetch_skeleton`` returns ``rowId, link, x, y, z, radius`` in the
same voxel space as ``somaLocation``. Radius is scaled by 0.008 and is not
permuted. A ``link`` that is not a ``rowId`` becomes SWC parent -1.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from fly_assets import DATASET
from fly_assets.transform import SCALE_UM_PER_VOXEL


def _fmt(value: float) -> str:
    text = f"{float(value):.6f}"
    return "0.000000" if text == "-0.000000" else text


def swc_from_frame(frame: pd.DataFrame, transform, body_id: int) -> str:
    needed = {"rowId", "link", "x", "y", "z", "radius"}
    missing = needed - set(frame.columns)
    if missing:
        raise ValueError(f"skeleton frame is missing {sorted(missing)}")
    if int(body_id) < 1:
        raise ValueError("bodyId must be positive")
    work = frame.copy()
    work["rowId"] = work["rowId"].astype("int64")
    work["link"] = work["link"].astype("int64")
    if work["rowId"].duplicated().any():
        raise ValueError(f"skeleton {body_id} has duplicate rowId values")
    work = work.sort_values("rowId", kind="mergesort")
    voxels = work[["x", "y", "z"]].to_numpy(dtype=np.float64)
    scene = np.asarray(transform(voxels), dtype=np.float64)
    radius = pd.to_numeric(work["radius"], errors="coerce").to_numpy(dtype=np.float64)
    radius = np.where(np.isfinite(radius), radius * SCALE_UM_PER_VOXEL, SCALE_UM_PER_VOXEL)
    ids = set(int(v) for v in work["rowId"].tolist())
    lines = [
        "# fly-assets skeleton",
        f"# dataset {DATASET}",
        f"# bodyId {int(body_id)}",
        "# units micrometres in the C3 scene frame (voxel * 0.008, then axes and offset)",
    ]
    for i, rec in enumerate(work.itertuples(index=False)):
        parent = int(rec.link)
        if parent not in ids:
            parent = -1
        x, y, z = scene[i]
        lines.append(
            f"{int(rec.rowId)} 0 {_fmt(x)} {_fmt(y)} {_fmt(z)} {_fmt(radius[i])} {parent}"
        )
    return "\n".join(lines) + "\n"
