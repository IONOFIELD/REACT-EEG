# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Local mesh helpers. The GCS ROI volumes are not downloaded by ``build``.

Exposed-face extraction and vertex clustering are enough to prove a glTF
payload and a face budget. A real neuropil pull (``gs://flyem-male-cns/rois/``)
is a separate user-triggered step and is not invoked from here.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path

import numpy as np

_GLB_MAGIC = b"glTF"
_JSON_CHUNK = 0x4E4F534A
_BIN_CHUNK = 0x004E4942
# Outward quads for a voxel at (x, y, z), corners relative to that voxel.
_QUADS = {
    (1, 0, 0): ((1, 0, 0), (1, 0, 1), (1, 1, 1), (1, 1, 0)),
    (-1, 0, 0): ((0, 0, 0), (0, 1, 0), (0, 1, 1), (0, 0, 1)),
    (0, 1, 0): ((0, 1, 0), (1, 1, 0), (1, 1, 1), (0, 1, 1)),
    (0, -1, 0): ((0, 0, 0), (0, 0, 1), (1, 0, 1), (1, 0, 0)),
    (0, 0, 1): ((0, 0, 1), (0, 1, 1), (1, 1, 1), (1, 0, 1)),
    (0, 0, -1): ((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)),
}


def mesh_from_occupancy(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Triangles on the exposed faces of a boolean ``mask[x, y, z]``."""
    volume = np.asarray(mask, dtype=bool)
    verts: dict[tuple[int, int, int], int] = {}
    faces: list[tuple[int, int, int]] = []

    def vid(point: tuple[int, int, int]) -> int:
        index = verts.get(point)
        if index is None:
            index = len(verts)
            verts[point] = index
        return index

    xs, ys, zs = np.nonzero(volume)
    shape = volume.shape
    for x, y, z in zip(xs.tolist(), ys.tolist(), zs.tolist()):
        for (dx, dy, dz), corners in _QUADS.items():
            nx, ny, nz = x + dx, y + dy, z + dz
            if 0 <= nx < shape[0] and 0 <= ny < shape[1] and 0 <= nz < shape[2] and volume[nx, ny, nz]:
                continue
            ids = [vid((x + cx, y + cy, z + cz)) for cx, cy, cz in corners]
            faces.append((ids[0], ids[1], ids[2]))
            faces.append((ids[0], ids[2], ids[3]))
    out_v = np.zeros((len(verts), 3), dtype=np.float64)
    for point, index in verts.items():
        out_v[index] = point
    out_f = np.asarray(faces, dtype=np.int64).reshape((-1, 3)) if faces else np.zeros((0, 3), dtype=np.int64)
    return out_v, out_f


def _cluster(vertices: np.ndarray, faces: np.ndarray, cell: float) -> tuple[np.ndarray, np.ndarray]:
    keys = np.floor(vertices / cell).astype(np.int64)
    _, inverse = np.unique(keys, axis=0, return_inverse=True)
    n = int(inverse.max()) + 1 if len(inverse) else 0
    summed = np.zeros((n, 3), dtype=np.float64)
    counts = np.zeros(n, dtype=np.float64)
    np.add.at(summed, inverse, vertices)
    np.add.at(counts, inverse, 1.0)
    summed /= counts[:, None]
    remapped = inverse[faces]
    keep = (
        (remapped[:, 0] != remapped[:, 1])
        & (remapped[:, 1] != remapped[:, 2])
        & (remapped[:, 0] != remapped[:, 2])
    )
    remapped = remapped[keep]
    if len(remapped) == 0:
        return summed[:0], remapped.reshape((0, 3))
    canon = np.sort(remapped, axis=1)
    _, first = np.unique(canon, axis=0, return_index=True)
    remapped = remapped[np.sort(first)]
    used = np.unique(remapped)
    redirect = -np.ones(n, dtype=np.int64)
    redirect[used] = np.arange(len(used))
    return summed[used], redirect[remapped]


def decimate(vertices: np.ndarray, faces: np.ndarray, max_faces: int) -> tuple[np.ndarray, np.ndarray]:
    """Vertex clustering until the triangle count is at most ``max_faces``."""
    if max_faces < 1:
        raise ValueError("max_faces must be positive")
    vertices = np.asarray(vertices, dtype=np.float64)
    faces = np.asarray(faces, dtype=np.int64)
    if len(faces) <= max_faces:
        return vertices.copy(), faces.copy()
    extent = float(np.ptp(vertices, axis=0).max()) or 1.0
    lo, hi = extent / 1e6, extent
    best: tuple[np.ndarray, np.ndarray] | None = None
    for _ in range(28):
        mid = (lo + hi) / 2.0
        clustered_v, clustered_f = _cluster(vertices, faces, mid)
        if len(clustered_f) == 0 or len(clustered_f) > max_faces:
            lo = mid
            continue
        best = (clustered_v, clustered_f)
        hi = mid
    if best is None:
        raise ValueError(f"could not decimate {len(faces)} faces to {max_faces}")
    return best


def write_glb(path: Path, vertices: np.ndarray, faces: np.ndarray) -> int:
    """Write a glTF 2.0 binary with one POSITION mesh. Returns the triangle count."""
    xyz = np.ascontiguousarray(vertices, dtype="<f4")
    idx = np.ascontiguousarray(faces.reshape(-1), dtype="<u4")
    if xyz.ndim != 2 or xyz.shape[1] != 3:
        raise ValueError("vertices must be (N, 3)")
    if len(idx) % 3 != 0:
        raise ValueError("faces must be triangles")
    bin_blob = xyz.tobytes() + idx.tobytes()
    bin_pad = (4 - (len(bin_blob) % 4)) % 4
    bin_blob += b"\x00" * bin_pad
    vmin = [float(v) for v in xyz.min(axis=0)] if len(xyz) else [0.0, 0.0, 0.0]
    vmax = [float(v) for v in xyz.max(axis=0)] if len(xyz) else [0.0, 0.0, 0.0]
    gltf = {
        "asset": {"version": "2.0", "generator": "fly-assets"},
        "buffers": [{"byteLength": len(bin_blob) - bin_pad}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": int(xyz.nbytes), "target": 34962},
            {"buffer": 0, "byteOffset": int(xyz.nbytes), "byteLength": int(idx.nbytes), "target": 34963},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": int(len(xyz)),
                "type": "VEC3",
                "min": vmin,
                "max": vmax,
            },
            {"bufferView": 1, "componentType": 5125, "count": int(len(idx)), "type": "SCALAR"},
        ],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "nodes": [{"mesh": 0}],
        "scenes": [{"nodes": [0]}],
        "scene": 0,
    }
    payload = json.dumps(gltf, separators=(",", ":")).encode()
    payload += b" " * ((4 - (len(payload) % 4)) % 4)
    total = 12 + 8 + len(payload) + 8 + len(bin_blob)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(struct.pack("<4sII", _GLB_MAGIC, 2, total))
        handle.write(struct.pack("<II", len(payload), _JSON_CHUNK))
        handle.write(payload)
        handle.write(struct.pack("<II", len(bin_blob), _BIN_CHUNK))
        handle.write(bin_blob)
    return int(len(idx) // 3)


def read_glb_json(path: Path) -> dict:
    data = path.read_bytes()
    if data[:4] != _GLB_MAGIC:
        raise ValueError(f"{path} is not a glb")
    json_len = struct.unpack_from("<I", data, 12)[0]
    json_type = struct.unpack_from("<I", data, 16)[0]
    if json_type != _JSON_CHUNK:
        raise ValueError("glb JSON chunk missing")
    return json.loads(data[20:20 + json_len])


def glb_face_count(path: Path) -> int:
    doc = read_glb_json(path)
    index_accessor = doc["meshes"][0]["primitives"][0]["indices"]
    return int(doc["accessors"][index_accessor]["count"] // 3)
