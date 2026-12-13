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

from analysis.analysis import (compute_analysis, compute_cascade, compute_latency, compute_population, compute_psth,
                               compute_trials, trial_windows)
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


# ── trial-aligned (C5 trials) ──────────────────────────────────────────────────────────────────
ONSETS = [300.0, 960.0, 1620.0]                        # loom_protocol schedule: 300 ms gap, 60 ms burst, 300 ms tail
UNITS3 = pd.DataFrame({"bodyId": [1, 2, 3], "type": ["LC4", "GF", "X"], "superclass": ["v", "d", "c"],
                       "primaryRoi": ["LO(R)", "GNG", "GNG"], "stimulated": [True, False, False]})


def test_trials_pool_matches_np_histogram():
    # LC4 fires 2, 7, 12 ms after each onset; GF 21 ms after; X once in a baseline (-40 ms, trial 2 only)
    u, t = [], []
    for i, on in enumerate(ONSETS):
        u += [0, 0, 0, 1]; t += [on + 2, on + 7, on + 12, on + 21]
        if i == 1:
            u.append(2); t.append(on - 40)
    order = np.argsort(t)
    u, t = np.array(u)[order], np.array(t)[order] / 1000.0
    tr = compute_trials(u, t, UNITS3, 2.0, onsets_ms=ONSETS, pre_ms=200, post_ms=360, grouping="cellType", bin_ms=10)
    assert tr["nTrials"] == 3 and tr["psth"]["tStartMs"] == -200 and tr["psth"]["nBins"] == 56
    edges = np.arange(-200, 360.0001, 10)
    for g in tr["psth"]["groups"]:
        members = np.flatnonzero(UNITS3.type.to_numpy() == g["key"])
        rel = np.concatenate([(t[np.isin(u, members)] * 1000 - on) for on in ONSETS])
        rel = rel[(rel >= -200) & (rel < 360)]
        expect = np.histogram(rel, bins=edges)[0] / (len(members) * 3 * 0.010)
        np.testing.assert_allclose(g["rateHz"], expect)
    lat = {g["key"]: g["latencyMs"] for g in tr["latency"]["groups"]}
    # LC4: 1 ms bins 2 and 7 are not consecutive; pooled over trials every bin is 0 or 1 spike/trial,
    # so 2 consecutive bins never happen -> None. GF likewise. The rule is stated, not tuned.
    assert lat == {"LC4": None, "GF": None, "X": None}
    assert not valid(tr, "trials") and ct.analysis_problems({"trials": tr}) == []


def test_trials_latency_hand_worked():
    # GF fires at onset+4.2 and +5.3 ms in every trial -> 1 ms bins 4 and 5 consecutive -> latency 4 ms
    u, t = [], []
    for on in ONSETS:
        u += [1, 1]; t += [on + 4.2, on + 5.3]
    u, t = np.array(u), np.array(t) / 1000.0
    tr = compute_trials(u, t, UNITS3, 2.0, onsets_ms=ONSETS, pre_ms=200, post_ms=360, grouping="cellType")
    lat = {g["key"]: g for g in tr["latency"]["groups"]}
    assert lat["GF"]["latencyMs"] == 4.0
    assert lat["GF"]["peakRateHz"] == pytest.approx(1 / (1 * 3 * 0.001) * 3)   # 3 spikes / (1 unit * 3 trials * 1 ms)
    assert tr["latency"]["stimulusOnMs"] == 0 and tr["latency"]["rule"]["baselineMs"] == [-200.0, 0.0]


def test_trial_windows_never_overlap_and_stay_in_run():
    trials = [{"onMs": o, "offMs": o + 60} for o in ONSETS]
    pre, post = trial_windows(trials, 1.98, bin_ms=5)            # run ends 360 ms after the last onset
    assert (pre, post) == (200.0, 360.0)
    assert pre + post <= 660 and ONSETS[-1] + post <= 1980
    pre2, post2 = trial_windows([{"onMs": 50, "offMs": 60}, {"onMs": 150, "offMs": 160}], 1.0, bin_ms=5)
    assert pre2 == 50 and pre2 + post2 <= 100


@pytest.mark.parametrize("kw,msg", [
    (dict(onsets_ms=[300]), "at least 2"),
    (dict(onsets_ms=[960, 300]), "ascending"),
    (dict(onsets_ms=[100, 960], pre_ms=200), "outside the run"),
    (dict(onsets_ms=[300, 1900], post_ms=360), "outside the run"),
    (dict(onsets_ms=[300, 960], pre_ms=0), "positive"),
    (dict(onsets_ms=[300, 960], bin_ms=9), "whole number"),            # 560 ms is not whole 9 ms bins
])
def test_trials_rejects_bad_requests(kw, msg):
    args = dict(onsets_ms=ONSETS, pre_ms=200, post_ms=360, bin_ms=5)
    args.update(kw)
    with pytest.raises(ValueError, match=msg):
        compute_trials(np.array([1]), np.array([0.5]), UNITS3, 2.0, **args)


def test_full_analysis_adds_trials_only_for_multi_trial_stimuli():
    u, t = toy_spikes()
    one = compute_analysis(u, t, UNITS, 1.0, run_ref=RUN, stimulus={"onMs": 200, "offMs": 700, "rateHz": 150,
                           "trials": [{"onMs": 200, "offMs": 700}]}, computed_at="2026-12-13T00:00:00Z")
    assert "trials" not in one
    many = compute_analysis(u, t, UNITS, 1.0, run_ref=RUN, stimulus={"onMs": 200, "offMs": 260, "rateHz": 150,
                            "trials": [{"onMs": 200, "offMs": 260}, {"onMs": 500, "offMs": 560}]},
                            computed_at="2026-12-13T00:00:00Z")
    assert many["trials"]["onsetsMs"] == [200.0, 500.0]
    assert many["trials"]["preMs"] == 150.0 and many["trials"]["postMs"] == 150.0
    assert valid(many, "analysis") == [] and ct.analysis_problems(many) == []
