# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""``somata.bin`` struct-of-arrays, little-endian.

Layout, in order: ``xyz float32[N×3]``, pad to 8 bytes, ``bodyId uint64[N]``,
``superclassIdx uint8[N]`` (255 = unknown). Padding keeps the uint64 view
aligned when N is odd (N×12 is then 4 mod 8). Row order is bodyId ascending.
Neurons with no finite soma position are omitted; C1 ``somaIndex`` is null for
those. The debrief's "order = units order" is not the contract: units point at
this file by ``somaIndex``.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from fly_assets.transform import SCENE_AXES, bbox_center_offset, voxels_to_scene

UNKNOWN_SUPERCLASS = 255
DTYPE_BYTES = {
    "float32": 4,
    "uint8": 1,
    "uint16": 2,
    "uint32": 4,
    "uint64": 8,
    "int32": 4,
}


def block_span(blocks: list[dict]) -> int:
    end = 0
    for block in blocks:
        width = DTYPE_BYTES[block["dtype"]]
        end = max(end, int(block["offset"]) + int(block["count"]) * int(block["components"]) * width)
    return end


def pack_somata(xyz_f32: np.ndarray, body_ids: np.ndarray, superclass_idx: np.ndarray) -> tuple[bytes, list[dict]]:
    n = int(len(body_ids))
    if xyz_f32.shape != (n, 3) or len(superclass_idx) != n:
        raise ValueError("somata arrays disagree on N")
    xyz_nbytes = n * 3 * 4
    body_offset = (xyz_nbytes + 7) & ~7
    body_nbytes = n * 8
    superclass_offset = body_offset + body_nbytes
    total = superclass_offset + n
    buf = bytearray(total)
    xyz_le = np.ascontiguousarray(xyz_f32, dtype="<f4")
    body_le = np.ascontiguousarray(body_ids, dtype="<u8")
    superclass_le = np.ascontiguousarray(superclass_idx, dtype="u1")
    buf[0:xyz_nbytes] = xyz_le.tobytes()
    buf[body_offset:body_offset + body_nbytes] = body_le.tobytes()
    buf[superclass_offset:superclass_offset + n] = superclass_le.tobytes()
    blocks = [
        {"name": "xyz", "dtype": "float32", "offset": 0, "count": n, "components": 3},
        {"name": "bodyId", "dtype": "uint64", "offset": int(body_offset), "count": n, "components": 1},
        {
            "name": "superclassIdx",
            "dtype": "uint8",
            "offset": int(superclass_offset),
            "count": n,
            "components": 1,
        },
    ]
    for block in blocks:
        if block["offset"] % DTYPE_BYTES[block["dtype"]] != 0:
            raise ValueError(f"{block['name']} offset {block['offset']} is not aligned")
    if block_span(blocks) != total or len(buf) != total:
        raise ValueError("somata buffer size does not match its blocks")
    return bytes(buf), blocks


def superclass_index(names: list[str | None]) -> tuple[list[str], np.ndarray]:
    known = sorted({name for name in names if isinstance(name, str) and name.strip()})
    if len(known) > UNKNOWN_SUPERCLASS:
        raise ValueError(f"{len(known)} superclasses do not fit in uint8 with 255 reserved")
    index = {name: i for i, name in enumerate(known)}
    out = np.empty(len(names), dtype=np.uint8)
    for i, name in enumerate(names):
        out[i] = index[name] if isinstance(name, str) and name in index else UNKNOWN_SUPERCLASS
    return known, out


def _finite_soma_frame(frame: pd.DataFrame) -> pd.DataFrame:
    needed = {"bodyId", "x", "y", "z"}
    if not needed.issubset(frame.columns):
        raise ValueError(f"soma table needs {sorted(needed)}")
    work = frame.loc[:, ["bodyId", "x", "y", "z"] + (["superclass"] if "superclass" in frame.columns else [])].copy()
    if "superclass" not in work.columns:
        work["superclass"] = None
    coords = work[["x", "y", "z"]].apply(pd.to_numeric, errors="coerce")
    keep = np.isfinite(coords.to_numpy(dtype=np.float64)).all(axis=1)
    work = work.loc[keep].copy()
    work[["x", "y", "z"]] = coords.loc[keep]
    work["bodyId"] = work["bodyId"].astype("int64")
    if work["bodyId"].duplicated().any():
        raise ValueError("duplicate bodyId in soma table")
    if (work["bodyId"] < 1).any():
        raise ValueError("soma bodyId must be positive")
    return work.sort_values("bodyId", kind="mergesort").reset_index(drop=True)


def build_somata(frame: pd.DataFrame, axes: str = SCENE_AXES) -> dict:
    """Return bytes, blocks, names, offset, and the bodyId order (somaIndex)."""
    work = _finite_soma_frame(frame)
    if work.empty:
        raise ValueError("no finite soma positions; somata.bin not written")
    voxels = work[["x", "y", "z"]].to_numpy(dtype=np.float64)
    offset = bbox_center_offset(voxels, axes)
    scene = voxels_to_scene(voxels, offset, axes).astype("<f4")
    names_in = [None if pd.isna(v) else str(v) for v in work["superclass"].tolist()]
    names, idx = superclass_index(names_in)
    body = work["bodyId"].to_numpy(dtype=np.int64)
    # int64 bodyIds that do not fit in uint64 cannot occur for non-negative values.
    blob, blocks = pack_somata(scene, body.astype(np.uint64, copy=False), idx)
    return {
        "bytes": blob,
        "blocks": blocks,
        "superclasses": names,
        "offset": offset,
        "axes": axes,
        "bodyIds": body,
        "n": int(len(body)),
        # Raw voxels of row 0, the lowest bodyId that has a finite soma.
        "checkVoxel": [float(v) for v in voxels[0]],
    }


def read_somata(blob: bytes, blocks: list[dict]) -> dict:
    """View a packed buffer. Used by tests and ``check``."""
    by_name = {block["name"]: block for block in blocks}
    xyz_b, body_b, sc_b = by_name["xyz"], by_name["bodyId"], by_name["superclassIdx"]
    n = int(xyz_b["count"])
    xyz = np.frombuffer(blob, dtype="<f4", count=n * 3, offset=int(xyz_b["offset"])).reshape(n, 3)
    body = np.frombuffer(blob, dtype="<u8", count=n, offset=int(body_b["offset"]))
    superclass = np.frombuffer(blob, dtype="u1", count=n, offset=int(sc_b["offset"]))
    return {"xyz": xyz.copy(), "bodyId": body.copy(), "superclassIdx": superclass.copy()}
