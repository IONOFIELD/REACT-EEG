# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Long-format primary-ROI synapse counts from neuPrint ``roiInfo``.

Same source as FLYCNS ``fit/roi_membership.py``: each ``roiInfo`` value is a
JSON object (or a JSON string of one) keyed by ROI name, with ``pre`` and
``post`` counts. Nested parent ROIs are not primary, so they are dropped
rather than added to their children. A row is kept only when ``pre + post``
is nonzero. Columns are exactly ``bodyId int64, roi str, pre int32, post int32``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

COLUMNS = ("bodyId", "roi", "pre", "post")
INT32_MAX = int(np.iinfo(np.int32).max)
PARQUET_SCHEMA = pa.schema(
    [
        pa.field("bodyId", pa.int64(), nullable=False),
        pa.field("roi", pa.string(), nullable=False),
        pa.field("pre", pa.int32(), nullable=False),
        pa.field("post", pa.int32(), nullable=False),
    ]
)


class RoiInfoError(ValueError):
    """roiInfo was readable but a count was not a non-negative integer."""


def parse_roi_info(value):
    """Return a dict, or None when the value is absent or not JSON."""
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            return None
    if not isinstance(value, dict):
        return None
    return value


def _count(payload: Mapping, key: str, body_id, roi: str) -> int:
    if key not in payload or payload[key] is None:
        return 0
    number = payload[key]
    if isinstance(number, bool) or not isinstance(number, (int, float)):
        raise RoiInfoError(f"bodyId {body_id} roi {roi}: {key} is {type(number).__name__}")
    if isinstance(number, float):
        if not number.is_integer():
            raise RoiInfoError(f"bodyId {body_id} roi {roi}: {key} is not an integer")
        number = int(number)
    if number < 0:
        raise RoiInfoError(f"bodyId {body_id} roi {roi}: {key} is negative")
    if number > INT32_MAX:
        raise RoiInfoError(f"bodyId {body_id} roi {roi}: {key} exceeds int32")
    return int(number)


def rows_from_roiinfo(records: Iterable[tuple[int, object]], primary: Iterable[str]) -> tuple[pd.DataFrame, dict]:
    """``records`` is ``(bodyId, roiInfo)``. ``primary`` is ``Client.primary_rois``."""
    primary_set = {str(name) for name in primary}
    if not primary_set:
        raise RoiInfoError("primary ROI set is empty; refusing to drop every count")
    rows: list[tuple[int, str, int, int]] = []
    seen = 0
    skipped = 0
    with_rows = 0
    for body_id, raw in records:
        seen += 1
        try:
            body = int(body_id)
        except (TypeError, ValueError) as exc:
            raise RoiInfoError(f"bodyId is not an integer: {body_id!r}") from exc
        if isinstance(body_id, bool) or body < 1:
            raise RoiInfoError(f"bodyId must be a positive integer, got {body_id!r}")
        info = parse_roi_info(raw)
        if info is None:
            skipped += 1
            continue
        emitted = 0
        for roi, payload in info.items():
            if not isinstance(roi, str) or not roi.strip() or not isinstance(payload, dict):
                continue
            if roi not in primary_set:
                continue
            pre = _count(payload, "pre", body, roi)
            post = _count(payload, "post", body, roi)
            if pre + post == 0:
                continue
            rows.append((body, roi, pre, post))
            emitted += 1
        if emitted:
            with_rows += 1
    frame = dataframe_from_rows(rows)
    stats = {
        "neurons": seen,
        "neuronsWithRows": with_rows,
        "skippedRoiInfo": skipped,
        "rows": int(len(frame)),
    }
    return frame, stats


def dataframe_from_rows(rows: list[tuple[int, str, int, int]]) -> pd.DataFrame:
    frame = pd.DataFrame(rows, columns=list(COLUMNS))
    if frame.empty:
        frame = frame.astype(
            {"bodyId": "int64", "roi": "string", "pre": "int32", "post": "int32"}
        )
        return frame
    if frame.duplicated(["bodyId", "roi"]).any():
        dup = frame.loc[frame.duplicated(["bodyId", "roi"], keep=False), ["bodyId", "roi"]]
        raise RoiInfoError(f"duplicate bodyId/roi rows: {dup.head(4).to_dict('records')}")
    if ((frame["pre"] < 0) | (frame["post"] < 0)).any():
        raise RoiInfoError("negative synapse count")
    if ((frame["pre"] == 0) & (frame["post"] == 0)).any():
        raise RoiInfoError("row with pre=0 and post=0")
    frame["bodyId"] = frame["bodyId"].astype("int64")
    frame["roi"] = frame["roi"].astype("string")
    frame["pre"] = frame["pre"].astype("int32")
    frame["post"] = frame["post"].astype("int32")
    return frame.sort_values(["bodyId", "roi"], kind="mergesort").reset_index(drop=True)


def write_roi_parquet(frame: pd.DataFrame, path) -> None:
    if list(frame.columns) != list(COLUMNS):
        raise RoiInfoError(f"columns must be {COLUMNS}, got {list(frame.columns)}")
    if frame.empty:
        raise RoiInfoError("refusing to write an empty roi_synapses.parquet")
    table = pa.Table.from_pandas(frame, schema=PARQUET_SCHEMA, preserve_index=False)
    pq.write_table(table, path)
