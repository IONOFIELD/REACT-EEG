# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""somata.bin layout, C3 schema, and a cache built from in-memory rows."""

import json

import numpy as np
import pandas as pd
import pytest

from fly_assets.cache import C3_MANIFEST, SOMATA_BIN, build_cache, verify_cache
from fly_assets.meshes import decimate, glb_face_count, mesh_from_occupancy, write_glb
from fly_assets.schemautil import repo_root, validate
from fly_assets.somata import DTYPE_BYTES, block_span, build_somata, read_somata
from fly_assets.transform import SCENE_AXES, SCALE_UM_PER_VOXEL, inverse_axes, voxels_to_scene

BIG = 2**32 + 7


def neuron_frame():
    return pd.DataFrame(
        [
            {
                "bodyId": 12,
                "roiInfo": {"GNG": {"pre": 2, "post": 2}, "OL(R)": {"pre": 8, "post": 8}},
                "x": 1000.0,
                "y": 0.0,
                "z": 0.0,
                "superclass": "descending_neuron",
            },
            {
                "bodyId": 10,
                "roiInfo": json.dumps({"GNG": {"pre": 1, "post": 2}, "SAD": {"pre": 0, "post": 0}}),
                # Nonzero on every axis so the manifest check point exercises
                # scale (×0.008), axis order (+x, −z, +y) and the sign flip.
                "x": 5000.0,
                "y": 2500.0,
                "z": 10000.0,
                "superclass": "sensory",
            },
            {
                "bodyId": BIG,
                "roiInfo": {"GNG": {"pre": 4, "post": 1}},
                "x": 0.0,
                "y": 500.0,
                "z": 0.0,
                "superclass": "",
            },
            {
                "bodyId": 11,
                "roiInfo": "not-json",
                "x": None,
                "y": None,
                "z": None,
                "superclass": None,
            },
        ]
    )


def test_contract_worked_point():
    # INTERFACES.md: (50000, 30000, 20000) vox → (400, 240, 160) µm
    # → +x−z+y → (400, −160, 240) → minus (300, 200, 150) → (100, −360, 90).
    got = voxels_to_scene([50000, 30000, 20000], [300, 200, 150], "+x-z+y")
    assert got.tolist() == [100, -360, 90]


def test_scene_frame_inverts_and_centres():
    voxels = np.array([[0.0, 0.0, 0.0], [1000.0, 0.0, 0.0], [0.0, 500.0, 0.0]])
    packed = build_somata(
        pd.DataFrame(
            {
                "bodyId": [1, 2, 3],
                "x": voxels[:, 0],
                "y": voxels[:, 1],
                "z": voxels[:, 2],
                "superclass": ["sensory", None, "sensory"],
            }
        ),
        SCENE_AXES,
    )
    assert packed["axes"] == "+x-z+y"
    assert packed["n"] == 3
    # N = 3 is odd: xyz is 36 bytes, uint64 starts at the next multiple of 8.
    assert packed["blocks"][1]["offset"] == 40
    assert packed["blocks"][1]["offset"] % 8 == 0
    assert len(packed["bytes"]) == 67
    viewed = read_somata(packed["bytes"], packed["blocks"])
    assert viewed["bodyId"].tolist() == [1, 2, 3]
    assert viewed["superclassIdx"].tolist() == [0, 255, 0]
    scene = voxels_to_scene(voxels, packed["offset"], SCENE_AXES)
    assert np.allclose(viewed["xyz"], scene.astype(np.float32))
    back = inverse_axes(scene + np.array(packed["offset"]), SCENE_AXES) / SCALE_UM_PER_VOXEL
    assert np.allclose(back, voxels)


def test_cache_roundtrip_validates_and_hides_nothing(tmp_path):
    summary = build_cache(
        tmp_path,
        neuron_frame(),
        ["GNG", "SAD"],
        built_at="2026-12-10T00:00:00Z",
    )
    assert summary["rows"] == 3
    assert summary["skippedRoiInfo"] == 1
    assert summary["somata"] == 3
    assert summary["columns"] == ["bodyId", "roi", "pre", "post"]
    assert verify_cache(tmp_path) == []
    manifest = json.loads((tmp_path / C3_MANIFEST).read_text(encoding="utf-8"))
    validate("manifest", manifest)
    assert manifest["dataset"] == "male-cns:v1.0"
    assert manifest["transform"]["scale"] == 0.008
    assert manifest["transform"]["axes"] == "+x-z+y"
    assert manifest["somata"]["bytes"] == block_span(manifest["somata"]["blocks"])
    assert manifest["assetsManifestDigest"] == summary["assetsManifestDigest"]
    blob = (tmp_path / SOMATA_BIN).read_bytes()
    viewed = read_somata(blob, manifest["somata"]["blocks"])
    assert viewed["bodyId"].tolist() == [10, 12, BIG]
    assert int(viewed["bodyId"][-1]) == BIG
    table = pd.read_parquet(tmp_path / "roi_synapses.parquet")
    assert table["roi"].tolist() == ["GNG", "GNG", "GNG"]
    assert "OL(R)" not in set(table["roi"])
    # The credential string must not appear even if a caller stuffed it into a field.
    raw = b"".join(path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())
    assert b"unit-test-token" not in raw


