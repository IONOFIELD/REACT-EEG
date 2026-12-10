# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Parser and rowhash-v2. Toy rows are built in memory; nothing is a MaleCNS extract."""

import pandas as pd

from fly_assets.roi_table import RoiInfoError, rows_from_roiinfo, write_roi_parquet
from fly_assets.rowhash import fingerprint_frame, fingerprint_parquet

import pytest

PRIMARY = {"GNG", "SAD", "ME(R)"}


def test_primary_nonzero_rows_only():
    records = [
        (
            10,
            {
                "GNG": {"pre": 1, "post": 2},
                "SAD": {"pre": 0, "post": 0},
                "OL(R)": {"pre": 9, "post": 9},
                "ME(R)": {"pre": 0, "post": 4},
            },
        ),
        (11, json_roi()),
        (12, "not-json"),
        (13, None),
    ]
    frame, stats = rows_from_roiinfo(records, PRIMARY)
    assert stats["skippedRoiInfo"] == 2
    assert stats["neuronsWithRows"] == 2
    assert frame.to_dict("records") == [
        {"bodyId": 10, "roi": "GNG", "pre": 1, "post": 2},
        {"bodyId": 10, "roi": "ME(R)", "pre": 0, "post": 4},
        {"bodyId": 11, "roi": "GNG", "pre": 3, "post": 0},
    ]
    assert str(frame["bodyId"].dtype) == "int64"
    assert str(frame["pre"].dtype) == "int32"
    assert str(frame["post"].dtype) == "int32"


def json_roi():
    return '{"GNG": {"pre": 3, "post": 0}, "brain": {"pre": 3, "post": 0}}'


def test_empty_primary_set_is_refused():
    with pytest.raises(RoiInfoError):
        rows_from_roiinfo([(1, {"GNG": {"pre": 1, "post": 0}})], [])


def test_negative_count_is_refused():
    with pytest.raises(RoiInfoError):
        rows_from_roiinfo([(1, {"GNG": {"pre": -1, "post": 2}})], PRIMARY)


def test_rowhash_ignores_order_and_locks_sums(tmp_path):
    frame, _stats = rows_from_roiinfo(
        [(10, {"GNG": {"pre": 1, "post": 2}}), (20, {"SAD": {"pre": 4, "post": 5}})],
        PRIMARY,
    )
    shuffled = frame.sample(frac=1, random_state=0).reset_index(drop=True)
    reordered = frame[["post", "roi", "bodyId", "pre"]]
    base = fingerprint_frame(frame)
    assert base["digest"] == fingerprint_frame(shuffled)["digest"]
    assert base["digest"] == fingerprint_frame(reordered)["digest"]
    assert base["columns"] == ["bodyId", "post", "pre", "roi"]
    assert base["sums"] == {"bodyId": "30", "post": "7", "pre": "5"}
    assert base["rows"] == 2
    changed = frame.copy()
    changed.loc[0, "pre"] = 9
    assert fingerprint_frame(changed)["digest"] != base["digest"]
    path = tmp_path / "roi_synapses.parquet"
    write_roi_parquet(frame, path)
    assert fingerprint_parquet(path)["digest"] == base["digest"]
    # pandas 3.1.2, little-endian hash_pandas_object. Locks rowhash-v2 for this table.
    assert base["digest"] == "e1ff7a3e1f38e7e54ec065b0adb8567c59eaa6213442adf876dbad0419f1d4b1"
