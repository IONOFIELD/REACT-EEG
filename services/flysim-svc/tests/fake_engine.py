# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Stand-in engine for the HTTP tests. The real match against FLYCNS is test_engine_match.py.

Selected with FLYSIM_ENGINE=tests.fake_engine. A stimulus type of ``__block__`` waits until
the job is cancelled, so the cancel path can be exercised without Brian2.
"""
from __future__ import annotations

import os
import time

import numpy as np
import pandas as pd

BIG = 2**32 + 7


def provenance() -> dict:
    return {
        "flycnsSha": "bbc931cd619675e76590851350930e749e256aa7",
        "modelHash": "a" * 64,
        "dataManifestDigest": "b" * 64,
    }


def _note_process(request: dict) -> None:
    path = os.environ.get("FLYSIM_PIDFILE")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"{os.getpid()} {os.environ.get('FLYCNS_DT_MS')} {request['dtMs']}\n")


def run_job(request: dict, cancel, on_progress) -> dict:
    _note_process(request)
    if cancel is not None and cancel.is_set():
        return {"cancelled": True, "simulatedMs": 0.0}
    types = (request.get("stimulus") or {}).get("types") or []
    if types == ["__block__"]:
        for step in range(200):
            if cancel is not None and cancel.is_set():
                return {"cancelled": True, "simulatedMs": float(step)}
            time.sleep(0.05)
            if on_progress is not None:
                on_progress(step / 200.0, float(step))
        raise RuntimeError("cancel was not observed")
    silenced = bool(request.get("silence"))
    units = [
        {"unitIndex": 0, "bodyId": 9000000001, "type": "LC4", "superclass": "visual_projection",
         "side": "L", "primaryRoi": "GNG", "stimulated": True, "silenced": False, "somaIndex": 0},
        {"unitIndex": 1, "bodyId": BIG, "type": "DNp01", "superclass": "descending_neuron",
         "side": "R", "primaryRoi": "GNG", "stimulated": False, "silenced": silenced, "somaIndex": None},
    ]
    if on_progress is not None:
        on_progress(1.0, float(request["durationMs"]))
    stimulus = request.get("stimulus") or {"types": ["LC4"], "rateHz": 5.0, "onMs": 300.0, "offMs": 360.0}
    sim = {
        **provenance(),
        "seed": int(request["seed"]),
        "dtMs": 0.1 if abs(float(request["dtMs"]) - 0.1) < 1e-9 else 0.05,
        "protocol": request["protocol"],
        "stimulus": {
            "types": list(stimulus.get("types") or ["LC4"]),
            "rateHz": float(stimulus.get("rateHz", 5.0)),
            "onMs": float(stimulus.get("onMs", 0.0)),
            "offMs": float(stimulus.get("offMs", 1.0)),
        },
        "silence": request.get("silence"),
        "recordMode": (request.get("record") or {}).get("mode", "all"),
    }
    # Deliberately unsorted, so the HTTP layer has to sort by time.
    return {
        "cancelled": False,
        "units": units,
        "spike_unit": np.array([1, 0], dtype=np.int64),
        "spike_t_s": np.array([0.20, 0.10], dtype=np.float64),
        "edges": pd.DataFrame({"pre": [9000000001], "post": [BIG], "weight": [10], "sign": [1]}),
        "sim": sim,
        "simulatedMs": float(request["durationMs"]),
    }
