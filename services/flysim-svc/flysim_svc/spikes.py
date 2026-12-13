# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""C1 binary spike chunks. Little-endian [uint32 unitIndex][float32 tRel], sorted by time.

t = X-T0 + tRel. Times are relative to the chunk start because float32 seconds lose the
0.1 ms step past t = 2048 s (contracts/INTERFACES.md).
"""
from __future__ import annotations

import numpy as np

RECORD = np.dtype([("u", "<u4"), ("t", "<f4")])


def format_f64(value: float) -> str:
    """Decimal text of a float64 that round-trips through float()."""
    return format(float(value), ".16g")


def encode_spikes(unit_index, t_seconds, t0: float) -> bytes:
    unit = np.asarray(unit_index, dtype=np.int64)
    times = np.asarray(t_seconds, dtype=np.float64)
    if unit.shape != times.shape or unit.ndim != 1:
        raise ValueError("spike_unit and spike_t_s must be 1-d and the same length")
    if unit.size and (unit.min() < 0 or unit.max() > np.iinfo(np.uint32).max):
        raise ValueError("unitIndex does not fit in uint32")
    order = np.argsort(times, kind="stable")
    unit = unit[order]
    rel = (times[order] - float(t0)).astype(np.float32)
    rec = np.empty(unit.size, dtype=RECORD)
    rec["u"] = unit
    rec["t"] = rel
    return rec.tobytes()


def slice_spikes(unit_index, t_seconds, t0: float, t1: float):
    unit = np.asarray(unit_index, dtype=np.int64)
    times = np.asarray(t_seconds, dtype=np.float64)
    keep = (times >= t0) & (times < t1)
    return unit[keep], times[keep]
