# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""WP9: checks.json is the generation-5 FLYCNS scoreboard and satisfies C5 checks.

Run from the repo root:

    python -m pytest services/flysim-svc/checks/tests contracts/tests -q

The rebuild comparison runs only when FLYCNS_ROOT (default /tmp/flycns-src) is a checkout of
bbc931cd619675e76590851350930e749e256aa7. No signal data is read or written.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

CHECKS_DIR = Path(__file__).resolve().parents[1]
REPO = CHECKS_DIR.parents[2]
sys.path.insert(0, str(CHECKS_DIR))

import build_checks  # noqa: E402

CHECKS_PATH = CHECKS_DIR / "checks.json"
PINNED = "bbc931cd619675e76590851350930e749e256aa7"
SCHEMA_PATH = REPO / "contracts" / "schemas" / "c5-sim-analysis.schema.json"
CONTRACTS_TEST = REPO / "contracts" / "tests" / "test_contracts.py"


def _contracts():
    spec = importlib.util.spec_from_file_location("c5_test_contracts", CONTRACTS_TEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _document():
    return json.loads(CHECKS_PATH.read_text(encoding="utf-8"))


def _validator():
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    wrapped = {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": "#/$defs/checks"}
    return Draft202012Validator(wrapped)


def test_checks_json_matches_schema():
    _validator().validate(_document())


def test_checks_problems_is_empty():
    assert _contracts().checks_problems(_document()) == []


def test_headline_matches_flycns_suite():
    document = _document()
    totals = document["totals"]
    assert totals["scored"] == 53
    assert totals["pass"] == 29
    assert totals["fail"] == 18
    assert totals["unresolved"] == 6
    assert totals["independent"] == {"scored": 19, "pass": 5, "fail": 11, "unresolved": 3}
    checks = document["checks"]
    assert len(checks) == 53
    independent = [item for item in checks if item["independent"]]
    assert len(independent) == 19
    assert sum(item["verdict"] == "pass" for item in independent) == 5
    assert sum(item["verdict"] == "fail" for item in independent) == 11
    assert sum(item["verdict"] == "unresolved" for item in independent) == 3


def test_every_check_has_a_citation_and_a_run():
    for item in _document()["checks"]:
        assert build_checks.ID_RE.match(item["id"]), item["id"]
        assert item["description"]
        assert item["tolerance"]
        assert item["verdict"] in {"pass", "fail", "unresolved"}
        citation = item["citation"]
        assert citation["text"]
        assert citation.get("doi") or (citation.get("url") or "").startswith("https://")
        if "doi" in citation:
            assert citation["doi"].startswith("10.")
            assert citation["url"].startswith("https://")
        ref = item["runRef"]
        assert ref["bundle"].startswith("results/")
        assert ref["flycnsSha"]
        assert ref["modelHash"] == _document()["source"]["modelHash"]
        assert ref["seed"] == 0
        reg = item["registration"]
        assert reg["file"].startswith("results/") and reg["file"].endswith(".json")
        assert len(reg["hash"]) == 64
        assert reg["hash"] != ref["modelHash"]


def test_source_is_generation_5_at_the_pinned_commit():
    document = _document()
    example = json.loads((REPO / "contracts" / "examples" / "c5-checks.json").read_text(encoding="utf-8"))
    assert document["schemaVersion"] == "sim-checks/1"
    assert document["source"]["flycnsSha"] == PINNED
    assert document["source"]["generation"] == 5
    # The example was filled with FLYCNS's MODEL_FILES hash at this commit.
    assert document["source"]["modelHash"] == example["source"]["modelHash"]
    assert document["producer"] == {"name": "flysim-svc/checks", "version": "0.1.0"}


def test_ids_are_unique():
    ids = [item["id"] for item in _document()["checks"]]
    assert len(ids) == len(set(ids))


def test_format_band():
    assert build_checks.format_band([1, 2]) == "1-2"
    assert build_checks.format_band([0, None], lower_exclusive=True) == "> 0"
    assert build_checks.format_band([None, 0.1]) == "<= 0.1"
    assert build_checks.format_band([0, 100], lower_exclusive=True) == "(0, 100]"
    assert build_checks.format_band([10, 60]) == "10-60"


def test_full_sha_names_a_shallow_clone(monkeypatch):
    class Result:
        returncode = 128
        stderr = "fatal: Needed a single revision\n"
        stdout = ""

    monkeypatch.setattr(build_checks.subprocess, "run", lambda *args, **kwargs: Result())
    with pytest.raises(RuntimeError, match="git fetch --unshallow"):
        build_checks.full_sha(Path("/tmp/flycns-src"), "65ce101")


def test_headline_guard_refuses_a_mismatch():
    rows = [
        {"benchmark": "x", "check": "a", "role": "independent", "verdict": "pass"},
    ]
    with pytest.raises(build_checks.HeadlineDiscrepancy):
        build_checks.assert_headline(rows)


def test_rebuild_matches_committed_file():
    root = Path(os.environ.get("FLYCNS_ROOT", "/tmp/flycns-src"))
    if not (root / "results" / "SUITE.md").is_file():
        pytest.skip("FLYCNS checkout not present")
    fresh = build_checks.extract(root)
    assert fresh == _document()
