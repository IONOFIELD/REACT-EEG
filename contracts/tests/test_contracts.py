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
    ("c4-sim-clock.schema.json", None, "c4-clock.json", lambda d: d.update(source="both"), "unknown source"),
    ("c4-sim-clock.schema.json", None, "c4-clock.json", lambda d: d.pop("seq"), "no seq"),
]


@pytest.mark.parametrize("schema,definition,name,mutate,why", BAD, ids=[b[-1] for b in BAD])
def test_bad_payload_rejected(schema, definition, name, mutate, why):
    d = copy.deepcopy(example(name))
    mutate(d)
    assert list(validator(schema, definition).iter_errors(d)), f"accepted a payload with: {why}"
