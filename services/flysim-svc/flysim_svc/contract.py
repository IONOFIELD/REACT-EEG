# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Validate C1 payloads against contracts/schemas/c1-sim.schema.json.

This package does not edit contracts/. A payload that fails here is a 422.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMA_PATH = Path(__file__).resolve().parents[3] / "contracts" / "schemas" / "c1-sim.schema.json"

_schema: dict | None = None


def schema() -> dict:
    global _schema
    if _schema is None:
        _schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return _schema


def validator(definition: str) -> Draft202012Validator:
    raw = schema()
    return Draft202012Validator({
        "$schema": raw["$schema"],
        "$defs": raw["$defs"],
        "$ref": f"#/$defs/{definition}",
    })


def error_text(definition: str, obj) -> str | None:
    messages = []
    for err in validator(definition).iter_errors(obj):
        loc = "/".join(str(part) for part in err.path)
        messages.append(f"{loc}: {err.message}" if loc else err.message)
        if len(messages) == 5:
            break
    if not messages:
        return None
    return f"{definition} fails c1-sim.schema.json: " + "; ".join(messages)


def require(definition: str, obj) -> None:
    text = error_text(definition, obj)
    if text:
        raise ValueError(text)


_SHA = re.compile(r"^[0-9a-f]{7,40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def require_status(body: dict) -> None:
    """jobStatus, including optional provenance once the worker has loaded FLYCNS.

    The schema on this branch may predate that field (added on wp0 at 145d20c). Until
    ``provenance`` is in the checked-in schema, the rest of the object is validated
    against it and the provenance object is checked here.
    """
    props = schema()["$defs"]["jobStatus"].get("properties", {})
    if "provenance" in props:
        require("jobStatus", body)
        return
    bare = {key: value for key, value in body.items() if key != "provenance"}
    require("jobStatus", bare)
    prov = body.get("provenance")
    if prov is None:
        return
    if not isinstance(prov, dict) or set(prov) - {"flycnsSha", "modelHash", "dataManifestDigest"}:
        raise ValueError("provenance must be {flycnsSha, modelHash, dataManifestDigest}")
    if not _SHA.fullmatch(str(prov.get("flycnsSha", ""))):
        raise ValueError("provenance.flycnsSha is not a git sha")
    if not _HEX64.fullmatch(str(prov.get("modelHash", ""))):
        raise ValueError("provenance.modelHash is not a sha256")
    digest = prov.get("dataManifestDigest")
    if digest is not None and not _HEX64.fullmatch(str(digest)):
        raise ValueError("provenance.dataManifestDigest is not a sha256")
