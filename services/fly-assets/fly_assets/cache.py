# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Write and check the on-disk cache.

``MANIFEST.json`` is the FLYCNS-style row-hash record for ``roi_synapses.parquet``.
``c3-manifest.json`` is the document served at ``GET /v1/assets/manifest``.
Its ``assetsManifestDigest`` is the sha256 of the raw bytes of the ``MANIFEST.json``
written next to ``roi_synapses.parquet``, not the FLYCNS data/MANIFEST.json;
that is C2 simulation.dataManifestDigest.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from fly_assets import BUILDER_NAME, DATASET, SCHEMA_VERSION, __version__
from fly_assets.meshes import glb_face_count
from fly_assets.roi_table import COLUMNS, rows_from_roiinfo, write_roi_parquet
from fly_assets.rowhash import ALGORITHM, file_sha256, fingerprint_parquet
from fly_assets.schemautil import validate
from fly_assets.somata import DTYPE_BYTES, block_span, build_somata, read_somata
from fly_assets.transform import SCALE_UM_PER_VOXEL, SCENE_AXES, voxels_to_scene

ROI_PARQUET = "roi_synapses.parquet"
SOMATA_BIN = "somata.bin"
DATA_MANIFEST = "MANIFEST.json"
C3_MANIFEST = "c3-manifest.json"
PRIMARY_ROIS = "primary_rois.json"

CONNECTOME_LICENSE = (
    "MaleCNS v1.0 CC-BY 4.0 (https://creativecommons.org/licenses/by/4.0/) - cite Berg et al. 2026, Cell 189:5504"
)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def soma_inputs(frame: pd.DataFrame) -> pd.DataFrame:
    """Flatten neuPrint ``somaLocation`` into x, y, z columns when present."""
    work = frame.copy()
    if "somaLocation" not in work.columns:
        return work
    xs, ys, zs = [], [], []
    for value in work["somaLocation"].tolist():
        coords = _soma_coordinates(value)
        if coords is None:
            xs.append(np.nan)
            ys.append(np.nan)
            zs.append(np.nan)
        else:
            xs.append(coords[0])
            ys.append(coords[1])
            zs.append(coords[2])
    work["x"] = xs
    work["y"] = ys
    work["z"] = zs
    return work


def _soma_coordinates(value):
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
    if isinstance(value, dict) and "coordinates" in value:
        value = value["coordinates"]
    if isinstance(value, (list, tuple)) and len(value) == 3:
        if any(item is None or (isinstance(item, float) and np.isnan(item)) for item in value):
            return None
        try:
            return [float(value[0]), float(value[1]), float(value[2])]
        except (TypeError, ValueError):
            return None
    return None


def _roi_entries(cache: Path) -> list[dict]:
    roi_dir = cache / "rois"
    if not roi_dir.is_dir():
        return []
    entries = []
    for glb in sorted(roi_dir.glob("*.glb")):
        side = glb.with_suffix(".json")
        if not side.is_file():
            raise ValueError(f"{glb.name} has no sidecar naming its primary flag")
        meta = json.loads(side.read_text(encoding="utf-8"))
        name = str(meta["name"])
        if glb.name != f"{name}.glb":
            raise ValueError(f"{glb.name} does not match sidecar name {name!r}")
        entries.append(
            {
                "name": name,
                "mesh": f"rois/{glb.name}",
                "faces": glb_face_count(glb),
                "sha256": file_sha256(glb),
                "primary": bool(meta["primary"]),
            }
        )
    return entries


def _check_point(somata: dict) -> dict:
    """First somata.bin row: raw voxels, and scene µm from the float64 formula."""
    voxel = [float(v) for v in somata["checkVoxel"]]
    scene = voxels_to_scene(
        np.asarray([voxel], dtype=np.float64), somata["offset"], somata["axes"]
    )[0]
    return {"voxel": voxel, "sceneUm": [float(v) for v in scene]}


