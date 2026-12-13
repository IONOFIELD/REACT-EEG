# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Write a complete run bundle (C5 run-bundle/1) for Model Lab (WP2b).

    export_run_bundle(out_dir, ...) -> {"exportResult": <C1 exportResult>, "bundle": <path to bundle.json>}

On top of export_sim_dataset (EDF + spikes.h5 + C2 sidecar) it writes, in the same folder:
  <name>.spikes.bin     the C1 spike stream with a 32-byte header (layout in contracts/INTERFACES.md)
  <name>.units.json     C1 `units`
  <name>.analysis.json  C5 `sim-analysis/1` (analysis/analysis.py)
  <name>.bundle.json    C5 `run-bundle/1`: every file above with bytes + sha256, and the provenance
Every JSON is validated against its contract before the bundle manifest is written; the manifest is
written last, so a folder with a bundle.json is complete.
"""
from __future__ import annotations

import hashlib
import json
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .export_edf import EXPORTER_NAME, export_sim_dataset

BUNDLE_VERSION = "0.2.0"
SPK_MAGIC = b"FLYSPK1\x00"
SPK_HEADER = struct.Struct("<8sIIdII")           # magic, version, nUnits, t0, count, reserved = 32 bytes
SPK_RECORD = np.dtype([("u", "<u4"), ("t", "<f4")])
MAX_REL_S = 2048.0                                # float32 keeps the 0.1 ms step below this
CONTRACTS = Path(__file__).resolve().parents[3] / "contracts" / "schemas"

_analysis_dir = Path(__file__).resolve().parents[1]
if str(_analysis_dir) not in sys.path:
    sys.path.insert(0, str(_analysis_dir))
from analysis.analysis import compute_analysis  # noqa: E402


def write_spikes_bin(path, spike_unit, spike_t_s, n_units: int, t0: float = 0.0) -> None:
    t = np.asarray(spike_t_s, dtype=np.float64)
    u = np.asarray(spike_unit, dtype=np.int64)
    if t.size and (t.min() < t0 or t.max() - t0 >= MAX_REL_S):
        raise ValueError(f"spike times must lie in [t0, t0 + {MAX_REL_S:g}) s for spikes.bin version 1")
    if u.size and (u.min() < 0 or u.max() >= n_units):
        raise ValueError("unit index out of range")
    order = np.argsort(t, kind="stable")
    rec = np.empty(t.size, dtype=SPK_RECORD)
    rec["u"] = u[order]
    rec["t"] = (t[order] - t0).astype(np.float32)
    with open(path, "wb") as f:
        f.write(SPK_HEADER.pack(SPK_MAGIC, 1, int(n_units), float(t0), int(t.size), 0))
        f.write(rec.tobytes())


def read_spikes_bin(path):
    """(unit_index uint32[n], t_seconds float64[n], n_units, t0). The reference reader for tests."""
    raw = Path(path).read_bytes()
    magic, version, n_units, t0, count, _ = SPK_HEADER.unpack_from(raw, 0)
    if magic != SPK_MAGIC or version != 1:
        raise ValueError("not a spikes.bin version 1 file")
    rec = np.frombuffer(raw, dtype=SPK_RECORD, count=count, offset=SPK_HEADER.size)
    if len(raw) != SPK_HEADER.size + count * SPK_RECORD.itemsize:
        raise ValueError("spikes.bin length does not match its count")
    return rec["u"].copy(), t0 + rec["t"].astype(np.float64), n_units, t0


def units_json(units) -> list[dict]:
    """C1 units, in unitIndex order."""
    def opt(v):
        return None if v is None or (isinstance(v, float) and np.isnan(v)) or v == "" else v
    out = []
    for i, r in enumerate(units.to_dict("records")):
        side = opt(r.get("somaSide", r.get("side")))
        soma = opt(r.get("somaIndex"))
        out.append({"unitIndex": i, "bodyId": int(r["bodyId"]), "type": opt(r.get("type")),
                    "superclass": opt(r.get("superclass")), "side": side if side in ("L", "R", "M") else None,
                    "primaryRoi": opt(r.get("primaryRoi")), "stimulated": bool(r.get("stimulated", False)),
                    "silenced": bool(r.get("silenced", False)), "somaIndex": int(soma) if soma is not None else None})
    return out


def _validate(obj, schema_file, definition):
    from jsonschema import Draft202012Validator
    schema = json.loads((CONTRACTS / schema_file).read_text(encoding="utf-8"))
    errors = list(Draft202012Validator({"$schema": schema["$schema"], "$defs": schema["$defs"],
                                        "$ref": f"#/$defs/{definition}"}).iter_errors(obj))
    if errors:
        raise ValueError(f"{definition} fails {schema_file}: " + "; ".join(f"{list(e.path)}: {e.message}" for e in errors[:5]))


def _file_entry(role, path: Path) -> dict:
    data = path.read_bytes()
    return {"role": role, "path": path.name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def export_run_bundle(out_dir, *, traces, spike_unit, spike_t_s, units, sim: dict, react_versions: dict,
                      edges=None, seq: int = 1, start: datetime | None = None, exported_at: str | None = None,
                      analysis: bool = True) -> dict:
    """export_sim_dataset + spikes.bin + units.json + analysis.json + bundle.json (written last)."""
    result = export_sim_dataset(out_dir, traces=traces, spike_unit=spike_unit, spike_t_s=spike_t_s, units=units,
                                sim=sim, react_versions=react_versions, seq=seq, start=start, exported_at=exported_at)
    edf = Path(result["edf"])
    name = edf.name[:-len(".edf")]
    folder = edf.parent
    p = {k: folder / f"{name}.{k}" for k in ("spikes.bin", "units.json", "analysis.json", "bundle.json")}

    uj = units_json(units)
    _validate(uj, "c1-sim.schema.json", "units")
    write_spikes_bin(p["spikes.bin"], spike_unit, spike_t_s, len(uj))
    p["units.json"].write_text(json.dumps(uj, indent=1) + "\n", encoding="utf-8")

    run_ref = {"bundle": name, "flycnsSha": sim["flycnsSha"], "modelHash": sim["modelHash"], "seed": int(sim["seed"])}
    files = [("edf", edf), ("spikes-h5", Path(result["spikesH5"])), ("spikes-bin", p["spikes.bin"]),
             ("units", p["units.json"]), ("sidecar", Path(result["sidecar"]))]
    if analysis:
        a = compute_analysis(spike_unit, spike_t_s, units, traces.duration_s, run_ref=run_ref, stimulus=sim["stimulus"],
                             edges=edges, computed_at=exported_at)
        _validate(a, "c5-sim-analysis.schema.json", "analysis")
        p["analysis.json"].write_text(json.dumps(a) + "\n", encoding="utf-8")
        files.insert(4, ("analysis", p["analysis.json"]))

    manifest = {"schemaVersion": "run-bundle/1", "name": name, "kind": "SIMULATED",
                "createdAt": exported_at or datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                "producer": {"name": EXPORTER_NAME, "version": BUNDLE_VERSION},
                "provenance": {k: sim[k] for k in ("flycnsSha", "modelHash", "dataManifestDigest", "seed", "dtMs")},
                "files": [_file_entry(role, path) for role, path in files]}
    _validate(manifest, "c5-sim-analysis.schema.json", "bundle")
    p["bundle.json"].write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return {"exportResult": result, "bundle": str(p["bundle.json"])}
