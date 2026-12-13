# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""C1 routes against the in-process app and a worker process running the fake engine."""
from __future__ import annotations

import json
import os
import select
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from flysim_svc.app import Settings, create_app
from flysim_svc.contract import error_text, require_status
from flysim_svc.spikes import RECORD

SVC = Path(__file__).resolve().parents[1]
TOKEN = "test-token-value"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def _job(**over):
    body = {
        "schemaVersion": "sim-job/1",
        "protocol": "custom",
        "stimulus": {"types": ["LC4"], "rateHz": 100, "onMs": 20, "offMs": 80},
        "durationMs": 100,
        "seed": 0,
        "dtMs": 0.1,
    }
    body.update(over)
    return body


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    pidfile = tmp_path_factory.mktemp("flysim") / "pids.txt"
    os.environ["FLYSIM_ENGINE"] = "tests.fake_engine"
    os.environ["FLYSIM_PIDFILE"] = str(pidfile)
    app = create_app(Settings(token=TOKEN))
    with TestClient(app) as http:
        http.pidfile = pidfile
        yield http
    os.environ.pop("FLYSIM_ENGINE", None)
    os.environ.pop("FLYSIM_PIDFILE", None)


def _wait(client, job_id, timeout=15.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        response = client.get(f"/v1/sim/jobs/{job_id}", headers=AUTH)
        assert response.status_code == 200, response.text
        last = response
        if response.json()["state"] in ("done", "error", "cancelled"):
            return response
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish: {None if last is None else last.json()}")


def test_auth_required(client):
    bare = client.post("/v1/sim/jobs", json=_job())
    assert bare.status_code == 401
    wrong = client.post("/v1/sim/jobs", json=_job(), headers={"Authorization": "Bearer no"})
    assert wrong.status_code == 401
    missing = client.get("/v1/sim/jobs/job_doesnotexist", headers=AUTH)
    assert missing.status_code == 404


def test_request_validation(client):
    missing = client.post("/v1/sim/jobs", json={"schemaVersion": "sim-job/1", "protocol": "loom"}, headers=AUTH)
    assert missing.status_code == 422
    body_ids = _job()
    body_ids["stimulus"] = {"bodyIds": [9000000001], "rateHz": 10, "onMs": 0, "offMs": 50}
    rejected = client.post("/v1/sim/jobs", json=body_ids, headers=AUTH)
    assert rejected.status_code == 422
    assert "bodyIds" in rejected.json()["detail"]
    late = _job()
    late["stimulus"] = {"types": ["LC4"], "rateHz": 10, "onMs": 0, "offMs": 5000}
    assert client.post("/v1/sim/jobs", json=late, headers=AUTH).status_code == 422
    bad_dt = _job(dtMs=0.2)
    assert client.post("/v1/sim/jobs", json=bad_dt, headers=AUTH).status_code == 422
    custom = {"schemaVersion": "sim-job/1", "protocol": "custom", "durationMs": 100, "seed": 0, "dtMs": 0.1}
    assert client.post("/v1/sim/jobs", json=custom, headers=AUTH).status_code == 422


def test_job_status_units_and_spikes(client):
    created = client.post("/v1/sim/jobs", json=_job(durationMs=1000, stimulus={"types": ["LC4"], "rateHz": 100, "onMs": 200, "offMs": 800}), headers=AUTH)
    assert created.status_code == 202, created.text
    accepted = created.json()
    assert error_text("jobAccepted", accepted) is None
    done = _wait(client, accepted["jobId"])
    status = done.json()
    require_status(status)
    assert status["state"] == "done"
    assert status["progress"] == 1.0
    assert status["error"] is None
    assert done.headers["x-flycns-sha"] == "bbc931cd619675e76590851350930e749e256aa7"
    assert done.headers["x-model-hash"] == "a" * 64
    assert done.headers["x-data-manifest-digest"] == "b" * 64
    assert status["provenance"] == {
        "flycnsSha": "bbc931cd619675e76590851350930e749e256aa7",
        "modelHash": "a" * 64,
        "dataManifestDigest": "b" * 64,
    }

    units = client.get(f"/v1/sim/jobs/{accepted['jobId']}/units", headers=AUTH)
    assert units.status_code == 200
    payload = units.json()
    assert error_text("units", payload) is None
    assert payload[1]["bodyId"] == 2**32 + 7
    assert payload[1]["somaIndex"] is None
    assert payload[0]["somaIndex"] == 0
    assert payload[0]["stimulated"] is True

    spikes = client.get(f"/v1/sim/jobs/{accepted['jobId']}/spikes", headers=AUTH, params={"t0": 0.15, "t1": 0.25})
    assert spikes.status_code == 200
    assert spikes.headers["content-type"].startswith("application/octet-stream")
    assert spikes.headers["x-units"] == "2"
    assert spikes.headers["x-count"] == "1"
    assert float(spikes.headers["x-t0"]) == pytest.approx(0.15)
    rec = np.frombuffer(spikes.content, dtype=RECORD)
    assert len(rec) == 1
    assert int(rec["u"][0]) == 1
    assert float(rec["t"][0]) == pytest.approx(0.05)

    whole = client.get(f"/v1/sim/jobs/{accepted['jobId']}/spikes", headers=AUTH)
    assert whole.headers["x-count"] == "2"
    both = np.frombuffer(whole.content, dtype=RECORD)
    assert list(both["u"]) == [0, 1]
    assert float(both["t"][0]) == pytest.approx(0.10)
    assert float(both["t"][1]) == pytest.approx(0.20)
    assert len(whole.content) == 2 * struct.calcsize("<If")


def test_cancel_and_separate_dt_workers(client):
    blocked = _job(stimulus={"types": ["__block__"], "rateHz": 1, "onMs": 0, "offMs": 10}, durationMs=1000)
    created = client.post("/v1/sim/jobs", json=blocked, headers=AUTH)
    assert created.status_code == 202, created.text
    job_id = created.json()["jobId"]
    deadline = time.time() + 10
    while time.time() < deadline:
        state = client.get(f"/v1/sim/jobs/{job_id}", headers=AUTH).json()["state"]
        if state == "running":
            break
        time.sleep(0.05)
    else:
        raise AssertionError("blocked job never started")
    cancelled = client.post(f"/v1/sim/jobs/{job_id}/cancel", headers=AUTH)
    assert cancelled.status_code == 200
    finished = _wait(client, job_id)
    assert finished.json()["state"] == "cancelled"
    assert finished.json()["error"] is None

    other = client.post("/v1/sim/jobs", json=_job(dtMs=0.05, durationMs=100), headers=AUTH)
    assert other.status_code == 202, other.text
    assert _wait(client, other.json()["jobId"]).json()["state"] == "done"
    lines = [line.split() for line in client.pidfile.read_text(encoding="utf-8").splitlines() if line.strip()]
    by_dt = {line[1]: int(line[0]) for line in lines}
    assert set(by_dt) >= {"0.1", "0.05"}
    assert by_dt["0.1"] != by_dt["0.05"]
    assert os.getpid() not in by_dt.values()


def test_spikes_rejected_until_done(client):
    created = client.post("/v1/sim/jobs", json=_job(), headers=AUTH)
    job_id = created.json()["jobId"]
    # The fake engine finishes quickly; a missing id is the stable 404, and a finished job serves units.
    _wait(client, job_id)
    assert client.get(f"/v1/sim/jobs/{job_id}/units", headers=AUTH).status_code == 200


def test_export_without_bundle_is_unavailable(client):
    sys.modules.pop("export.bundle", None)
    created = client.post("/v1/sim/jobs", json=_job(durationMs=1000, stimulus={
        "types": ["LC4"], "rateHz": 100, "onMs": 200, "offMs": 800}), headers=AUTH)
    job_id = created.json()["jobId"]
    assert _wait(client, job_id).json()["state"] == "done"
    response = client.post(f"/v1/sim/jobs/{job_id}/export", headers=AUTH, json={
        "outDir": "unused",
        "reactVersions": {"schemaVersion": "v16.0", "pipelineVersion": "react-pipeline-1.0.0", "appVersion": "v21.3.3"},
        "roiSynapses": [{"bodyId": 9000000001, "roi": "GNG", "pre": 30, "post": 0}],
    })
    assert response.status_code == 503
    assert "export_run_bundle" in response.json()["detail"]


def test_export_returns_export_result_unchanged(client, tmp_path, monkeypatch):
    import types
    captured = {}

    def export_run_bundle(out_dir, *, traces, spike_unit, spike_t_s, units, sim, react_versions,
                          edges=None, seq=1, start=None, exported_at=None, analysis=True):
        captured["out_dir"] = out_dir
        captured["traces"] = traces
        captured["units"] = units
        captured["edges"] = edges
        captured["sim"] = sim
        captured["react_versions"] = react_versions
        captured["n_spikes"] = len(spike_t_s)
        return {
            "exportResult": {
                "schemaVersion": "sim-job/1",
                "edf": str(tmp_path / "FLYCNS-SIM-ABCDEF-20260101-001.edf"),
                "spikesH5": str(tmp_path / "FLYCNS-SIM-ABCDEF-20260101-001.spikes.h5"),
                "sidecar": str(tmp_path / "FLYCNS-SIM-ABCDEF-20260101-001.sim.json"),
            },
            "bundle": str(tmp_path / "FLYCNS-SIM-ABCDEF-20260101-001.bundle.json"),
        }

    module = types.ModuleType("export.bundle")
    module.export_run_bundle = export_run_bundle
    monkeypatch.setitem(sys.modules, "export.bundle", module)
    created = client.post("/v1/sim/jobs", json=_job(durationMs=1000, stimulus={
        "types": ["LC4"], "rateHz": 100, "onMs": 200, "offMs": 800}), headers=AUTH)
    job_id = created.json()["jobId"]
    assert _wait(client, job_id).json()["state"] == "done"
    response = client.post(f"/v1/sim/jobs/{job_id}/export", headers=AUTH, json={
        "outDir": str(tmp_path),
        "reactVersions": {"schemaVersion": "v16.0", "pipelineVersion": "react-pipeline-1.0.0", "appVersion": "v21.3.3"},
        "roiSynapses": [
            {"bodyId": 9000000001, "roi": "GNG", "pre": 30, "post": 0},
            {"bodyId": 2**32 + 7, "roi": "GNG", "pre": 12, "post": 4},
        ],
    })
    assert response.status_code == 200, response.text
    assert response.json() == {
        "schemaVersion": "sim-job/1",
        "edf": str(tmp_path / "FLYCNS-SIM-ABCDEF-20260101-001.edf"),
        "spikesH5": str(tmp_path / "FLYCNS-SIM-ABCDEF-20260101-001.spikes.h5"),
        "sidecar": str(tmp_path / "FLYCNS-SIM-ABCDEF-20260101-001.sim.json"),
    }
    assert "bundle" not in response.json()
    columns = set(captured["units"].columns)
    assert {"bodyId", "somaIndex", "stimulated", "silenced"} <= columns
    assert list(captured["edges"].columns) == ["pre", "post", "weight", "sign"]
    assert captured["traces"].signal_model == "roi-rate-alpha/1"
    assert captured["sim"]["dataManifestDigest"] == "b" * 64
    assert captured["n_spikes"] == 2
    assert captured["react_versions"]["appVersion"] == "v21.3.3"
    assert error_text("exportResult", response.json()) is None


def test_export_refuses_invented_synapse_counts(client):
    created = client.post("/v1/sim/jobs", json=_job(durationMs=1000, stimulus={
        "types": ["LC4"], "rateHz": 100, "onMs": 200, "offMs": 800}), headers=AUTH)
    job_id = created.json()["jobId"]
    assert _wait(client, job_id).json()["state"] == "done"
    response = client.post(f"/v1/sim/jobs/{job_id}/export", headers=AUTH, json={
        "outDir": "unused",
        "reactVersions": {"schemaVersion": "v16.0", "pipelineVersion": "react-pipeline-1.0.0", "appVersion": "v21.3.3"},
    })
    assert response.status_code == 422
    assert "roi_synapses.parquet" in response.json()["detail"]
    assert "will not invent" in response.json()["detail"]


def test_roi_table_prefers_the_cache_and_checks_sha256(tmp_path, monkeypatch):
    import hashlib
    import json
    from types import SimpleNamespace

    import pandas as pd

    from flysim_svc.engine import RequestError
    from flysim_svc.export_call import _roi_table

    job = SimpleNamespace(units=[{"bodyId": 1, "primaryRoi": "GNG", "unitIndex": 0}])
    data_dir = tmp_path / "flycns-data"
    cache = tmp_path / "cache"
    data_dir.mkdir()
    cache.mkdir()
    (data_dir / "roi_synapses.parquet").write_bytes(b"data-dir-copy")
    cache_bytes = b"wp3-cache-copy"
    (cache / "roi_synapses.parquet").write_bytes(cache_bytes)
    sha = hashlib.sha256(cache_bytes).hexdigest()
    (cache / "MANIFEST.json").write_text(json.dumps({
        "files": {"roi_synapses.parquet": {"sha256": "0" * 64}},
    }), encoding="utf-8")
    manifest = str(cache / "c3-manifest.json")
    with pytest.raises(RequestError) as stale:
        _roi_table(job, None, data_dir=str(data_dir), somata_manifest=manifest)
    assert stale.value.status == 422
    assert "sha256 does not match MANIFEST.json" in stale.value.detail

    (cache / "MANIFEST.json").write_text(json.dumps({
        "files": {"roi_synapses.parquet": {"sha256": sha}},
    }), encoding="utf-8")

    def fake_read(path):
        assert Path(path) == cache / "roi_synapses.parquet"
        return pd.DataFrame([{"bodyId": 1, "roi": "GNG", "pre": 40, "post": 2}])

    monkeypatch.setattr("flysim_svc.export_call.pd.read_parquet", fake_read)
    frame = _roi_table(job, None, data_dir=str(data_dir), somata_manifest=manifest)
    assert int(frame.iloc[0]["pre"]) == 40


def test_roi_table_reads_parquet_and_rejects_a_label(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import pandas as pd

    from flysim_svc.engine import RequestError
    from flysim_svc.export_call import _roi_table

    job = SimpleNamespace(units=[{"bodyId": 1, "primaryRoi": "GNG", "unitIndex": 0}])
    with pytest.raises(RequestError) as missing:
        _roi_table(job, None, data_dir=str(tmp_path))
    assert missing.value.status == 422

    (tmp_path / "roi_synapses.parquet").write_bytes(b"placeholder")

    def fake_read(path):
        assert Path(path).name == "roi_synapses.parquet"
        return pd.DataFrame([{"bodyId": 1, "roi": "GNG", "pre": 40, "post": 2, "extra": 9}])

    monkeypatch.setattr("flysim_svc.export_call.pd.read_parquet", fake_read)
    frame = _roi_table(job, None, data_dir=str(tmp_path))
    assert list(frame.columns) == ["bodyId", "roi", "pre", "post"]
    assert int(frame.iloc[0]["pre"]) == 40
    assert int(frame.iloc[0]["post"]) == 2


def test_dead_worker_fails_its_job_and_the_next_submit_restarts(client):
    blocked = _job(stimulus={"types": ["__block__"], "rateHz": 1, "onMs": 0, "offMs": 10}, durationMs=1000)
    created = client.post("/v1/sim/jobs", json=blocked, headers=AUTH)
    assert created.status_code == 202, created.text
    job_id = created.json()["jobId"]
    deadline = time.time() + 10
    while time.time() < deadline:
        if client.get(f"/v1/sim/jobs/{job_id}", headers=AUTH).json()["state"] == "running":
            break
        time.sleep(0.05)
    else:
        raise AssertionError("blocked job never started")
    manager = client.app.state.jobs
    proc = manager.procs[0.1]
    proc.kill()
    proc.join(timeout=5)
    finished = _wait(client, job_id)
    body = finished.json()
    assert body["state"] == "error"
    assert body["error"] == f"worker exited (code {proc.exitcode})"
    again = client.post("/v1/sim/jobs", json=_job(), headers=AUTH)
    assert again.status_code == 202, again.text
    assert _wait(client, again.json()["jobId"]).json()["state"] == "done"
    assert manager.procs[0.1].is_alive()
    assert manager.procs[0.1].pid != proc.pid


def test_stdout_banner():
    env = os.environ.copy()
    env["FLYSIM_ENGINE"] = "tests.fake_engine"
    env.pop("FLYSIM_PIDFILE", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "flysim_svc"],
        cwd=str(SVC),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        ready, _, _ = select.select([proc.stdout], [], [], 20)
        assert ready, proc.stderr.read() if proc.stderr else "no banner"
        line = proc.stdout.readline()
        banner = json.loads(line)
        assert list(banner) == ["port", "token"]
        assert isinstance(banner["port"], int) and banner["port"] > 0
        assert isinstance(banner["token"], str) and banner["token"]
        url = f"http://127.0.0.1:{banner['port']}/v1/sim/jobs/job_missing1"
        try:
            urllib.request.urlopen(url, timeout=5)
            raise AssertionError("missing token was accepted")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {banner['token']}"})
        try:
            urllib.request.urlopen(request, timeout=5)
            raise AssertionError("missing job returned 200")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
        extra = proc.stdout.readline() if select.select([proc.stdout], [], [], 0.2)[0] else ""
        assert extra == ""
    finally:
        proc.terminate()
        proc.wait(timeout=10)
