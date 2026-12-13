# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""EDF+ / spikes.h5 / C2 sidecar export, checked three ways:
  1. pyedflib reads the EDF back (an independent EDF+ implementation);
  2. REACT-EEG's own parsers read it (src/edf.js + the TAL parser cut from App.jsx, via node);
  3. the sidecar validates against contracts/schemas/c2-sim-sidecar.schema.json and the h5 reloads
     with temporaldata.
Everything is written to pytest's tmp_path and deleted afterwards; nothing is committed as a fixture.
"""
import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pyedflib
import pytest

from export.export_edf import (DISPLAY_PEAK_AU, edf_labels, export_sim_dataset, physical_range, scale_for_display,
                               sim_filename, stimulus_annotations, stimulus_windows, validate_sidecar)
from export.roi_proxy import roi_rate_alpha
from export.tests.toy_graph import BODY_IDS, NEURONS, ROI_SYNAPSES, toy_spikes

REACT_ROOT = Path(__file__).resolve().parents[4]
NODE_SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "react_parse.mjs"
VERSION_JS = (REACT_ROOT / "src" / "version.js").read_text(encoding="utf-8")
REACT_VERSIONS = {k: re.search(rf'{c} = "([^"]+)"', VERSION_JS).group(1)
                  for k, c in [("schemaVersion", "SCHEMA_VERSION"), ("pipelineVersion", "PIPELINE_VERSION"),
                               ("appVersion", "APP_VERSION")]}

SIM = dict(flycnsSha="bbc931cd619675e76590851350930e749e256aa7", modelHash="a" * 64, dataManifestDigest="b" * 64,
           seed=0, dtMs=0.1, protocol="custom", silence=None, recordMode="all",
           stimulus=dict(types=["S1"], rateHz=150, onMs=200, offMs=700))
DURATION = 2.5          # not a whole number of 1-s records: exercises padding


@pytest.fixture(scope="module")
def exported(tmp_path_factory):
    out = tmp_path_factory.mktemp("sim")
    u, t = toy_spikes()
    traces = roi_rate_alpha(u, t, BODY_IDS, ROI_SYNAPSES, DURATION)
    units = NEURONS.assign(primaryRoi=None, stimulated=NEURONS.type.eq("S1"), silenced=False)
    paths = export_sim_dataset(out, traces=traces, spike_unit=u, spike_t_s=t, units=units, sim=SIM,
                               react_versions=REACT_VERSIONS, start=datetime(2026, 1, 1),
                               exported_at="2026-12-09T00:00:00.000Z")
    # the files hold the display-scaled traces; compare against those
    return scale_for_display(traces), paths, (u, t)


def lsb(lo, hi):
    return (hi - lo) / 65535


def test_paths_and_name(exported):
    _, p, _ = exported
    name = Path(p["edf"]).name
    assert re.fullmatch(r"FLYCNS-SIM-[0-9A-F]{6}-20260101-001\.edf", name)
    assert Path(p["spikesH5"]).name == name.replace(".edf", ".spikes.h5")
    assert Path(p["sidecar"]).name == name.replace(".edf", ".sim.json")


def test_pyedflib_reads_it_back(exported):
    traces, p, _ = exported
    side = json.loads(Path(p["sidecar"]).read_text())
    with pyedflib.EdfReader(p["edf"]) as r:
        assert r.filetype == pyedflib.FILETYPE_EDFPLUS
        assert r.getSignalLabels() == [f"ROI {x}" for x in traces.rois]
        assert r.datarecord_duration == 1.0
        n = traces.data.shape[1]
        for i in range(r.signals_in_file):
            h = r.getSignalHeader(i)
            assert h["dimension"] == "a.u." and h["sample_frequency"] == 1000
            assert h["transducer"].startswith("SIMULATED flycns roi-rate-alpha/1")
            x = r.readSignal(i)
            q = lsb(h["physical_min"], h["physical_max"])
            assert len(x) == 3000 and np.abs(x[n:]).max() <= q          # zero padding, to 1 LSB
            err = np.abs(x[:n] - traces.data[i]).max()
            assert err <= q, (traces.rois[i], err)
            assert h["physical_min"] == side["simulation"]["channels"][i]["physicalMin"]
        onsets, durs, texts = r.readAnnotations()
        assert list(texts) == ["stim on: S1 150 Hz", "stim off: S1"]
        np.testing.assert_allclose(onsets, [0.2, 0.7]); np.testing.assert_allclose(durs[0], 0.5)
        assert r.getPatientName() == "SIMULATED"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_react_parsers_read_it(exported):
    traces, p, _ = exported
    out = subprocess.run(["node", str(NODE_SCRIPT), p["edf"], str(REACT_ROOT)], capture_output=True, text=True, check=True)
    got = json.loads(out.stdout)
    assert "error" not in got, got
    assert got["channelLabels"] == [f"ROI {x}" for x in traces.rois]
    assert got["physDims"] == ["a.u."] * len(traces.rois)
    assert got["sampleRate"] == 1000 and got["recordDuration"] == 1 and got["numRecords"] == 3
    assert got["totalDuration"] == 3                                  # includes the padded 0.5 s
    side = json.loads(Path(p["sidecar"]).read_text())["simulation"]
    n = traces.data.shape[1]
    for i, ch in enumerate(side["channels"]):
        x = np.array(got["channelData"][i])
        # REACT decodes to float32, so allow 1 LSB plus float32 rounding
        tol = lsb(ch["physicalMin"], ch["physicalMax"]) + 1e-6 * max(abs(ch["physicalMax"]), abs(ch["physicalMin"]))
        assert np.abs(x[:n] - traces.data[i]).max() <= tol
    assert [a["text"] for a in got["annotations"]] == ["stim on: S1 150 Hz", "stim off: S1"]
    assert [a["time"] for a in got["annotations"]] == [0.2, 0.7]
    assert got["annotations"][0]["duration"] == 0.5


def test_sidecar_is_c2_and_matches_react_envelope(exported):
    traces, p, _ = exported
    side = json.loads(Path(p["sidecar"]).read_text())
    validate_sidecar(side)
    assert {k: side[k] for k in REACT_VERSIONS} == REACT_VERSIONS
    assert side["sourceFilename"] == Path(p["edf"]).name
    assert side["annotationCount"] == len(side["annotations"]) == 2
    sim = side["simulation"]
    assert sim["kind"] == "SIMULATED" and "not a biophysical LFP" in sim["notice"]
    assert sim["paddedSamples"] == 500 and sim["durationSec"] == DURATION
    assert sim["recordedUnits"] == {"n": 10, "mode": "all", "missingRoiData": 1}
    assert sim["spikesFile"] == Path(p["spikesH5"]).name


def test_license_matches_the_contract_example(exported):
    # one licence string across C2 and C3 (contracts/INTERFACES.md); MaleCNS CC-BY 4.0 is confirmed
    _, p, _ = exported
    got = json.loads(Path(p["sidecar"]).read_text())["simulation"]["licenses"]["connectome"]
    contract = json.loads((REACT_ROOT / "contracts" / "examples" / "c2-sim-sidecar.json").read_text())
    assert got == contract["simulation"]["licenses"]["connectome"]
    assert "verify" not in got and "by/4.0" in got


def test_display_scale_is_file_wide_and_recorded():
    u, t = toy_spikes()
    raw = roi_rate_alpha(u, t, BODY_IDS, ROI_SYNAPSES, DURATION)
    sc = scale_for_display(raw)
    k = sc.params["auPerEventPerSec"]
    assert abs(np.abs(sc.data).max() - DISPLAY_PEAK_AU) < DISPLAY_PEAK_AU * 1e-5      # largest sample -> 200
    np.testing.assert_allclose(sc.data, raw.data * k)                                  # one factor, all channels
    assert sc.params["displayPeakAu"] == DISPLAY_PEAK_AU and raw.params.get("auPerEventPerSec") is None
    assert float(f"{k:.6g}") == k                                                       # stored at 6 significant digits


def test_sidecar_records_the_display_scale(exported):
    sc, p, _ = exported
    sp = json.loads(Path(p["sidecar"]).read_text())["simulation"]["signalParams"]
    assert sp["auPerEventPerSec"] == sc.params["auPerEventPerSec"] and sp["displayPeakAu"] == DISPLAY_PEAK_AU


def test_sidecar_annotations_parse_like_react(exported):
    # same rules as src/sidecar.js parseAnnotationSidecar: finite time >= 0, duration >= 0, type string
    _, p, _ = exported
    for a in json.loads(Path(p["sidecar"]).read_text())["annotations"]:
        assert a["time"] >= 0 and a["duration"] >= 0 and a["type"] == "Note" and a["channel"] == -1


def test_spikes_h5_round_trips(exported):
    import h5py
    import temporaldata as td
    _, p, (u, t) = exported
    with h5py.File(p["spikesH5"], "r") as h:
        d = td.Data.from_hdf5(h, lazy=False)
        assert h.attrs["kind"] == "SIMULATED"
        np.testing.assert_array_equal(d.spikes.timestamps, np.sort(t))
        assert list(d.units.body_id) == BODY_IDS                       # incl. one > 2^32
        assert d.units.id[0] == f"malecns:{BODY_IDS[0]}"
        assert list(d.units.stimulated) == [True, True] + [False] * 8
        np.testing.assert_allclose([d.stim.start[0], d.stim.end[0]], [0.2, 0.7])


def test_name_is_deterministic_and_changes_with_the_run():
    a = sim_filename({"seed": 0}, 2026)
    assert a == sim_filename({"seed": 0}, 2026)
    assert a != sim_filename({"seed": 1}, 2026)


def test_long_roi_names_are_shortened_uniquely():
    labs = edf_labels(["GNG", "LegNp(T1)(R)", "CentralBrain-unspecified", "CentralBrain-unspecified2"])
    assert labs[:2] == ["ROI GNG", "ROI LegNp(T1)(R)"]
    assert all(len(x) <= 16 for x in labs) and len(set(labs)) == 4


@pytest.mark.parametrize("x", [np.array([0.0, 52000.3]), np.array([-1e-4, 3e-4]), np.zeros(5), np.array([-123456.7, 9.9])])
def test_physical_range_contains_data_and_fits_8_chars(x):
    lo, hi = physical_range(x)
    assert lo <= x.min() and hi >= x.max() and hi > lo
    assert len(f"{lo:g}") <= 8 and len(f"{hi:g}") <= 8


def test_contract_error_writes_nothing(tmp_path):
    u, t = toy_spikes()
    traces = roi_rate_alpha(u, t, BODY_IDS, ROI_SYNAPSES, 1.0)
    bad = dict(SIM, flycnsSha="not-a-sha")
    with pytest.raises(ValueError, match="C2"):
        export_sim_dataset(tmp_path, traces=traces, spike_unit=u, spike_t_s=t, units=NEURONS, sim=bad,
                           react_versions=REACT_VERSIONS, start=datetime(2026, 1, 1))
    assert list(tmp_path.iterdir()) == []


def test_stimulus_after_end_is_rejected(tmp_path):
    u, t = toy_spikes()
    traces = roi_rate_alpha(u, t, BODY_IDS, ROI_SYNAPSES, 1.0)
    late = dict(SIM, stimulus=dict(SIM["stimulus"], offMs=1500))
    with pytest.raises(ValueError, match="after the end"):
        export_sim_dataset(tmp_path, traces=traces, spike_unit=u, spike_t_s=t, units=NEURONS, sim=late,
                           react_versions=REACT_VERSIONS)


def test_stimulus_annotations():
    a = stimulus_annotations(dict(types=["JO-A"], rateHz=150, onMs=200, offMs=700))
    assert a[0]["text"] == "stim on: JO-A 150 Hz" and a[0]["duration"] == 0.5 and a[1]["time"] == 0.7


def test_stimulus_annotations_cover_every_trial():
    stim = dict(types=["LC4"], rateHz=200, onMs=300, offMs=360,
                trials=[dict(onMs=300, offMs=360), dict(onMs=960, offMs=1020), dict(onMs=1620, offMs=1680)])
    a = stimulus_annotations(stim)
    assert [x["time"] for x in a] == [0.3, 0.36, 0.96, 1.02, 1.62, 1.68]
    assert a[0]["text"] == "stim on: LC4 200 Hz trial 1/3" and a[-1]["text"] == "stim off: LC4 trial 3/3"
    assert all(abs(x["duration"] - 0.06) < 1e-12 for x in a[::2])


@pytest.mark.parametrize("trials,msg", [
    ([dict(onMs=310, offMs=360)], "differs"),
    ([dict(onMs=300, offMs=360), dict(onMs=340, offMs=400)], "overlaps"),
    ([dict(onMs=300, offMs=360), dict(onMs=500, offMs=500)], "onMs >= offMs"),
])
def test_stimulus_windows_enforce_contract_rules(trials, msg):
    with pytest.raises(ValueError, match=msg):
        stimulus_windows(dict(types=["LC4"], rateHz=200, onMs=300, offMs=360, trials=trials))