def test_published_example_bytes_match_its_blocks():
    # assets/2 corrected the old example, which claimed bytes 32 for blocks that end at 42.
    example = json.loads(
        (repo_root() / "contracts" / "examples" / "c3-manifest.json").read_text(encoding="utf-8")
    )
    span = block_span(example["somata"]["blocks"])
    assert span == 42
    assert example["somata"]["bytes"] == 42


def test_transform_check_matches_formula(tmp_path):
    build_cache(tmp_path, neuron_frame(), ["GNG", "SAD"], built_at="2026-12-10T00:00:00Z")
    manifest = json.loads((tmp_path / C3_MANIFEST).read_text(encoding="utf-8"))
    check = manifest["transform"]["check"]
    # Lowest bodyId with a finite soma is 10, at (5000, 2500, 10000).
    # scene = axes(voxel * 0.008) - bbox centre = (20, -40, 10).
    assert check["voxel"] == [5000.0, 2500.0, 10000.0]
    assert check["sceneUm"] == [20.0, -40.0, 10.0]
    got = voxels_to_scene(
        np.asarray([check["voxel"]], dtype=np.float64),
        manifest["transform"]["offset"],
        manifest["transform"]["axes"],
    )[0]
    assert max(abs(float(a) - float(b)) for a, b in zip(got, check["sceneUm"])) <= 1e-6
    assert verify_cache(tmp_path) == []


def test_wrong_check_point_is_reported(tmp_path):
    # scene y is nonzero here, so flipping its sign is outside 1e-6 µm.
    frame = pd.DataFrame(
        [
            {
                "bodyId": 5,
                "roiInfo": {"GNG": {"pre": 1, "post": 1}},
                "x": 0.0,
                "y": 0.0,
                "z": 1000.0,
                "superclass": "sensory",
            },
            {
                "bodyId": 6,
                "roiInfo": {"GNG": {"pre": 1, "post": 0}},
                "x": 0.0,
                "y": 0.0,
                "z": 0.0,
                "superclass": "sensory",
            },
        ]
    )
    build_cache(tmp_path, frame, ["GNG"], built_at="2026-12-10T00:00:00Z")
    path = tmp_path / C3_MANIFEST
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["transform"]["check"]["sceneUm"][1] = -manifest["transform"]["check"]["sceneUm"][1]
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    problems = verify_cache(tmp_path)
    assert any("transform.check" in problem for problem in problems), problems


def test_somata_bytes_cover_aligned_blocks(tmp_path):
    """Same rule as contracts/tests somata_problems(): bytes >= end, offsets aligned."""
    build_cache(tmp_path, neuron_frame(), ["GNG", "SAD"], built_at="2026-12-10T00:00:00Z")
    manifest = json.loads((tmp_path / C3_MANIFEST).read_text(encoding="utf-8"))
    blocks = manifest["somata"]["blocks"]
    spans = []
    for block in blocks:
        size = DTYPE_BYTES[block["dtype"]]
        assert block["offset"] % size == 0
        spans.append((block["offset"], block["offset"] + block["count"] * block["components"] * size))
    spans.sort()
    for (start, end), (next_start, _) in zip(spans, spans[1:]):
        assert next_start >= end
    assert len({block["count"] for block in blocks}) == 1
    assert manifest["somata"]["bytes"] >= block_span(blocks)


def test_mesh_budget_and_glb(tmp_path):
    mask = np.ones((3, 3, 3), dtype=bool)
    vertices, faces = mesh_from_occupancy(mask)
    assert len(mesh_from_occupancy(np.ones((1, 1, 1), dtype=bool))[1]) == 12
    reduced_v, reduced_f = decimate(vertices, faces, max_faces=20)
    assert 0 < len(reduced_f) <= 20
    path = tmp_path / "rois" / "GNG.glb"
    assert write_glb(path, reduced_v, reduced_f) == len(reduced_f)
    assert glb_face_count(path) == len(reduced_f)
    side = path.with_suffix(".json")
    side.write_text(json.dumps({"name": "GNG", "primary": True}) + "\n", encoding="utf-8")
    summary = build_cache(tmp_path, neuron_frame(), ["GNG", "SAD"], built_at="2026-12-10T00:00:00Z")
    manifest = json.loads((tmp_path / C3_MANIFEST).read_text(encoding="utf-8"))
    assert manifest["rois"][0]["name"] == "GNG"
    assert manifest["rois"][0]["faces"] == len(reduced_f)
    assert manifest["rois"][0]["primary"] is True
    assert manifest["rois"][0]["mesh"] == "rois/GNG.glb"
    validate("manifest", manifest)
    assert summary["rows"] == 3


def test_empty_table_is_not_written(tmp_path):
    frame = pd.DataFrame(
        [{"bodyId": 1, "roiInfo": {"GNG": {"pre": 0, "post": 0}}, "x": 1, "y": 1, "z": 1, "superclass": "sensory"}]
    )
    with pytest.raises(ValueError, match="not written"):
        build_cache(tmp_path, frame, ["GNG"])
    assert not (tmp_path / "roi_synapses.parquet").exists()