def _c3_manifest(cache: Path, somata: dict, assets_manifest_sha: str, built_at: str) -> dict:
    manifest = {
        "schemaVersion": SCHEMA_VERSION,
        "dataset": DATASET,
        "assetsManifestDigest": assets_manifest_sha,
        "builtAt": built_at,
        "builder": {"name": BUILDER_NAME, "version": __version__},
        "transform": {
            "scale": SCALE_UM_PER_VOXEL,
            "offset": list(somata["offset"]),
            "axes": somata["axes"],
            "check": _check_point(somata),
        },
        "superclasses": list(somata["superclasses"]),
        "somata": {
            "path": SOMATA_BIN,
            "bytes": len(somata["bytes"]),
            "sha256": file_sha256(cache / SOMATA_BIN),
            "blocks": somata["blocks"],
        },
        "rois": _roi_entries(cache),
        "licenses": {"connectome": CONNECTOME_LICENSE},
    }
    validate("manifest", manifest)
    return manifest


def build_cache(cache: Path, frame: pd.DataFrame, primary, built_at: str | None = None) -> dict:
    """Write the parquet, somata.bin, both manifests. Does not touch the network."""
    if built_at is None:
        built_at = _now()
    primary_list = sorted({str(name) for name in primary})
    neurons = soma_inputs(frame)
    roi_frame, stats = rows_from_roiinfo(
        zip(neurons["bodyId"].tolist(), neurons["roiInfo"].tolist()),
        primary_list,
    )
    if roi_frame.empty:
        raise ValueError(
            "no primary-ROI rows with a nonzero count; "
            "roi_synapses.parquet was not written (an empty file is not a stand-in for MaleCNS)"
        )
    # Pack somata before creating files so a missing soma cloud does not leave a half cache.
    somata = build_somata(neurons, SCENE_AXES)
    cache.mkdir(parents=True, exist_ok=True)
    parquet_path = cache / ROI_PARQUET
    write_roi_parquet(roi_frame, parquet_path)
    (cache / SOMATA_BIN).write_bytes(somata["bytes"])
    _write_json(cache / PRIMARY_ROIS, {"primaryRois": primary_list})
    finger = fingerprint_parquet(parquet_path)
    provenance = {
        "algorithm": ALGORITHM,
        "pandas": pd.__version__,
        "dataset": f"{DATASET} (neuprint.janelia.org)",
        "written_at": built_at,
        "somataOrder": "bodyId ascending; neurons without a finite somaLocation are omitted",
        "coordinateSpace": (
            "scene_um = axes(voxel * 0.008) - offset; "
            "offset is the scene-frame bounding-box centre of the somata"
        ),
        "files": {
            ROI_PARQUET: {**finger, "sha256": file_sha256(parquet_path)},
        },
        "somata.bin": {
            "sha256": file_sha256(cache / SOMATA_BIN),
            "rows": somata["n"],
            "bytes": len(somata["bytes"]),
        },
    }
    manifest_path = cache / DATA_MANIFEST
    _write_json(manifest_path, provenance)
    data_sha = file_sha256(manifest_path)
    c3 = _c3_manifest(cache, somata, data_sha, built_at)
    _write_json(cache / C3_MANIFEST, c3)
    problems = verify_cache(cache)
    if problems:
        raise ValueError("cache failed its own check: " + "; ".join(problems))
    return {
        "rows": stats["rows"],
        "neurons": stats["neurons"],
        "neuronsWithRows": stats["neuronsWithRows"],
        "skippedRoiInfo": stats["skippedRoiInfo"],
        "somata": somata["n"],
        "rowDigest": finger["digest"],
        "parquetSha256": provenance["files"][ROI_PARQUET]["sha256"],
        "somataSha256": provenance["somata.bin"]["sha256"],
        "somataBytes": len(somata["bytes"]),
        "assetsManifestDigest": data_sha,
        "sums": finger["sums"],
        "columns": list(COLUMNS),
        "builtAt": built_at,
        "offset": somata["offset"],
        "axes": somata["axes"],
    }


