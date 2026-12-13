# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Token lookup never writes, the pull is mockable, and the C3 routes require a bearer token."""

import json
import sys
import types
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from fly_assets.cli import main
from fly_assets.fetch import fetch_skeleton_swc, fetch_synapse_payload, pull_neurons
from fly_assets.schemautil import validate
from fly_assets.serve import AssetServer
from fly_assets.skeleton import swc_from_frame
from fly_assets.synapses import payload_from_connection_frame, select_synapses
from fly_assets.token import TokenError, resolve_token
from fly_assets.transform import voxels_to_scene

TOKEN = "unit-test-token-do-not-leak"
SERVE = "serve-test-token"


def _clear_env(monkeypatch, tmp_path=None):
    monkeypatch.delenv("NEUPRINT_TOKEN", raising=False)
    monkeypatch.delenv("NEUPRINT_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.setattr("fly_assets.token._keychain_token", lambda: None)
    # never the developer's real ~/.neuprint_token: a file in a folder that is always empty
    import tempfile
    empty = Path(tempfile.mkdtemp(prefix="no-token-")) / ".neuprint_token"
    monkeypatch.setattr("fly_assets.token.TOKEN_FILE", empty)


def test_missing_token_writes_nothing(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    with pytest.raises(TokenError, match="NEUPRINT_APPLICATION_CREDENTIALS"):
        pull_neurons(tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert main(["token-status"]) == 2
    assert main(["build", "--cache", str(tmp_path)]) == 2
    assert list(tmp_path.iterdir()) == []


def test_env_beats_keychain_and_keychain_is_not_written(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("NEUPRINT_TOKEN", TOKEN)
    wrote = []

    def forbid(*_args, **_kwargs):
        wrote.append("set")
        raise AssertionError("token must not be written")

    fake = types.ModuleType("keyring")
    fake.get_password = lambda service, user: "from-keychain"
    fake.set_password = forbid
    monkeypatch.setitem(sys.modules, "keyring", fake)
    token, source = resolve_token()
    assert token == TOKEN and source == "NEUPRINT_TOKEN"
    assert wrote == []


def test_keychain_is_read_only(monkeypatch):
    monkeypatch.delenv("NEUPRINT_TOKEN", raising=False)
    monkeypatch.delenv("NEUPRINT_APPLICATION_CREDENTIALS", raising=False)
    fake = types.ModuleType("keyring")

    def get_password(service, user):
        if (service, user) == ("neuprint.janelia.org", "token"):
            return "from-keychain"
        return None

    fake.get_password = get_password
    fake.set_password = lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("write"))
    monkeypatch.setitem(sys.modules, "keyring", fake)
    token, source = resolve_token()
    assert token == "from-keychain"
    assert source == "keyring:neuprint.janelia.org"


def _install_fake_neuprint(monkeypatch):
    captured = {}

    class FakeClient:
        def __init__(self, host, dataset, token):
            captured["token"] = token
            captured["host"] = host
            captured["dataset"] = dataset
            self.primary_rois = ["GNG", "SAD"]

    def fetch_custom(query, client):
        captured["query"] = query
        return pd.DataFrame(
            [
                {
                    "bodyId": 10,
                    "roiInfo": {"GNG": {"pre": 1, "post": 2}, "OL(R)": {"pre": 5, "post": 5}},
                    "somaLocation": {"coordinates": [0, 0, 0]},
                    "superclass": "sensory",
                    "consensusNt": None,
                    "predictedNt": "acetylcholine",
                },
                {
                    "bodyId": 2**32 + 7,
                    "roiInfo": json.dumps({"GNG": {"pre": 0, "post": 3}, "SAD": {"pre": 0, "post": 0}}),
                    "somaLocation": {"coordinates": [1000, 0, 0]},
                    "superclass": "descending_neuron",
                    "consensusNt": "GABA",
                    "predictedNt": "acetylcholine",
                },
            ]
        )

    mod = types.ModuleType("neuprint")
    mod.Client = FakeClient
    mod.fetch_custom = fetch_custom
    monkeypatch.setitem(sys.modules, "neuprint", mod)
    return captured


def test_pull_uses_token_in_memory_only(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("NEUPRINT_TOKEN", TOKEN)
    captured = _install_fake_neuprint(monkeypatch)
    summary = pull_neurons(tmp_path, built_at="2026-12-10T00:00:00Z")
    assert captured["token"] == TOKEN
    assert captured["dataset"] == "male-cns:v1.0"
    assert summary["tokenSource"] == "NEUPRINT_TOKEN"
    assert summary["rows"] == 2
    assert summary["somata"] == 2
    assert summary["primaryRois"] == 2
    raw = b"".join(path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())
    assert TOKEN.encode() not in raw
    text = json.dumps(summary)
    assert TOKEN not in text


def test_synapse_cap_and_swc_transform():
    rows = [
        {"pre": 2, "post": 1, "xyz": [0.0, 0.0, 1.0], "roi": "GNG", "nt": "gaba"},
        {"pre": 2, "post": 1, "xyz": [0.0, 0.0, 0.0], "roi": "GNG", "nt": "gaba"},
        {"pre": 3, "post": 9, "xyz": [1.0, 0.0, 0.0], "roi": None, "nt": None},
    ]
    payload = select_synapses(rows, pre=2, post=None, cap=1)
    assert payload["truncated"] is True
    assert payload["synapses"] == [rows[1]]
    frame = pd.DataFrame(
        [
            {
                "bodyId_pre": 10,
                "bodyId_post": 12,
                "x_pre": 0.0,
                "y_pre": 0.0,
                "z_pre": 1000.0,
                "roi_pre": "GNG",
            }
        ]
    )

    def transform(voxels):
        return voxels_to_scene(voxels, [0.0, 0.0, 0.0], "+x-z+y")

    converted = payload_from_connection_frame(frame, transform, {10: "GABA"})
    # +x -z +y on (0, 0, 8 µm) is (0, -8, 0).
    assert converted["synapses"][0]["xyz"][1] == pytest.approx(-8.0)
    assert converted["synapses"][0]["nt"] == "gaba"
    assert converted["truncated"] is False
    sk = pd.DataFrame(
        {
            "rowId": [1, 2],
            "link": [-1, 1],
            "x": [0.0, 0.0],
            "y": [0.0, 0.0],
            "z": [0.0, 1000.0],
            "radius": [1000.0, np.nan],
        }
    )
    text = swc_from_frame(sk, transform, 10)
    assert "\n2 0 0.000000 -8.000000 0.000000 0.008000 1\n" in text
    assert "1 0 0.000000 0.000000 0.000000 8.000000 -1" in text


def test_live_helpers_are_patched(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("NEUPRINT_APPLICATION_CREDENTIALS", TOKEN)
    calls = {}

    class FakeClient:
        def __init__(self, host, dataset, token):
            calls["token"] = token

    def fetch_synapse_connections(source, target, client):
        calls["source"] = source
        return pd.DataFrame(
            [{"bodyId_pre": 4, "bodyId_post": 5, "x_pre": 0, "y_pre": 0, "z_pre": 0, "roi_pre": "GNG"}]
        )

    def fetch_custom(query, client):
        return pd.DataFrame([{"bodyId": 4, "consensusNt": None, "predictedNt": "glutamate"}])

    def fetch_skeleton(body, format, client):
        calls["body"] = body
        return pd.DataFrame(
            {"rowId": [1], "link": [-1], "x": [0.0], "y": [0.0], "z": [0.0], "radius": [1.0]}
        )

    class NC:
        def __init__(self, bodyId):
            self.bodyId = bodyId

    mod = types.ModuleType("neuprint")
    mod.Client = FakeClient
    mod.NeuronCriteria = NC
    mod.fetch_custom = fetch_custom
    mod.fetch_synapse_connections = fetch_synapse_connections
    mod.fetch_skeleton = fetch_skeleton
    monkeypatch.setitem(sys.modules, "neuprint", mod)

    def identity(voxels):
        return voxels

    payload = fetch_synapse_payload(4, None, identity, cap=10)
    assert payload["synapses"][0]["nt"] == "glutamate"
    assert calls["token"] == TOKEN
    text = fetch_skeleton_swc(4, identity)
    assert calls["body"] == 4
    assert text.startswith("# fly-assets skeleton\n")
    assert TOKEN not in text


def test_routes(tmp_path):
    from tests.test_somata_and_cache import neuron_frame

    from fly_assets.cache import build_cache

    build_cache(tmp_path, neuron_frame(), ["GNG", "SAD"], built_at="2026-12-10T00:00:00Z")
    (tmp_path / "skeletons").mkdir()
    (tmp_path / "skeletons" / "10.swc").write_text("# cached\n1 0 0 0 0 1 -1\n", encoding="utf-8")
    server = AssetServer(tmp_path, SERVE, fetch_enabled=False)
    port = server.start()
    try:
        manifest = _get(port, "/v1/assets/manifest", SERVE)
        assert manifest.status == 200
        body = json.loads(manifest.read())
        assert body["schemaVersion"] == "assets/2"
        assert body["somata"]["bytes"] == 67
        somata = _get(port, "/v1/assets/somata.bin", SERVE)
        assert somata.status == 200
        assert len(somata.read()) == 67
        swc = _get(port, "/v1/assets/skeleton/10.swc", SERVE)
        assert swc.status == 200
        assert b"cached" in swc.read()
        missing = _get(port, "/v1/assets/skeleton/99.swc", SERVE)
        assert missing.status == 404
        denied = _get(port, "/v1/assets/manifest", None)
        assert denied.status == 401
        synapses = _get(port, "/v1/assets/synapses?pre=10", SERVE)
        assert synapses.status == 404
    finally:
        server.stop()


def test_synapses_route_validates_assets_2(tmp_path, monkeypatch):
    from tests.test_somata_and_cache import neuron_frame

    from fly_assets.cache import build_cache

    build_cache(tmp_path, neuron_frame(), ["GNG", "SAD"], built_at="2026-12-10T00:00:00Z")

    def fake(pre, post, transform, cap=5000):
        return select_synapses(
            [
                {
                    "pre": 10,
                    "post": 12,
                    "xyz": [1.0, -2.5, 3.0],
                    "roi": "GNG",
                    "nt": "acetylcholine",
                }
            ],
            pre=pre,
            post=post,
            cap=cap,
        )

    monkeypatch.setattr("fly_assets.serve.fetch_synapse_payload", fake)
    server = AssetServer(tmp_path, SERVE, fetch_enabled=True)
    port = server.start()
    try:
        response = _get(port, "/v1/assets/synapses?pre=10&post=12", SERVE)
        assert response.status == 200
        payload = json.loads(response.read())
        validate("synapses", payload)
        assert payload["schemaVersion"] == "assets/2"
        assert payload["truncated"] is False
        assert payload["synapses"][0]["pre"] == 10
    finally:
        server.stop()


def _get(port, path, token):
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return _Response(response.status, response.read())
    except urllib.error.HTTPError as exc:
        return _Response(exc.code, exc.read())


class _Response:
    def __init__(self, status, body):
        self.status = status
        self._body = body

    def read(self):
        return self._body



# ── the token file FLYCNS setup used to write: same lookup order as FLYCNS, read only ─────────────
FILE_TOKEN = "file-token-0123456789abcdefghijklmnopqrstuvwxyz"


@pytest.mark.parametrize("encode", [
    lambda t: t.encode("utf-8") + b"\n",
    lambda t: b"\xef\xbb\xbf" + t.encode("utf-8") + b"\r\n",          # UTF-8 with BOM
    lambda t: (t + "\r\n").encode("utf-16"),                           # PowerShell 5 `echo > file`
], ids=["utf8", "utf8-bom", "utf16-powershell"])
def test_token_file_is_found_like_flycns_finds_it(tmp_path, monkeypatch, encode):
    _clear_env(monkeypatch)
    f = tmp_path / ".neuprint_token"
    f.write_bytes(encode(FILE_TOKEN))
    monkeypatch.setattr("fly_assets.token.TOKEN_FILE", f)
    before = (f.read_bytes(), f.stat().st_mtime_ns)
    token, source = resolve_token()
    assert token == FILE_TOKEN and source == "file:~/.neuprint_token"
    assert (f.read_bytes(), f.stat().st_mtime_ns) == before          # read only


def test_keychain_beats_file_and_env_beats_both(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    f = tmp_path / ".neuprint_token"
    f.write_text(FILE_TOKEN, encoding="utf-8")
    monkeypatch.setattr("fly_assets.token.TOKEN_FILE", f)
    monkeypatch.setattr("fly_assets.token._keychain_token", lambda: "from-keychain")
    assert resolve_token() == ("from-keychain", "keyring:neuprint.janelia.org")
    monkeypatch.setenv("NEUPRINT_TOKEN", TOKEN)
    assert resolve_token() == (TOKEN, "NEUPRINT_TOKEN")


def test_token_status_names_the_file_not_the_value(tmp_path, monkeypatch, capsys):
    _clear_env(monkeypatch)
    f = tmp_path / ".neuprint_token"
    f.write_text(FILE_TOKEN, encoding="utf-8")
    monkeypatch.setattr("fly_assets.token.TOKEN_FILE", f)
    assert main(["token-status"]) == 0
    out = capsys.readouterr()
    assert FILE_TOKEN not in out.out + out.err
    assert ".neuprint_token" in out.out + out.err


def test_empty_or_missing_file_is_no_token(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    f = tmp_path / ".neuprint_token"
    f.write_bytes(b"  \r\n")
    monkeypatch.setattr("fly_assets.token.TOKEN_FILE", f)
    assert resolve_token() == (None, None)
    with pytest.raises(TokenError, match="setup.cmd"):
        pull_neurons(tmp_path / "cache")
