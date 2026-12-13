# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Validate C3 payloads against contracts/schemas/c3-assets.schema.json."""

from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator


def repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "contracts" / "schemas" / "c3-assets.schema.json").is_file():
            return parent
    raise FileNotFoundError("contracts/schemas/c3-assets.schema.json is not above fly_assets")


def c3_schema() -> dict:
    path = repo_root() / "contracts" / "schemas" / "c3-assets.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


def validator(definition: str) -> Draft202012Validator:
    schema = c3_schema()
    wrapped = {
        "$schema": schema["$schema"],
        "$defs": schema["$defs"],
        "$ref": f"#/$defs/{definition}",
    }
    return Draft202012Validator(wrapped)


def validate(definition: str, payload) -> None:
    errors = sorted(validator(definition).iter_errors(payload), key=lambda err: list(err.path))
    if errors:
        detail = "; ".join(err.message for err in errors[:6])
        raise ValueError(f"C3 {definition} rejected: {detail}")
