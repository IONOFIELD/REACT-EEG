# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""FLYCNS ``rowhash-v2`` (flycns/integrity.py ``table_fingerprint``).

Per-row uint64 hashes from ``pandas.util.hash_pandas_object`` are sorted, then
sha256'd with the dtype-family labels. Text columns are labelled ``text`` and
missing text is ``None``, so pandas 2 and pandas 3 hash the same table. The
digest does not depend on row order, column order, or the parquet writer.
Integer column sums are exact decimal strings. This is a reimplementation, not
an import of FLYCNS.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

ALGORITHM = "rowhash-v2"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fingerprint_frame(df: pd.DataFrame) -> dict:
    frame = df.copy()
    cols = sorted(map(str, frame.columns))
    frame.columns = list(map(str, frame.columns))
    frame = frame[cols]
    kinds: list[list[str]] = []
    for col in cols:
        if pd.api.types.is_string_dtype(frame[col]) or frame[col].dtype == object:
            frame[col] = frame[col].astype(object).where(frame[col].notna(), None)
            kinds.append([col, "text"])
        else:
            kinds.append([col, str(frame[col].dtype)])
    rows = np.array(
        pd.util.hash_pandas_object(frame, index=False).to_numpy(dtype="uint64"),
        copy=True,
    )
    rows.sort()
    digest = hashlib.sha256()
    digest.update(json.dumps(kinds).encode())
    digest.update(rows.tobytes())
    sums: dict[str, int | str | float] = {}
    for col in cols:
        series = frame[col]
        if pd.api.types.is_bool_dtype(series):
            sums[col] = int(series.fillna(False).astype(bool).sum())
        elif pd.api.types.is_integer_dtype(series):
            total = int(series.fillna(0).astype("int64").astype(object).sum())
            sums[col] = str(total)
        elif pd.api.types.is_float_dtype(series):
            sums[col] = float(np.round(np.nansum(series.to_numpy(dtype="float64")), 6))
    return {
        "digest": digest.hexdigest(),
        "rows": int(len(frame)),
        "columns": cols,
        "sums": sums,
    }


def fingerprint_parquet(path: Path) -> dict:
    return fingerprint_frame(pd.read_parquet(path))
