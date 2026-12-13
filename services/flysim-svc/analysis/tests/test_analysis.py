# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""C5 analyses on the hand-built 10-neuron graph, each checked against an independent computation
(np.histogram, a hand count, or a hand-worked graph). Run from services/flysim-svc:
    python -m pytest analysis/tests -q
"""
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from jsonschema import Draft202012Validator

from analysis.analysis import compute_analysis, compute_cascade, compute_latency, compute_population, compute_psth
from export.tests.toy_graph import BODY_IDS, EDGES, NEURONS, toy_spikes

REACT = Path(__file__).resolve().parents[4]
SCHEMA = json.loads((REACT / "contracts" / "schemas" / "c5-sim-analysis.schema.json").read_text())
_spec = importlib.util.spec_from_file_location("ct", REACT / "contracts" / "tests" / "test_contracts.py")
ct = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ct)                      # reuse the contract's own arithmetic checks

UNITS = NEURONS.assign(primaryRoi=["AMMC(L)", "AMMC(R)", "AMMC(L)", "GNG", "GNG", "SAD", "GNG", "GNG", "GNG", "SAD"],
                       stimulated=NEURONS.type.eq("S1"))
BODY_EDGES = pd.DataFrame({"pre": [BODY_IDS[i] for i in EDGES.pre], "post": [BODY_IDS[i] for i in EDGES.post],
                           "weight": EDGES.weight, "sign": EDGES.nt.map({"acetylcholine": 1.0, "gaba": -1.0, "glutamate": -1.0})})
RUN = {"bundle": "FLYCNS-SIM-1A2B3C-20260101-001", "flycnsSha": "b" * 40, "modelHash": "c" * 64, "seed": 0}


def valid(obj, definition):
    v = Draft202012Validator({"$schema": SCHEMA["$schema"], "$defs": SCHEMA["$defs"], "$ref": f"#/$defs/{definition}"})
    return [e.message for e in v.iter_errors(obj)]


def test_psth_matches_np_histogram():
    u, t = toy_spikes()
    p = compute_psth(u, t, UNITS, 1.0, bin_ms=5.0, baseline_ms=(0, 200))
    assert p["nBins"] == 200 and [g["key"] for g in p["groups"]] == ["AMMC(L)", "AMMC(R)", "GNG", "SAD"]
    for g in p["groups"]:
        members = np.flatnonzero(UNITS.primaryRoi.to_numpy() == g["key"])
        ts = t[np.isin(u, members)]
        expect = np.histogram(ts * 1000, bins=np.arange(0, 1000.0001, 5.0))[0] / (len(members) * 0.005)
        np.testing.assert_allclose(g["rateHz"], expect)
        assert g["nUnits"] == len(members)


def test_latency_on_a_hand_worked_case():
    # one unit per group; baseline silent, so threshold = 0; 2 consecutive 1 ms bins needed
    units = pd.DataFrame({"bodyId": [1, 2, 3], "type": ["a", "b", "c"], "superclass": ["x"] * 3,
                          "primaryRoi": ["A", "B", "C"], "stimulated": [True, False, False]})
    u = np.array([0, 0, 1, 1, 2])
    t = np.array([0.2005, 0.2015, 0.2042, 0.2051, 0.230])   # A: bins 200,201 -> 0 ms; B: 204,205 -> 4 ms; C: one spike
    lat = compute_latency(u, t, units, 1.0, stimulus_on_ms=200, baseline_ms=(0, 200))
    got = {g["key"]: g["latencyMs"] for g in lat["groups"]}
    assert got == {"A": 0.0, "B": 4.0, "C": None}
    assert [g["key"] for g in lat["groups"]] == ["A", "B", "C"]           # sorted by latency, None last
    assert not valid(lat, "latency")


def test_cascade_on_the_toy_graph():
    u, t = toy_spikes()
    c = compute_cascade(u, t, UNITS, BODY_EDGES, 1.0)
    hop = {n["bodyId"]: n["hop"] for n in c["nodes"]}
    B = BODY_IDS
    # hand-worked from toy_graph.EDGES: S1 (0,1) -> I1 (2) -> I2 (3) -> {I3 (4), D1 (6)} -> {I3' (5), M1 (8)} -> D1' (7)
    assert hop == {B[0]: 0, B[1]: 0, B[2]: 1, B[3]: 2, B[4]: 3, B[6]: 3, B[5]: 4, B[8]: 4, B[7]: 5}
    assert B[9] not in hop                                                 # 2^32+7 fires but nothing reaches it
    assert {(e["pre"], e["post"]) for e in c["edges"]} == {(B[0], B[2]), (B[1], B[2]), (B[2], B[3]), (B[3], B[4]), (B[3], B[6]),
                                                          (B[4], B[5]), (B[6], B[8]), (B[5], B[7])}
    assert next(e for e in c["edges"] if e["pre"] == B[3] and e["post"] == B[4])["sign"] == -1   # gaba
    assert not valid(c, "cascade") and ct.analysis_problems({"cascade": c}) == []


def test_cascade_respects_caps():
    u, t = toy_spikes()
    c = compute_cascade(u, t, UNITS, BODY_EDGES, 1.0, max_hops=2)
    assert max(n["hop"] for n in c["nodes"]) == 2 and c["truncated"] is True
    assert ct.analysis_problems({"cascade": c}) == []


def test_population_is_a_real_pca():
    u, t = toy_spikes()
    p = compute_psth(u, t, UNITS, 1.0, bin_ms=10.0, baseline_ms=(0, 200))
    pop = compute_population(p, RUN, components=3)
    X = np.array([g["rateHz"] for g in p["groups"]]).T
    X = X - X.mean(axis=0)
    ref = np.linalg.eigvalsh(X.T @ X)[::-1]
    np.testing.assert_allclose(pop["explainedVariance"], (ref / ref.sum())[:3], atol=1e-9)
    assert ct.analysis_problems({"population": pop}) == []


def test_full_analysis_is_valid_c5():
    u, t = toy_spikes()
    a = compute_analysis(u, t, UNITS, 1.0, run_ref=RUN, stimulus={"onMs": 200, "offMs": 700, "rateHz": 150, "types": ["S1"]},
                         edges=BODY_EDGES, computed_at="2026-12-13T00:00:00Z")
    assert set(a) >= {"psth", "latency", "cascade", "population"}
    assert valid(a, "analysis") == [] and ct.analysis_problems(a) == []


@pytest.mark.parametrize("kw,msg", [
    (dict(spike_unit=[11], spike_t_s=[0.1]), "out of range"),
    (dict(spike_unit=[0], spike_t_s=[1.0]), "in \\[0"),
])
def test_rejects_bad_spikes(kw, msg):
    with pytest.raises(ValueError, match=msg):
        compute_psth(np.array(kw["spike_unit"]), np.array(kw["spike_t_s"]), UNITS, 1.0)


def test_rejects_baseline_after_onset():
    u, t = toy_spikes()
    with pytest.raises(ValueError, match="baseline"):
        compute_latency(u, t, UNITS, 1.0, stimulus_on_ms=100, baseline_ms=(0, 200))
