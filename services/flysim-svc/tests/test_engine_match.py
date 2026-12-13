# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Toy-graph runs compared with a direct FLYCNS call of the same arm.

MaleCNS is not on this machine (no neurons.parquet, no neuPrint token), so this is not M-B.
It is the same code path: CNSModel, and for protocol loom, flycns.protocols.loom_protocol.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from flysim_svc.contract import error_text
from flysim_svc.engine import check_request, read_provenance, run_simulation, stim_types_for
from flysim_svc.somata import load_soma_index
from tests.toy_graph import BIG, auditory_neurons, toy_graph

pytest.importorskip("brian2")


def _frame(body, t_ms) -> pd.DataFrame:
    frame = pd.DataFrame({"bodyId": np.asarray(body, dtype=np.int64), "t_ms": np.asarray(t_ms, dtype=np.float64)})
    if frame.empty:
        return frame
    return frame.sort_values(["t_ms", "bodyId"], kind="mergesort").reset_index(drop=True)


def _service_frame(result) -> pd.DataFrame:
    id_of = {int(u["unitIndex"]): int(u["bodyId"]) for u in result["units"]}
    body = [id_of[int(i)] for i in result["spike_unit"]]
    return _frame(body, np.asarray(result["spike_t_s"], dtype=np.float64) * 1000.0)


def _reference(neurons, edges, request) -> pd.DataFrame:
    """FLYCNS's own objects, one run() per segment. No chunking."""
    from flycns.graph import drop_mixed_chemical
    from flycns.model import CNSModel, LIFParams
    from flycns.protocols import loom_protocol

    from flysim_svc.engine import _run_window, loom_schedule, silence_edges

    prepared, _ = silence_edges(edges, neurons, request.get("silence"))
    prepared = drop_mixed_chemical(prepared, neurons)
    model = CNSModel(neurons, prepared, stim_types_for(request, neurons),
                     LIFParams(seed=int(request["seed"])), electrical=True)
    stim = request.get("stimulus") or {}
    if stim.get("trials"):
        from flysim_svc.engine import _run_windows
        _run_windows(model, float(request["durationMs"]), stim["trials"], float(stim["rateHz"]))
        return model.spike_frame()
    if request["protocol"] == "loom" and not request.get("stimulus"):
        trials, leftover = loom_schedule(float(request["durationMs"]))
        loom_protocol(model, n_trials=trials, burst_ms=60, gap_ms=300, seed=int(request["seed"]))
        if leftover > 1e-9:
            model.run(leftover)
    else:
        stim = request["stimulus"]
        _run_window(model, float(request["durationMs"]), float(stim["onMs"]), float(stim["offMs"]),
                    float(stim["rateHz"]))
    return model.spike_frame()


def _assert_same(service_frame, reference_frame, onset_ms):
    got = _frame(service_frame["bodyId"], service_frame["t_ms"]) if len(service_frame) else service_frame
    ref = _frame(reference_frame["bodyId"], reference_frame["t_ms"]) if len(reference_frame) else reference_frame
    assert list(got["bodyId"]) == list(ref["bodyId"])
    assert np.allclose(got["t_ms"].to_numpy(), ref["t_ms"].to_numpy(), rtol=0, atol=1e-6)
    counts, first, latency = {}, {}, {}
    if len(ref):
        grouped = ref.groupby(ref["bodyId"].astype("int64"))
        counts = {int(b): int(n) for b, n in grouped.size().items()}
        first = {int(b): float(g["t_ms"].min()) for b, g in grouped}
        latency = {int(b): float(t - onset_ms) for b, t in first.items()}
    print(f"spike_counts {counts}")
    print(f"first_spike_ms { {k: round(v, 6) for k, v in sorted(first.items())} }")
    print(f"first_spike_latency_ms { {k: round(v, 6) for k, v in sorted(latency.items())} }")
    return counts, latency


def test_flat_window_matches_cnsmodel():
    neurons, edges = toy_graph()
    request = {
        "schemaVersion": "sim-job/1", "protocol": "custom", "seed": 0, "dtMs": 0.1, "durationMs": 100,
        "stimulus": {"types": ["LC4"], "rateHz": 200, "onMs": 20, "offMs": 80},
    }
    result = run_simulation(neurons, edges, request)
    counts, latency = _assert_same(_service_frame(result), _reference(neurons, edges, request), onset_ms=20)
    assert counts.get(9000000003, 0) > 0
    assert counts.get(9000000005, 0) > 0
    assert min(latency[b] for b in latency) > 0
    print(f"units {[(u['bodyId'], u['type'], u['stimulated'], u['silenced'], u['somaIndex']) for u in result['units']]}")


