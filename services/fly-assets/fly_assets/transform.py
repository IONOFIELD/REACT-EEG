# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""MaleCNS voxels (8 nm) to the C3 scene frame, in micrometres.

``scene = axes(voxel * 0.008) - offset``. ``offset`` is in scene micrometres
(the frame ``somata.bin`` stores), so a client inverts with
``voxel = inverse_axes(scene + offset) / 0.008``. The contract's parenthetical
``(p_vox * scale - offset)`` does not say which frame ``offset`` lives in;
subtracting a scene-frame offset after the permutation is the reading that
matches a manifest whose ``xyz`` values are already in scene micrometres.

``+x-z+y`` is the worked example in ``contracts/examples/c3-manifest.json``
and puts the volume into a Y-up frame. ``cascade_3d.py`` plots raw voxels and
does not apply this transform.
"""

from __future__ import annotations

import re

import numpy as np

SCALE_UM_PER_VOXEL = 0.008
SCENE_AXES = "+x-z+y"
_AXES_RE = re.compile(r"[+-][xyz][+-][xyz][+-][xyz]")
_INDEX = {"x": 0, "y": 1, "z": 2}


def parse_axes(axes: str) -> list[tuple[int, int]]:
    if not _AXES_RE.fullmatch(axes):
        raise ValueError(f"axes must look like '+x-z+y', got {axes!r}")
    parts = []
    for i in (0, 2, 4):
        sign = 1 if axes[i] == "+" else -1
        parts.append((sign, _INDEX[axes[i + 1]]))
    sources = [src for _, src in parts]
    if sorted(sources) != [0, 1, 2]:
        raise ValueError(f"axes must use each of x, y, z once, got {axes!r}")
    return parts


def apply_axes(points_um: np.ndarray, axes: str = SCENE_AXES) -> np.ndarray:
    points = np.asarray(points_um, dtype=np.float64)
    out = np.empty(points.shape, dtype=np.float64)
    for dest, (sign, src) in enumerate(parse_axes(axes)):
        out[..., dest] = sign * points[..., src]
    return out


def inverse_axes(points_scene: np.ndarray, axes: str = SCENE_AXES) -> np.ndarray:
    points = np.asarray(points_scene, dtype=np.float64)
    out = np.empty(points.shape, dtype=np.float64)
    for dest, (sign, src) in enumerate(parse_axes(axes)):
        out[..., src] = sign * points[..., dest]
    return out


def quantize_offset(offset) -> list[float]:
    """Six decimal places in micrometres (0.001 nm), well under one voxel."""
    out = []
    for value in offset:
        text = f"{float(value):.6f}"
        if text == "-0.000000":
            text = "0.000000"
        out.append(float(text))
    return out


def bbox_center_offset(voxels: np.ndarray, axes: str = SCENE_AXES) -> list[float]:
    scene = apply_axes(np.asarray(voxels, dtype=np.float64) * SCALE_UM_PER_VOXEL, axes)
    if scene.size == 0:
        raise ValueError("no positions to centre")
    center = (scene.min(axis=0) + scene.max(axis=0)) / 2.0
    return quantize_offset(center)


def voxels_to_scene(voxels: np.ndarray, offset, axes: str = SCENE_AXES) -> np.ndarray:
    scene = apply_axes(np.asarray(voxels, dtype=np.float64) * SCALE_UM_PER_VOXEL, axes)
    return scene - np.asarray(offset, dtype=np.float64)
