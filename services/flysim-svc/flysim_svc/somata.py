# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""somaIndex: row of a bodyId in C3 somata.bin (rows sorted by bodyId; missing cells are null)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np


def load_soma_index(manifest_path: str | Path) -> dict[int, int]:
    """bodyId -> row, from a C3 manifest and the somata.bin it names."""
    path = Path(manifest_path)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    somata = manifest["somata"]
    block = next(item for item in somata["blocks"] if item["name"] == "bodyId")
    if block.get("dtype") != "uint64" or int(block.get("components", 1)) != 1:
        raise ValueError("somata bodyId block must be uint64 × 1")
    blob = (path.parent / somata["path"]).read_bytes()
    count = int(block["count"])
    offset = int(block["offset"])
    need = offset + count * 8
    if len(blob) < need:
        raise ValueError(f"somata.bin is {len(blob)} bytes; bodyId block ends at {need}")
    ids = np.frombuffer(blob, dtype="<u8", count=count, offset=offset)
    return {int(body): row for row, body in enumerate(ids.tolist())}
