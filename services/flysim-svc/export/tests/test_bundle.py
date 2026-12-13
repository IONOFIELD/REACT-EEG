# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Run bundle (C5 run-bundle/1) on the 10-neuron toy graph, written to tmp_path only."""
import hashlib
import importlib.util
import json
import re
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from export.bundle import SPK_HEADER, export_run_bundle, read_spikes_bin, write_spikes_bin
from export.roi_proxy import roi_rate_alpha
from export.tests.toy_graph import BODY_IDS, EDGES, NEURONS, ROI_SYNAPSES, toy_spikes

REACT = Path(__file__).resolve().parents[4]
_spec = importlib.util.spec_from_file_location("ct", REACT / "contracts" / "tests" / "test_contracts.py")
ct = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ct)
VERSION_JS = (REACT / "src" / "version.js").read_text()
RV = {k: re.search(rf'{c} = "([^"]+)"', VERSION_JS).group(1)
      for k, c in [("schemaVersion", "SCHEMA_VERSION"), ("pipelineVersion", "PIPELINE_VERSION"), ("appVersion", "APP_VERSION")]}
SIM = dict(flycnsSha="bbc931cd619675e76590851350930e749e256aa7", modelHash="d" * 64, dataManifestDigest="e" * 64,
           seed=0, dtMs=0.1, protocol="custom", silence=None, recordMode="all",
           stimulus=dict(types=["S1"], rateHz=150, onMs=200, offMs=700))
UNITS = NEURONS.assign(primaryRoi=["AMMC(L)", "AMMC(R)", "AMMC(L)", "GNG", "GNG", "SAD", "GNG", "GNG", "GNG", "SAD"],
                       stimulated=NEURONS.type.eq("S1"), silenced=False, somaIndex=[0, 1, 2, 3, 4, 5, 6, 7, 8, None])
EDGES_B = pd.DataFrame({"pre": [BODY_IDS[i] for i in EDGES.pre], "post": [BODY_IDS[i] for i in EDGES.post],
                        "weight": EDGES.weight, "sign": EDGES.nt.map({"acetylcholine": 1.0, "gaba": -1.0, "glutamate": -1.0})})


@pytest.fixture(scope="module")
def bundle(tmp_path_factory):
    out = tmp_path_factory.mktemp("bundle")
    u, t = toy_spikes()
    tr = roi_rate_alpha(u, t, BODY_IDS, ROI_SYNAPSES, 1.0)
    r = export_run_bundle(out, traces=tr, spike_unit=u, spike_t_s=t, units=UNITS, sim=SIM, react_versions=RV,
                          edges=EDGES_B, start=datetime(2026, 1, 1), exported_at="2026-12-13T00:00:00Z")
    return r, json.loads(Path(r["bundle"]).read_text()), (u, t)


def test_manifest_is_valid_and_complete(bundle):
    _, m, _ = bundle
    assert ct.validator("c5-sim-analysis.schema.json", "bundle").is_valid(m)
    assert ct.bundle_problems(m) == []
    assert [f["role"] for f in m["files"]] == ["edf", "spikes-h5", "spikes-bin", "units", "analysis", "sidecar"]
    assert m["provenance"]["flycnsSha"] == SIM["flycnsSha"] and m["kind"] == "SIMULATED"


def test_every_hash_and_size_matches_the_file(bundle):
    r, m, _ = bundle
    folder = Path(r["bundle"]).parent
    for f in m["files"]:
        data = (folder / f["path"]).read_bytes()
        assert len(data) == f["bytes"] and hashlib.sha256(data).hexdigest() == f["sha256"], f["path"]
    assert sorted(p.name for p in folder.iterdir()) == sorted([f["path"] for f in m["files"]] + [Path(r["bundle"]).name])


def test_export_result_is_still_c1(bundle):
    r, _, _ = bundle
    assert ct.validator("c1-sim.schema.json", "exportResult").is_valid(r["exportResult"])


