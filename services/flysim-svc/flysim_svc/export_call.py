# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Call WP2b's export_run_bundle. This module does not write the bundle itself.

``export/bundle.py`` lives on wp2/run-bundle and may be absent on this branch.
The import happens when a client asks for an export, and the C1 ``exportResult``
is returned unchanged.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pandas as pd

from flysim_svc.engine import RequestError

ROI_COLUMNS = ("bodyId", "roi", "pre", "post")
ROI_NAME = "roi_synapses.parquet"
# WP3 writes the pin in MANIFEST.json (fly_assets.cache.verify_cache). provenance.json is the
# same shape if a cache names the file that way.
PIN_FILES = ("MANIFEST.json", "provenance.json")


def _data_dir(configured: str | None) -> Path | None:
    """The directory the engine loaded, or <FLYCNS_ROOT>/data when the service was started without one."""
    if configured:
        return Path(configured)
    root = os.environ.get("FLYCNS_ROOT")
    if root:
        return Path(root) / "data"
    return None


def _require_roi_columns(frame: pd.DataFrame, where: str) -> pd.DataFrame:
    missing = [name for name in ROI_COLUMNS if name not in frame.columns]
    if missing:
        raise RequestError(422, f"{where} needs columns {list(ROI_COLUMNS)}")
    if frame.empty:
        raise RequestError(422, f"{where} has no rows")
    return frame.loc[:, list(ROI_COLUMNS)].reset_index(drop=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha_pin(directory: Path) -> tuple[str | None, str | None]:
    """(sha256, filename) from the first pin file that names roi_synapses.parquet."""
    for name in PIN_FILES:
        path = directory / name
        if not path.is_file():
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise RequestError(422, f"{path} is not JSON: {exc}") from exc
        entry = (doc.get("files") or {}).get(ROI_NAME)
        sha = entry.get("sha256") if isinstance(entry, dict) else None
        if isinstance(sha, str) and len(sha) == 64:
            return sha.lower(), name
    return None, None


def _load_roi_parquet(path: Path, *, require_pin: bool) -> pd.DataFrame:
    pin, pin_name = _sha_pin(path.parent)
    if require_pin and pin is None:
        raise RequestError(
            422,
            f"{path} has no files['{ROI_NAME}'].sha256 in {' or '.join(PIN_FILES)}",
        )
    if pin is not None and _sha256(path) != pin:
        raise RequestError(422, f"{path.name} sha256 does not match {pin_name}")
    return _require_roi_columns(pd.read_parquet(path), str(path))


def _roi_table(job, supplied, data_dir: str | None, somata_manifest: str | None = None) -> pd.DataFrame:
    """Real per-ROI synapse counts only.

    The WP3 cache copy, next to the C3 manifest, wins over the FLYCNS data directory.
    That copy must match the sha256 in MANIFEST.json (or provenance.json). ``primaryRoi``
    is one label per cell and is never turned into a synapse count.
    """
    if supplied is not None:
        if not isinstance(supplied, list) or not supplied:
            raise RequestError(422, "roiSynapses must be a non-empty list of {bodyId, roi, pre, post}")
        return _require_roi_columns(pd.DataFrame(supplied), "roiSynapses")
    if somata_manifest:
        cache_parquet = Path(somata_manifest).parent / ROI_NAME
        if cache_parquet.is_file():
            return _load_roi_parquet(cache_parquet, require_pin=True)
    directory = _data_dir(data_dir)
    path = directory / ROI_NAME if directory is not None else None
    if path is not None and path.is_file():
        return _load_roi_parquet(path, require_pin=False)
    raise RequestError(
        422,
        "export needs roiSynapses ({bodyId, roi, pre, post}), or roi_synapses.parquet next to the C3 "
        "manifest (sha256-checked) or in the FLYCNS data directory. primaryRoi is not a synapse count, "
        "and this service will not invent one.",
    )


def export_job(job, body: dict, data_dir: str | None = None, somata_manifest: str | None = None) -> dict:
    """Build ROI traces and call ``export_run_bundle``. Returns its ``exportResult``."""
    if not isinstance(body, dict):
        raise RequestError(422, "export body must be a JSON object")
    out_dir = body.get("outDir")
    if not isinstance(out_dir, str) or not out_dir:
        raise RequestError(422, "outDir is required")
    versions = body.get("reactVersions")
    if not isinstance(versions, dict):
        raise RequestError(422, "reactVersions is required (schemaVersion, pipelineVersion, appVersion)")
    for key in ("schemaVersion", "pipelineVersion", "appVersion"):
        if not versions.get(key):
            raise RequestError(422, f"reactVersions.{key} is required")
    digest = (job.sim or {}).get("dataManifestDigest")
    if not isinstance(digest, str) or len(digest) != 64:
        raise RequestError(
            422,
            "export needs dataManifestDigest from registry.model_state()['files']['data/MANIFEST.json']",
        )
    roi = _roi_table(job, body.get("roiSynapses"), data_dir, somata_manifest)

    root = str(Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        from export.roi_proxy import roi_rate_alpha
    except ImportError as exc:
        raise RequestError(503, f"ROI proxy is not importable: {exc}") from exc
    try:
        from export.bundle import export_run_bundle
    except ImportError as exc:
        raise RequestError(
            503,
            "export_run_bundle is not available yet (services/flysim-svc/export/bundle.py, WP2b). "
            "This service does not reimplement the run bundle.",
        ) from exc

    units = pd.DataFrame(job.units).sort_values("unitIndex").reset_index(drop=True)
    duration_s = float(job.request["durationMs"]) / 1000.0
    traces = roi_rate_alpha(
        job.spike_unit, job.spike_t_s, units["bodyId"].tolist(),
        roi, duration_s,
    )
    if len(traces.rois) < 1:
        raise RequestError(422, "export produced no ROI channels; pass roiSynapses with a positive count")
    try:
        result = export_run_bundle(
            out_dir,
            traces=traces,
            spike_unit=job.spike_unit,
            spike_t_s=job.spike_t_s,
            units=units,
            sim=job.sim,
            react_versions=versions,
            edges=job.edges,
        )
    except ValueError as exc:
        raise RequestError(422, str(exc)) from exc
    if not isinstance(result, dict) or "exportResult" not in result:
        raise RuntimeError("export_run_bundle did not return {'exportResult', 'bundle'}")
    return result["exportResult"]
