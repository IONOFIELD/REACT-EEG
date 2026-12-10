# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Localhost HTTP service for research embeddings.

Binds to 127.0.0.1 and nothing else. There is no upload endpoint: the caller
names a local EDF path, and the bytes are read in this process. Do not put
this service behind a reverse proxy.
"""

from __future__ import annotations

import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from react_eeg_ml.channels import RecordingRejected
from react_eeg_ml.constants import HOST, PORT, health_dict
from react_eeg_ml.embed import (
    embed_edf,
    get_models,
    load_error_message,
    model_error,
    models_loaded,
)
from react_eeg_ml.embed import _STATE

# Browser callers we would plausibly add later. No wildcard origin.
_LOCAL_ORIGINS = [
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:1420",
    "http://localhost:1420",
    "tauri://localhost",
]


class EmbedBody(BaseModel):
    edfPath: str = Field(..., description="Absolute or user-relative path to a local .edf")
    channelLabels: list[str] | None = None
    windowSec: float | None = None


def create_app() -> FastAPI:
    app = FastAPI(
        title="REACT-EEG research embeddings",
        description=(
            "Research-only, not diagnostic. Universal Brain Model weights are "
            "CC BY-NC 4.0 and are downloaded by the operator, not bundled."
        ),
        docs_url=None,
        redoc_url=None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_LOCAL_ORIGINS,
        allow_methods=["GET", "POST"],
        allow_headers=["content-type"],
    )

    @app.get("/health")
    def health():
        return health_dict(loaded=models_loaded(), error=model_error())

    @app.post("/embed")
    def embed(body: EmbedBody):
        if not models_loaded():
            return JSONResponse(
                status_code=503,
                content={
                    "error": "model-unavailable",
                    "message": model_error() or "The encoder is not loaded.",
                },
            )
        try:
            return embed_edf(body.edfPath, body.channelLabels, window_sec=body.windowSec)
        except RecordingRejected as exc:
            return JSONResponse(status_code=422, content=exc.to_dict())
        except Exception as exc:  # the preprocessor's own failure, not a rejected recording
            return JSONResponse(
                status_code=500,
                content={"error": "embed-failed", "message": f"{type(exc).__name__}: {exc}"},
            )

    return app


app = create_app()


def main() -> None:
    import uvicorn

    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    try:
        get_models()
    except Exception as exc:
        _STATE["error"] = load_error_message(exc)
        # Stay up so /health can explain the failure instead of exiting silently.
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")


if __name__ == "__main__":
    main()
