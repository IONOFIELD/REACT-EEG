# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Read-only C3 routes on 127.0.0.1.

``GET /v1/assets/manifest``, ``/somata.bin``, ``/skeleton/{bodyId}.swc``,
``/synapses?pre=&post=``. Every request needs ``Authorization: Bearer`` equal
to the per-launch serve token (not the neuPrint token). neuPrint is contacted
only when ``fetch_enabled`` is true and the object is not already in the cache.
"""

from __future__ import annotations

import hmac
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from fly_assets.cache import C3_MANIFEST, SOMATA_BIN
from fly_assets.fetch import fetch_skeleton_swc, fetch_synapse_payload
from fly_assets.token import TOKEN_HELP, TokenError
from fly_assets.transform import voxels_to_scene

_SKELETON = re.compile(r"/v1/assets/skeleton/([1-9][0-9]*)\.swc")


def _authorized(header: str | None, token: str) -> bool:
    if not header or not header.startswith("Bearer "):
        return False
    presented = header[len("Bearer "):]
    if len(presented) != len(token):
        return False
    return hmac.compare_digest(presented, token)


def _transform_from_manifest(cache: Path):
    manifest = json.loads((cache / C3_MANIFEST).read_text(encoding="utf-8"))
    offset = manifest["transform"]["offset"]
    axes = manifest["transform"]["axes"]

    def transform(voxels):
        return voxels_to_scene(voxels, offset, axes)

    return transform


class AssetServer:
    def __init__(self, cache: Path, serve_token: str, *, fetch_enabled: bool = False):
        if not serve_token:
            raise ValueError("serve token is required")
        self.cache = Path(cache)
        self.serve_token = serve_token
        self.fetch_enabled = fetch_enabled
        handler = self._handler_class()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        return int(self.httpd.server_address[1])

    def start(self) -> int:
        self.thread.start()
        return self.port

    def stop(self) -> None:
        self.httpd.shutdown()
        self.thread.join(timeout=5)
        self.httpd.server_close()

    def _handler_class(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                if not _authorized(self.headers.get("Authorization"), server.serve_token):
                    self._json(401, {"error": "unauthorized"})
                    return
                parts = urlsplit(self.path)
                try:
                    if parts.path == "/v1/assets/manifest":
                        self._file(server.cache / C3_MANIFEST, "application/json")
                    elif parts.path == "/v1/assets/somata.bin":
                        self._file(server.cache / SOMATA_BIN, "application/octet-stream")
                    elif parts.path == "/v1/assets/synapses":
                        self._synapses(parse_qs(parts.query))
                    else:
                        match = _SKELETON.fullmatch(parts.path)
                        if match:
                            self._skeleton(int(match.group(1)))
                        else:
                            self._json(404, {"error": "not found"})
                except ValueError as exc:
                    self._json(400, {"error": str(exc)})
                except Exception as exc:  # noqa: BLE001 - one error response, no credential
                    self._json(500, {"error": str(exc)})

            def _synapses(self, query):
                pre = _one_int(query.get("pre"))
                post = _one_int(query.get("post"))
                if pre is None and post is None:
                    self._json(400, {"error": "pre or post is required"})
                    return
                if not server.fetch_enabled:
                    self._json(
                        404,
                        {"error": "synapse coordinates are on demand; start with --fetch to query neuPrint"},
                    )
                    return
                try:
                    payload = fetch_synapse_payload(pre, post, _transform_from_manifest(server.cache))
                except TokenError:
                    self._json(503, {"error": TOKEN_HELP})
                    return
                body = json.dumps(payload).encode()
                self._bytes(200, "application/json", body)

            def _skeleton(self, body_id: int):
                path = server.cache / "skeletons" / f"{body_id}.swc"
                if path.is_file():
                    self._file(path, "text/plain; charset=utf-8")
                    return
                if not server.fetch_enabled:
                    self._json(404, {"error": f"skeleton {body_id} is not cached; start with --fetch"})
                    return
                try:
                    text = fetch_skeleton_swc(body_id, _transform_from_manifest(server.cache))
                except TokenError:
                    self._json(503, {"error": TOKEN_HELP})
                    return
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
                self._bytes(200, "text/plain; charset=utf-8", text.encode())

            def _file(self, path: Path, content_type: str):
                if not path.is_file():
                    self._json(404, {"error": f"{path.name} is not in the cache. The neuPrint build has not been run."})
                    return
                self._bytes(200, content_type, path.read_bytes())

            def _json(self, status: int, payload: dict):
                self._bytes(status, "application/json", json.dumps(payload).encode())

            def _bytes(self, status: int, content_type: str, body: bytes):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler


def _one_int(values) -> int | None:
    if not values:
        return None
    text = values[0]
    if not re.fullmatch(r"[1-9][0-9]*", text):
        raise ValueError(f"expected a positive integer, got {text!r}")
    return int(text)
