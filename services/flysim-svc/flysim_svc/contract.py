# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Validate C1 payloads against contracts/schemas/c1-sim.schema.json.

This package does not edit contracts/. A payload that fails here is a 422.
"""
from __future__ import annotations

import json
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