def test_loom_protocol_matches_flycns():
    neurons, edges = toy_graph()
    # 20 trials, the gf_escape script default: 20*(300+60)+300 = 7500 ms. Fewer trials at
    # the 5 Hz peak draw no Poisson spike on a two-cell toy (seed 0); twenty do.
    request = {"schemaVersion": "sim-job/1", "protocol": "loom", "seed": 0, "dtMs": 0.1, "durationMs": 7500}
    request = check_request(request)
    result = run_simulation(neurons, edges, request)
    service = _service_frame(result)
    # Latency is from the burst that contains the first spike, not from the first of the 20 bursts.
    burst = int((float(service["t_ms"].min()) - 300.0) // 360.0)
    onset = 300.0 + burst * 360.0
    print(f"loom_burst {burst} onset_ms {onset}")
    _assert_same(service, _reference(neurons, edges, request), onset_ms=onset)
    stimulus = result["sim"]["stimulus"]
    assert stimulus["onMs"] == 300
    assert stimulus["offMs"] == 360
    from flysim_svc.engine import loom_windows
    assert stimulus["trials"] == loom_windows(20)
    assert stimulus["trials"][0] == {"onMs": 300.0, "offMs": 360.0}
    assert stimulus["trials"][1] == {"onMs": 660.0, "offMs": 720.0}
    assert len(stimulus["trials"]) == 20
    assert stimulus["trials"][-1]["offMs"] <= 7500
    assert stimulus["schedule"]["source"] == "flycns.protocols.loom_protocol"
    assert stimulus["schedule"]["params"]["n_trials"] == 20
    assert stimulus["schedule"]["params"]["burst_ms"] == 60
    assert stimulus["schedule"]["params"]["gap_ms"] == 300
    assert "LC4" in stimulus["types"]
    assert result["sim"]["protocol"] == "loom"
    assert len(service) > 0


def test_silencing_drops_outgoing_edges_and_matches():
    neurons, edges = toy_graph()
    request = {
        "schemaVersion": "sim-job/1", "protocol": "custom", "seed": 0, "dtMs": 0.1, "durationMs": 100,
        "stimulus": {"types": ["LC4"], "rateHz": 200, "onMs": 20, "offMs": 80},
        "silence": {"types": ["INT"]},
    }
    result = run_simulation(neurons, edges, request)
    counts, _ = _assert_same(_service_frame(result), _reference(neurons, edges, request), onset_ms=20)
    silenced = {u["bodyId"] for u in result["units"] if u["silenced"]}
    assert silenced == {9000000003, 9000000004}
    assert set(result["edges"]["pre"].astype("int64")) & silenced == set()
    assert counts.get(9000000005, 0) == 0
    assert counts.get(9000000003, 0) > 0
    by_id = {u["bodyId"]: u for u in result["units"]}
    assert by_id[9000000001]["stimulated"] is True and by_id[9000000001]["silenced"] is False
    assert error_text("units", result["units"]) is None
    assert by_id[BIG]["bodyId"] > 2**32


def test_soma_index_is_the_somata_bin_row(tmp_path):
    neurons, edges = toy_graph()
    present = np.array([BIG, 9000000005, 9000000001], dtype=np.uint64)
    ordered = np.sort(present)
    n = len(ordered)
    xyz_n = n * 12
    body_off = (xyz_n + 7) & ~7
    raw = bytearray(body_off + n * 8 + n)
    raw[body_off:body_off + n * 8] = ordered.astype("<u8").tobytes()
    folder = tmp_path / "assets"
    folder.mkdir()
    (folder / "somata.bin").write_bytes(raw)
    manifest = {"somata": {"path": "somata.bin", "blocks": [
        {"name": "xyz", "dtype": "float32", "offset": 0, "count": n, "components": 3},
        {"name": "bodyId", "dtype": "uint64", "offset": int(body_off), "count": n, "components": 1},
        {"name": "superclassIdx", "dtype": "uint8", "offset": int(body_off + n * 8), "count": n, "components": 1},
    ]}}
    manifest_path = folder / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    soma_of = load_soma_index(manifest_path)
    # Rows follow bodyId ascending. 2**32+7 is smaller than the 9e9 toy ids.
    assert soma_of[BIG] == 0
    assert soma_of[9000000001] == 1
    assert soma_of[9000000005] == 2
    assert 9000000003 not in soma_of
    request = {
        "schemaVersion": "sim-job/1", "protocol": "custom", "seed": 1, "dtMs": 0.1, "durationMs": 40,
        "stimulus": {"types": ["LC4"], "rateHz": 50, "onMs": 0, "offMs": 20},
        "record": {"mode": "bodyIds", "bodyIds": [9000000001, 9000000003, 9000000005, BIG]},
    }
    result = run_simulation(neurons, edges, request, soma_of=soma_of)
    by_id = {u["bodyId"]: u for u in result["units"]}
    assert set(by_id) == {9000000001, 9000000003, 9000000005, BIG}
    assert by_id[BIG]["somaIndex"] == 0
    assert by_id[9000000001]["somaIndex"] == 1
    assert by_id[9000000005]["somaIndex"] == 2
    assert by_id[9000000003]["somaIndex"] is None
    assert by_id[9000000005]["primaryRoi"] == "GNG"
    assert by_id[9000000005]["side"] == "L"
    assert error_text("units", result["units"]) is None


def test_explicit_trials_match_one_rate_per_window():
    neurons, edges = toy_graph()
    request = {
        "schemaVersion": "sim-job/1", "protocol": "custom", "seed": 0, "dtMs": 0.1, "durationMs": 100,
        "stimulus": {
            "types": ["LC4"], "rateHz": 200, "onMs": 10, "offMs": 30,
            "trials": [{"onMs": 10, "offMs": 30}, {"onMs": 50, "offMs": 70}],
        },
    }
    result = run_simulation(neurons, edges, request)
    counts, _ = _assert_same(_service_frame(result), _reference(neurons, edges, request), onset_ms=10)
    assert counts.get(9000000003, 0) > 0
    assert result["sim"]["stimulus"]["trials"] == [
        {"onMs": 10.0, "offMs": 30.0}, {"onMs": 50.0, "offMs": 70.0},
    ]


def test_loom_windows_and_schema_gate():
    from flysim_svc.engine import RequestError, loom_windows
    assert loom_windows(3) == [
        {"onMs": 300.0, "offMs": 360.0},
        {"onMs": 660.0, "offMs": 720.0},
        {"onMs": 1020.0, "offMs": 1080.0},
    ]
    request = {
        "schemaVersion": "sim-job/1", "protocol": "custom", "durationMs": 2000, "seed": 0, "dtMs": 0.1,
        "stimulus": {
            "types": ["LC4"], "rateHz": 200, "onMs": 300, "offMs": 360,
            "trials": [{"onMs": 300, "offMs": 360}, {"onMs": 960, "offMs": 1020}],
        },
    }
    with pytest.raises(RequestError) as exc:
        check_request(request)
    assert exc.value.status == 422
    assert "stimulus.trials" in exc.value.detail


def test_named_protocol_types():
    neurons = auditory_neurons()
    sound = stim_types_for({"protocol": "sound"}, neurons)
    assert sound == ["JO-A1", "JO-B1_a"]
    assert stim_types_for({"protocol": "taste"}, neurons) == ["LB3a"]
    explicit = stim_types_for({"protocol": "loom", "stimulus": {"types": ["LC4"]}}, neurons)
    assert explicit == ["LC4"]


def test_dt_is_fixed_at_import():
    from flycns.model import LIFParams
    assert LIFParams().dt_ms == 0.1
    os.environ["FLYCNS_DT_MS"] = "0.05"
    try:
        assert LIFParams().dt_ms == 0.1
    finally:
        os.environ["FLYCNS_DT_MS"] = "0.1"
    script = (
        "import os, sys\n"
        "os.environ['FLYCNS_DT_MS'] = '0.05'\n"
        "os.environ['FLYCNS_CODEGEN'] = 'numpy'\n"
        "sys.path.insert(0, os.environ['FLYCNS_ROOT'])\n"
        "from flycns.model import LIFParams\n"
        "print(LIFParams().dt_ms)\n"
    )
    env = os.environ.copy()
    env["FLYCNS_DT_MS"] = "0.05"
    env["FLYCNS_CODEGEN"] = "numpy"
    out = subprocess.check_output([sys.executable, "-c", script], env=env, text=True)
    assert out.strip() == "0.05"
    print(f"subprocess FLYCNS_DT_MS import -> {out.strip()}")


def test_provenance_matches_registry():
    from flycns.registry import model_state
    got = read_provenance()
    state = model_state()
    assert got["flycnsSha"] == "bbc931cd619675e76590851350930e749e256aa7"
    assert got["modelHash"] == state["hash"]
    assert got["dataManifestDigest"] == state["files"]["data/MANIFEST.json"]
    assert len(got["modelHash"]) == 64
    assert len(got["dataManifestDigest"]) == 64
    print(f"flycnsSha {got['flycnsSha']}")
    print(f"modelHash {got['modelHash']}")
    print(f"dataManifestDigest {got['dataManifestDigest']}")