def test_spikes_bin_round_trips_within_float32(bundle):
    r, m, (u, t) = bundle
    folder = Path(r["bundle"]).parent
    path = folder / next(f["path"] for f in m["files"] if f["role"] == "spikes-bin")
    raw = path.read_bytes()
    assert raw[:8] == b"FLYSPK1\x00" and SPK_HEADER.size == 32 and len(raw) == 32 + 8 * len(t)
    uu, tt, n_units, t0 = read_spikes_bin(path)
    order = np.argsort(t, kind="stable")
    np.testing.assert_array_equal(uu, u[order])
    assert np.abs(tt - t[order]).max() < 1e-7 and n_units == 10 and t0 == 0.0
    assert np.all(np.diff(tt) >= 0)                                                    # sorted by time


def test_units_json_is_c1_and_keeps_big_body_ids(bundle):
    r, m, _ = bundle
    folder = Path(r["bundle"]).parent
    units = json.loads((folder / next(f["path"] for f in m["files"] if f["role"] == "units")).read_text())
    assert ct.validator("c1-sim.schema.json", "units").is_valid(units)
    assert units[9]["bodyId"] == 2**32 + 7 and units[9]["somaIndex"] is None and units[9]["side"] is None
    assert [x["stimulated"] for x in units] == [True, True] + [False] * 8


def test_analysis_json_is_valid(bundle):
    r, m, _ = bundle
    folder = Path(r["bundle"]).parent
    a = json.loads((folder / next(f["path"] for f in m["files"] if f["role"] == "analysis")).read_text())
    assert ct.validator("c5-sim-analysis.schema.json", "analysis").is_valid(a)
    assert ct.analysis_problems(a) == []
    assert a["runRef"]["bundle"] == m["name"] and set(a) >= {"psth", "latency", "cascade", "population"}


def test_spikes_bin_rejects_long_runs(tmp_path):
    with pytest.raises(ValueError, match="2048"):
        write_spikes_bin(tmp_path / "x.spikes.bin", [0], [2048.5], 1)


def test_without_edges_there_is_no_cascade(tmp_path):
    u, t = toy_spikes()
    tr = roi_rate_alpha(u, t, BODY_IDS, ROI_SYNAPSES, 1.0)
    r = export_run_bundle(tmp_path, traces=tr, spike_unit=u, spike_t_s=t, units=UNITS, sim=SIM, react_versions=RV,
                          start=datetime(2026, 1, 1))
    m = json.loads(Path(r["bundle"]).read_text())
    a = json.loads((tmp_path / next(f["path"] for f in m["files"] if f["role"] == "analysis")).read_text())
    assert "cascade" not in a and "psth" in a


def test_multi_trial_run_carries_every_trial(tmp_path):
    """A loom-style schedule: the sidecar, EDF annotations, spikes.h5 /stim and analysis all see every trial."""
    import h5py
    trials = [dict(onMs=200, offMs=260), dict(onMs=500, offMs=560), dict(onMs=800, offMs=860)]
    sim = dict(SIM, protocol="loom", stimulus=dict(types=["S1"], rateHz=150, onMs=200, offMs=260, trials=trials,
               schedule={"source": "flycns.protocols.loom_protocol", "params": {"n_trials": 3, "burst_ms": 60}}))
    u, t = toy_spikes()
    tr = roi_rate_alpha(u, t, BODY_IDS, ROI_SYNAPSES, 1.0)
    r = export_run_bundle(tmp_path, traces=tr, spike_unit=u, spike_t_s=t, units=UNITS, sim=sim, react_versions=RV,
                          edges=EDGES_B, start=datetime(2026, 1, 1), exported_at="2026-12-13T00:00:00Z")
    name = json.loads(Path(r["bundle"]).read_text())["name"]
    side = json.loads((tmp_path / f"{name}.sim.json").read_text())
    assert side["simulation"]["stimulus"]["trials"] == trials
    assert ct.stimulus_problems(side["simulation"]["stimulus"], 1000.0) == []
    assert [a["time"] for a in side["annotations"]] == [0.2, 0.26, 0.5, 0.56, 0.8, 0.86]
    with h5py.File(tmp_path / f"{name}.spikes.h5") as h:
        np.testing.assert_allclose(h["stim"]["start"][()], [0.2, 0.5, 0.8])
        np.testing.assert_allclose(h["stim"]["end"][()], [0.26, 0.56, 0.86])
    a = json.loads((tmp_path / f"{name}.analysis.json").read_text())
    assert a["trials"]["onsetsMs"] == [200.0, 500.0, 800.0] and a["trials"]["nTrials"] == 3
    assert ct.analysis_problems(a) == []
