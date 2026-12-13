# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""neuPrint pulls. Imported only after a token is present, and only when called.

The neuron query is the one in FLYCNS ``fit/roi_membership.py`` (bodyId, roiInfo)
plus the soma fields ``scripts/fetch_malecns.py`` already reads. Primary ROIs
come from ``Client.primary_rois`` and are not hardcoded.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from fly_assets import DATASET
from fly_assets.cache import build_cache
from fly_assets.skeleton import swc_from_frame
from fly_assets.synapses import SYNAPSE_CAP, payload_from_connection_frame
from fly_assets.token import TokenError, require_token, scrub

NEURON_QUERY = """
MATCH (n:Neuron)
RETURN n.bodyId AS bodyId,
       n.roiInfo AS roiInfo,
       n.somaLocation AS somaLocation,
       n.superclass AS superclass,
       n.consensusNt AS consensusNt,
       n.predictedNt AS predictedNt
"""


def _client(token: str):
    from neuprint import Client

    return Client("neuprint.janelia.org", dataset=DATASET, token=token)


def pull_neurons(cache: Path, built_at: str | None = None) -> dict:
    """User-triggered neuPrint read. Writes the cache. Raises TokenError if no credential."""
    token, source = require_token()
    try:
        from neuprint import fetch_custom

        client = _client(token)
        primary = list(client.primary_rois)
        frame = fetch_custom(NEURON_QUERY, client=client)
    except Exception as exc:
        raise RuntimeError(scrub(f"neuPrint neuron pull failed: {exc}", token)) from None
    summary = build_cache(cache, frame, primary, built_at=built_at)
    summary["tokenSource"] = source
    summary["primaryRois"] = len(primary)
    return summary


def _transmitter(consensus, predicted) -> str | None:
    for value in (consensus, predicted):
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
    return None


def fetch_synapse_payload(pre: int | None, post: int | None, transform, cap: int = SYNAPSE_CAP) -> dict:
    """On-demand synapse coordinates. Requires pre or post, and a token."""
    if pre is None and post is None:
        raise ValueError("pre or post is required")
    token, _source = require_token()
    try:
        from neuprint import NeuronCriteria, fetch_custom, fetch_synapse_connections

        client = _client(token)
        source = NeuronCriteria(bodyId=int(pre)) if pre is not None else None
        target = NeuronCriteria(bodyId=int(post)) if post is not None else None
        frame = fetch_synapse_connections(source, target, client=client)
        ids = sorted({int(v) for v in frame["bodyId_pre"].tolist()}) if len(frame) else []
        nt_by_body: dict[int, str | None] = {}
        if ids:
            id_list = ", ".join(str(i) for i in ids)
            got = fetch_custom(
                "MATCH (n:Neuron) WHERE n.bodyId IN ["
                + id_list
                + "] RETURN n.bodyId AS bodyId, n.consensusNt AS consensusNt, n.predictedNt AS predictedNt",
                client=client,
            )
            for rec in got.itertuples(index=False):
                nt_by_body[int(rec.bodyId)] = _transmitter(rec.consensusNt, rec.predictedNt)
    except TokenError:
        raise
    except Exception as exc:
        raise RuntimeError(scrub(f"neuPrint synapse pull failed: {exc}", token)) from None
    return payload_from_connection_frame(frame, transform, nt_by_body, cap)


def fetch_skeleton_swc(body_id: int, transform) -> str:
    token, _source = require_token()
    try:
        from neuprint import fetch_skeleton

        client = _client(token)
        frame = fetch_skeleton(int(body_id), format="pandas", client=client)
        if not isinstance(frame, pd.DataFrame):
            raise TypeError(f"fetch_skeleton returned {type(frame).__name__}")
    except TokenError:
        raise
    except Exception as exc:
        raise RuntimeError(scrub(f"neuPrint skeleton pull failed: {exc}", token)) from None
    return swc_from_frame(frame, transform, int(body_id))