def verify_cache(cache: Path) -> list[str]:
    """Return human-readable problems. Empty means the cache matches its manifests."""
    problems: list[str] = []
    parquet_path = cache / ROI_PARQUET
    manifest_path = cache / DATA_MANIFEST
    c3_path = cache / C3_MANIFEST
    somata_path = cache / SOMATA_BIN
    for path in (parquet_path, manifest_path, c3_path, somata_path):
        if not path.is_file():
            problems.append(f"missing {path.name}")
    if problems:
        return problems
    provenance = json.loads(manifest_path.read_text(encoding="utf-8"))
    pinned = provenance.get("files", {}).get(ROI_PARQUET, {})
    finger = fingerprint_parquet(parquet_path)
    if finger["digest"] != pinned.get("digest"):
        problems.append("roi_synapses.parquet row digest does not match MANIFEST.json")
    if finger["rows"] != pinned.get("rows") or finger["columns"] != pinned.get("columns"):
        problems.append("roi_synapses.parquet shape does not match MANIFEST.json")
    if finger["sums"] != pinned.get("sums"):
        problems.append("roi_synapses.parquet column sums do not match MANIFEST.json")
    if file_sha256(parquet_path) != pinned.get("sha256"):
        problems.append("roi_synapses.parquet sha256 does not match MANIFEST.json")
    frame = pd.read_parquet(parquet_path)
    if list(frame.columns) != list(COLUMNS):
        problems.append(f"columns are {list(frame.columns)}")
    if str(frame["bodyId"].dtype) != "int64" or str(frame["pre"].dtype) != "int32" or str(frame["post"].dtype) != "int32":
        problems.append(
            f"dtypes bodyId={frame['bodyId'].dtype} pre={frame['pre'].dtype} post={frame['post'].dtype}"
        )
    if ((frame["pre"] == 0) & (frame["post"] == 0)).any():
        problems.append("parquet contains a zero-count row")
    if not frame.sort_values(["bodyId", "roi"], kind="mergesort").reset_index(drop=True).equals(frame):
        problems.append("parquet is not sorted by bodyId, roi")
    primary_path = cache / PRIMARY_ROIS
    if primary_path.is_file():
        allowed = set(json.loads(primary_path.read_text(encoding="utf-8"))["primaryRois"])
        extra = sorted(set(frame["roi"].astype(str)) - allowed)
        if extra:
            problems.append(f"rois not in the primary set: {extra[:8]}")
    c3 = json.loads(c3_path.read_text(encoding="utf-8"))
    try:
        validate("manifest", c3)
    except ValueError as exc:
        problems.append(str(exc))
    if c3.get("assetsManifestDigest") != file_sha256(manifest_path):
        problems.append("assetsManifestDigest is not the sha256 of MANIFEST.json")
    transform = c3.get("transform") or {}
    check = transform.get("check") or {}
    voxel, scene_um = check.get("voxel"), check.get("sceneUm")
    if not (
        isinstance(voxel, list) and isinstance(scene_um, list) and len(voxel) == 3 and len(scene_um) == 3
    ):
        problems.append("transform.check is missing voxel or sceneUm")
    else:
        got = voxels_to_scene(
            np.asarray([voxel], dtype=np.float64), transform["offset"], transform["axes"]
        )[0]
        if max(abs(float(a) - float(b)) for a, b in zip(got, scene_um)) > 1e-6:
            problems.append(
                "transform.check sceneUm "
                f"{scene_um} != axes(voxel*0.008)-offset {[float(v) for v in got]}"
            )
    blob = somata_path.read_bytes()
    somata_meta = c3.get("somata", {})
    if somata_meta.get("bytes") != len(blob):
        problems.append(f"somata.bytes is {somata_meta.get('bytes')} but the file is {len(blob)} bytes")
    if somata_meta.get("sha256") != file_sha256(somata_path):
        problems.append("somata.sha256 does not match somata.bin")
    blocks = somata_meta.get("blocks", [])
    if block_span(blocks) != len(blob):
        problems.append(f"block span {block_span(blocks)} != file length {len(blob)}")
    for block in blocks:
        width = DTYPE_BYTES.get(block.get("dtype"))
        if width is None or int(block["offset"]) % width != 0:
            problems.append(f"block {block.get('name')} is not aligned for {block.get('dtype')}")
    try:
        viewed = read_somata(blob, blocks)
    except Exception as exc:  # noqa: BLE001 - report the read failure as a check problem
        problems.append(f"somata.bin is not readable: {exc}")
        return problems
    body = viewed["bodyId"]
    if len(body) > 1 and np.any(body[1:] < body[:-1]):
        problems.append("somata bodyId is not sorted ascending")
    if len(set(body.tolist())) != len(body):
        problems.append("somata bodyId values are not unique")
    if provenance.get("somata.bin", {}).get("sha256") != file_sha256(somata_path):
        problems.append("MANIFEST.json somata.bin sha256 does not match the file")
    return problems
