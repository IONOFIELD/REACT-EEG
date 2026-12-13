# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""C1 HTTP API. Binds 127.0.0.1 on an ephemeral port and requires a bearer token."""
from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import os
import re
import secrets
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from flysim_svc.contract import require, require_status as _require_status
from flysim_svc.engine import RequestError, check_request
from flysim_svc.export_call import export_job
from flysim_svc.jobs import Job, JobManager
from flysim_svc.spikes import encode_spikes, format_f64, slice_spikes

JOB_ID = re.compile(r"^[A-Za-z0-9_-]{6,64}$")


@dataclass
class Settings:
    token: str
    data_dir: str | None = None
    somata_manifest: str | None = None


def _authorized(header: str, token: str) -> bool:
    expected = f"Bearer {token}"
    if len(header) != len(expected):
        return False
    return hmac.compare_digest(header, expected)


def _provenance_headers(job: Job) -> dict[str, str]:
    provenance = job.provenance
    if not provenance:
        return {}
    headers = {}
    if provenance.get("flycnsSha"):
        headers["X-Flycns-Sha"] = str(provenance["flycnsSha"])
    if provenance.get("modelHash"):
        headers["X-Model-Hash"] = str(provenance["modelHash"])
    digest = provenance.get("dataManifestDigest")
    headers["X-Data-Manifest-Digest"] = "" if digest is None else str(digest)
    return headers


def _error(status: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status)


def create_app(settings: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.jobs = JobManager(settings.data_dir, settings.somata_manifest)
        yield
        app.state.jobs.close()

    app = FastAPI(title="flysim-svc", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings

    @app.middleware("http")
    async def bearer(request: Request, call_next):
        if not _authorized(request.headers.get("authorization", ""), settings.token):
            return _error(401, "unauthorized")
        return await call_next(request)

    def manager() -> JobManager:
        return app.state.jobs

    def take(job_id: str) -> Job:
        if not JOB_ID.fullmatch(job_id):
            raise KeyError(job_id)
        return manager().get(job_id)

    @app.post("/v1/sim/jobs")
    async def create_job(request: Request):
        try:
            payload = await request.json()
        except Exception:
            return _error(422, "body must be JSON")
        if not isinstance(payload, dict):
            return _error(422, "jobRequest must be an object")
        try:
            checked = check_request(payload)
            job_id = manager().submit(checked)
        except RequestError as exc:
            return _error(exc.status, exc.detail)
        body = {"schemaVersion": "sim-job/1", "jobId": job_id}
        require("jobAccepted", body)
        return JSONResponse(body, status_code=202)

    @app.get("/v1/sim/jobs/{job_id}")
    async def job_status(job_id: str):
        try:
            job = take(job_id)
        except KeyError:
            return _error(404, "no such job")
        body = job.status()
        _require_status(body)
        return JSONResponse(body, headers=_provenance_headers(job))

    @app.post("/v1/sim/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str):
        try:
            job = manager().cancel(job_id) if JOB_ID.fullmatch(job_id) else None
        except KeyError:
            job = None
        if job is None:
            return _error(404, "no such job")
        body = job.status()
        _require_status(body)
        return JSONResponse(body, headers=_provenance_headers(job))

    @app.get("/v1/sim/jobs/{job_id}/units")
    async def job_units(job_id: str):
        try:
            job = take(job_id)
        except KeyError:
            return _error(404, "no such job")
        if job.state != "done":
            return _error(409, f"job is {job.state}")
        require("units", job.units)
        return JSONResponse(job.units, headers=_provenance_headers(job))

    @app.get("/v1/sim/jobs/{job_id}/spikes")
    async def job_spikes(job_id: str, request: Request):
        try:
            job = take(job_id)
        except KeyError:
            return _error(404, "no such job")
        if job.state != "done":
            return _error(409, f"job is {job.state}")
        try:
            t0 = _query_float(request, "t0", 0.0)
            t1 = _query_float(request, "t1", float(job.request["durationMs"]) / 1000.0)
        except RequestError as exc:
            return _error(exc.status, exc.detail)
        if t0 < 0 or t1 <= t0:
            return _error(422, "need 0 <= t0 < t1 (seconds)")
        unit, times = slice_spikes(job.spike_unit, job.spike_t_s, t0, t1)
        payload = encode_spikes(unit, times, t0)
        headers = {
            "X-Units": str(len(job.units)),
            "X-T0": format_f64(t0),
            "X-Count": str(len(unit)),
            **_provenance_headers(job),
        }
        return Response(content=payload, media_type="application/octet-stream", headers=headers)

    @app.post("/v1/sim/jobs/{job_id}/export")
    async def job_export(job_id: str, request: Request):
        try:
            job = take(job_id)
        except KeyError:
            return _error(404, "no such job")
        if job.state != "done":
            return _error(409, f"job is {job.state}")
        try:
            body = await request.json()
        except Exception:
            return _error(422, "body must be JSON")
        try:
            result = export_job(job, body, data_dir=manager().data_dir,
                                somata_manifest=manager().somata_manifest)
            require("exportResult", result)
        except RequestError as exc:
            return _error(exc.status, exc.detail)
        except ValueError as exc:
            return _error(422, str(exc))
        return JSONResponse(result)

    return app


def _query_float(request: Request, name: str, default: float) -> float:
    raw = request.query_params.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise RequestError(422, f"{name} must be a number") from exc


async def serve(app: FastAPI, token: str) -> None:
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        sys.stdout.write(json.dumps({"port": port, "token": token}, separators=(",", ":")) + "\n")
        sys.stdout.flush()
        await task
    finally:
        server.should_exit = True
        await task


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="flysim-svc")
    parser.add_argument("--data-dir", default=os.environ.get("FLYCNS_DATA"),
                        help="FLYCNS data directory (neurons.parquet, edges.parquet). Default: <FLYCNS>/data")
    parser.add_argument("--somata-manifest", default=os.environ.get("FLY_SOMATA_MANIFEST"),
                        help="C3 manifest whose somata.bin supplies unit.somaIndex")
    parser.add_argument("--flycns-root", default=os.environ.get("FLYCNS_ROOT"),
                        help="Checkout of FLYCNS to import. Default: whatever is already on PYTHONPATH")
    args = parser.parse_args(argv)
    if args.flycns_root:
        os.environ["FLYCNS_ROOT"] = args.flycns_root
        if args.flycns_root not in sys.path:
            sys.path.insert(0, args.flycns_root)
    token = secrets.token_urlsafe(32)
    app = create_app(Settings(token=token, data_dir=args.data_dir, somata_manifest=args.somata_manifest))
    asyncio.run(serve(app, token))
