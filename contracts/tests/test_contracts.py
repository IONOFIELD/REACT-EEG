# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Contract checks (M0): every schema is a valid draft 2020-12 schema, every example validates
against the definition index.json names, and known-bad payloads are rejected.

Run:  python -m pytest contracts/tests -q      (needs: jsonschema>=4.18)
"""
import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in (ROOT / "schemas").glob("*.json")}
INDEX = json.loads((ROOT / "examples" / "index.json").read_text(encoding="utf-8"))


def validator(schema_file, definition=None):
    schema = SCHEMAS[schema_file]
    if definition:
        schema = {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": f"#/$defs/{definition}"}
    return Draft202012Validator(schema)


def example(name):
    return json.loads((ROOT / "examples" / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", sorted(SCHEMAS))
def test_schema_is_valid(name):
    Draft202012Validator.check_schema(SCHEMAS[name])


def test_every_example_is_indexed():
    on_disk = {p.name for p in (ROOT / "examples").glob("*.json")} - {"index.json"}
    assert on_disk == {e["example"] for e in INDEX}


@pytest.mark.parametrize("entry", INDEX, ids=lambda e: e["example"])
def test_example_validates(entry):
    errors = list(validator(entry["schema"], entry["def"]).iter_errors(example(entry["example"])))
    assert not errors, [e.message for e in errors]


BAD = [
    # (schema, def, example, mutation, why)
    ("c1-sim.schema.json", "jobRequest", "c1-job-request.json", lambda d: d.update(schemaVersion="sim-job/2"), "unknown version"),
    ("c1-sim.schema.json", "jobRequest", "c1-job-request.json", lambda d: d.pop("stimulus"), "custom without stimulus"),
    ("c1-sim.schema.json", "jobRequest", "c1-job-request.json", lambda d: d.update(dtMs=0.2), "dt FLYCNS never ran"),
    ("c1-sim.schema.json", "jobRequest", "c1-job-request.json", lambda d: d["stimulus"].pop("types"), "stimulus selects nothing"),
    ("c1-sim.schema.json", "jobRequest", "c1-job-request.json", lambda d: d["record"].pop("roi"), "roi mode without rois"),
    ("c1-sim.schema.json", "jobStatus", "c1-job-status.json", lambda d: d.update(progress=1.5), "progress > 1"),
    ("c1-sim.schema.json", "units", "c1-units.json", lambda d: d[0].pop("somaIndex"), "unit without somaIndex"),
    ("c1-sim.schema.json", "embedRequest", "c1ml-embed-request.json", lambda d: d.update(windowSec=10), "UBM windows are 8 s"),
    ("c2-sim-sidecar.schema.json", None, "c2-sim-sidecar.json", lambda d: d["simulation"].update(kind="RECORDED"), "not marked SIMULATED"),
    ("c2-sim-sidecar.schema.json", None, "c2-sim-sidecar.json", lambda d: d["simulation"].pop("notice"), "no proxy notice"),
    ("c2-sim-sidecar.schema.json", None, "c2-sim-sidecar.json", lambda d: d["simulation"]["channels"][0].update(label="GNG"), "label without ROI prefix"),
    ("c2-sim-sidecar.schema.json", None, "c2-sim-sidecar.json", lambda d: d["simulation"]["channels"][0].update(label="ROI ABCDEFGHIJKLM"), "label over 16 chars"),
    ("c3-assets.schema.json", "manifest", "c3-manifest.json", lambda d: d["transform"].update(scale=0.004), "wrong voxel size"),
    ("c3-assets.schema.json", "manifest", "c3-manifest.json", lambda d: d["somata"]["blocks"][1].update(dtype="float64"), "dtype not allowed"),
    ("c3-assets.schema.json", "manifest", "c3-manifest.json", lambda d: d.update(schemaVersion="assets/1"), "old assets/1 version"),
    ("c3-assets.schema.json", "manifest", "c3-manifest.json", lambda d: d.update(dataManifestDigest=d.pop("assetsManifestDigest")), "old digest name"),
    ("c3-assets.schema.json", "manifest", "c3-manifest.json", lambda d: d["transform"].update(axes="+x+y+z"), "other axis order"),
    ("c3-assets.schema.json", "manifest", "c3-manifest.json", lambda d: d["transform"].pop("check"), "transform without check point"),
    ("c3-assets.schema.json", "synapses", "c3-synapses.json", lambda d: d.update(schemaVersion="assets/1"), "synapses at assets/1"),
    ("c4-sim-clock.schema.json", None, "c4-clock.json", lambda d: d.update(source="both"), "unknown source"),
    ("c4-sim-clock.schema.json", None, "c4-clock.json", lambda d: d.pop("seq"), "no seq"),
]


@pytest.mark.parametrize("schema,definition,name,mutate,why", BAD, ids=[b[-1] for b in BAD])
def test_bad_payload_rejected(schema, definition, name, mutate, why):
    d = copy.deepcopy(example(name))
    mutate(d)
    assert list(validator(schema, definition).iter_errors(d)), f"accepted a payload with: {why}"


# ── C3 arithmetic JSON Schema cannot express ─────────────────────────────────────────────────────
DTYPE_BYTES = {"float32": 4, "uint8": 1, "uint16": 2, "uint32": 4, "uint64": 8, "int32": 4}
AXIS = {"x": 0, "y": 1, "z": 2}


def somata_problems(manifest):
    """[] if somata.blocks fit in somata.bytes, are aligned, do not overlap and agree on N."""
    som, out = manifest["somata"], []
    spans = []
    for b in som["blocks"]:
        size = DTYPE_BYTES[b["dtype"]]
        if b["offset"] % size:
            out.append(f"{b['name']} offset {b['offset']} not aligned to {size}")
        spans.append((b["offset"], b["offset"] + b["count"] * b["components"] * size, b["name"]))
    spans.sort()
    for (s0, e0, n0), (s1, _, n1) in zip(spans, spans[1:]):
        if s1 < e0:
            out.append(f"{n0} and {n1} overlap")
    if spans and som["bytes"] < spans[-1][1]:
        out.append(f"bytes {som['bytes']} < end of last block {spans[-1][1]}")
    if len({b["count"] for b in som["blocks"]}) != 1:
        out.append("blocks disagree on N")
    want = {"xyz": ("float32", 3), "bodyId": ("uint64", 1), "superclassIdx": ("uint8", 1)}
    for b in som["blocks"]:
        if (b["dtype"], b["components"]) != want[b["name"]]:
            out.append(f"{b['name']} must be {want[b['name']]}")
    return out


def to_scene(voxel, transform):
    """scene_um = axes(voxel * scale) - offset; offset in scene µm, applied after the permutation."""
    um = [v * transform["scale"] for v in voxel]
    ax = transform["axes"]
    scene = [(1 if ax[i] == "+" else -1) * um[AXIS[ax[i + 1]]] for i in (0, 2, 4)]
    return [p - o for p, o in zip(scene, transform["offset"])]


def transform_problems(manifest):
    t = manifest["transform"]
    got = to_scene(t["check"]["voxel"], t)
    if max(abs(a - b) for a, b in zip(got, t["check"]["sceneUm"])) > 1e-6:
        return [f"check.sceneUm {t['check']['sceneUm']} != axes(voxel*scale) - offset = {got}"]
    return []


def test_example_manifest_arithmetic():
    m = example("c3-manifest.json")
    assert somata_problems(m) == []
    assert transform_problems(m) == []


def test_formula_on_a_hand_worked_point():
    # (50000, 30000, 20000) vox -> (400, 240, 160) µm -> +x-z+y -> (400, -160, 240) -> minus (300, 200, 150)
    t = {"scale": 0.008, "axes": "+x-z+y", "offset": [300.0, 200.0, 150.0]}
    assert to_scene([50000, 30000, 20000], t) == pytest.approx([100.0, -360.0, 90.0])


ARITH_BAD = [
    (lambda m: m["somata"].update(bytes=32), "< end of last block"),                       # the old example's error
    (lambda m: m["somata"]["blocks"][1].update(offset=28), "not aligned"),
    (lambda m: m["somata"]["blocks"][2].update(offset=30), "overlap"),
    (lambda m: m["somata"]["blocks"][2].update(count=3), "disagree on N"),
    (lambda m: m["somata"]["blocks"][1].update(dtype="uint32"), "must be"),
]


@pytest.mark.parametrize("mutate,msg", ARITH_BAD, ids=[b[1] for b in ARITH_BAD])
def test_bad_somata_layout_caught(mutate, msg):
    m = copy.deepcopy(example("c3-manifest.json"))
    mutate(m)
    assert any(msg in p for p in somata_problems(m)), somata_problems(m)


@pytest.mark.parametrize("mutate", [
    lambda t: t.update(offset=[150.0, 200.0, 300.0]),                            # offset in source order
    lambda t: t["check"].update(sceneUm=[100.0, 360.0, 90.0]),                    # sign of the flipped axis
    lambda t: t["check"].update(sceneUm=[-200.0, -560.0, -60.0]),                 # offset added in voxel/source frame
])
def test_bad_transform_check_caught(mutate):
    m = copy.deepcopy(example("c3-manifest.json"))
    mutate(m["transform"])
    assert transform_problems(m)
