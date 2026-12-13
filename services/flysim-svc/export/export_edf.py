# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Write a simulated run as a REACT-EEG dataset (WP2): EDF+ of ROI "virtual electrodes",
spikes.h5 (ground truth), and the C2 sidecar.

What survives where, and why it matters:
  * REACT's de-identification scrub overwrites the EDF patient and recording fields (header offsets
    8 and 88) and the start date/time on import (src/deid.js). A "SIMULATED" tag written only there is
    lost. So SIMULATED is also written into every channel's transducer field (not scrubbed), the file
    name (study type SIM), and the sidecar, and WP5 should set sourceType/nonClinical on the record.
  * The EDF+ reserved field must start with "EDF+C"; REACT's own writer (src/edf.js) uses that field
    for a version stamp, so provenance for SIM files lives in the sidecar, not the header.
  * Labels are at most 16 characters: "ROI " + up to 12. Longer neuPrint ROI names are shortened
    deterministically; the full name is in the sidecar.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pyedflib

from .roi_proxy import RoiTraces

EXPORTER_NAME = "flysim-svc/export"
EXPORTER_VERSION = "0.1.0"
SIM_SCHEMA_VERSION = "sim-sidecar/1"
STUDY_TYPE = "SIM"
SOURCE = "FLYCNS"
EDF_LABEL_LEN = 16
DIG_MIN, DIG_MAX = -32768, 32767
CONNECTOME_LICENSE = ("MaleCNS v1.0 CC-BY 4.0 (https://creativecommons.org/licenses/by/4.0/) - cite Berg et al. 2026, "
                      "Cell 189:5504")
NOTICE = ("SIMULATED. Model output from a connectome-constrained LIF network (FLYCNS), not a recording. "
          "Channels are a per-neuropil proxy ({model}), not a biophysical LFP. Not for clinical use.")

# REACT's viewer draws at a fixed µV-style gain (src/App.jsx: 73.5 / sensitivity, slider 1–30), so raw
# synaptic-event rates (often tens of thousands per second) can't be shown. One file-wide factor maps the
# largest |sample| across all channels to DISPLAY_PEAK_AU. Relative amplitudes between channels are kept;
# the factor is in the sidecar (signalParams.auPerEventPerSec) so events/s = a.u. / factor.
DISPLAY_PEAK_AU = 200.0

C2_SCHEMA = Path(__file__).resolve().parents[3] / "contracts" / "schemas" / "c2-sim-sidecar.schema.json"


# ── names ────────────────────────────────────────────────────────────────────────────────────────

def edf_labels(rois) -> list[str]:
    """'ROI <name>' when it fits in 16 chars, else 'ROI <first 8>~<3-hex hash>'. Unique or ValueError."""
    out = []
    for r in rois:
        lab = f"ROI {r}"
        if len(lab) > EDF_LABEL_LEN:
            h = hashlib.sha256(r.encode()).hexdigest()[:3].upper()
            lab = f"ROI {r[:8]}~{h}"
        if not lab.isascii():
            raise ValueError(f"ROI name {r!r} is not ASCII; EDF labels must be")
        out.append(lab)
    if len(set(out)) != len(out):
        raise ValueError(f"EDF labels collide after shortening: {out}")
    return out


def run_key_hash(run_key: dict) -> str:
    """6 hex chars from the canonical JSON of what defines the run (job spec + code and data hashes)."""
    return hashlib.sha256(json.dumps(run_key, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:6].upper()


def sim_filename(run_key: dict, year: int, seq: int = 1) -> str:
    """REACT's SUBJECT-TYPE-HASH-DATE-SEQ convention (src/deid.js generateFilename, App.jsx
    decodeReactFilename), with a year-only date as Safe Harbor requires: FLYCNS-SIM-1A2B3C-20260101-001."""
    return f"{SOURCE}-{STUDY_TYPE}-{run_key_hash(run_key)}-{year:04d}0101-{seq:03d}"


# ── EDF ──────────────────────────────────────────────────────────────────────────────────────────

def _fits(v: float) -> str | None:
    """Shortest decimal text of v that fits EDF's 8-char numeric field, or None."""
    for d in range(6, -1, -1):
        s = f"{v:.{d}f}"
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        if s == "-0":
            s = "0"
        if len(s) <= 8 and float(s) == round(v, d):
            return s
    return None


def physical_range(x: np.ndarray) -> tuple[float, float]:
    """Outward-rounded (min, max) whose decimal text fits 8 chars, so every sample is inside it and the
    stored header text equals the value used to encode (the drift src/edf.js guards against)."""
    lo, hi = float(np.min(x)), float(np.max(x))
    if hi - lo < 1e-9:
        lo, hi = lo - 1.0, hi + 1.0
    span = hi - lo
    step = 10.0 ** np.floor(np.log10(span / 1000.0))       # resolution ~ 1/1000 of the span
    while True:
        a, b = np.floor(lo / step) * step, np.ceil(hi / step) * step
        sa, sb = _fits(a), _fits(b)
        if sa is not None and sb is not None:
            return float(sa), float(sb)
        step *= 10


def write_sim_edf(path, traces: RoiTraces, annotations: list[dict], *, start: datetime,
                  record_duration_s: int = 1) -> tuple[list[dict], int]:
    """EDF+C, one channel per ROI, stimulus TALs. Returns (per-channel info for the sidecar, padded samples)."""
    fs = traces.sample_rate_hz
    per_rec = fs * record_duration_s
    n = traces.data.shape[1]
    pad = (-n) % per_rec
    data = np.pad(traces.data, ((0, 0), (0, pad))) if pad else traces.data
    labels = edf_labels(traces.rois)
    transducer = f"SIMULATED flycns {traces.signal_model}"
    prefilter = (f"alpha tau={traces.params['tauMs']:g}ms side={traces.params['side']}; "
                 f"FIR AA {traces.params['simRateHz'] // 1000}k->{fs / 1000:g}k")
    headers, info = [], []
    for i, lab in enumerate(labels):
        lo, hi = physical_range(data[i])
        headers.append(dict(label=lab, dimension=traces.unit, sample_frequency=fs, physical_min=lo, physical_max=hi,
                            digital_min=DIG_MIN, digital_max=DIG_MAX, transducer=transducer[:80], prefilter=prefilter[:80]))
        info.append(dict(label=lab, roi=traces.rois[i], unit=traces.unit, nNeurons=int(traces.n_neurons[i]),
                         nSynapses=int(traces.n_synapses[i]), physicalMin=lo, physicalMax=hi))
    w = pyedflib.EdfWriter(str(path), len(labels), file_type=pyedflib.FILETYPE_EDFPLUS)
    try:
        if record_duration_s != 1:                    # 1 s is pyedflib's default; setting it only warns
            w.setDatarecordDuration(record_duration_s)
        w.setSignalHeaders(headers)
        w.setPatientCode("SIM")
        w.setPatientName("SIMULATED")
        w.setPatientAdditional("flycns_model_output")
        w.setEquipment("flycns-brian2")
        w.setRecordingAdditional(f"male-cns_v1.0_{traces.signal_model}")
        w.setStartdatetime(start.replace(tzinfo=None))
        w.writeSamples([np.ascontiguousarray(row, dtype=np.float64) for row in data])
        for a in annotations:
            w.writeAnnotation(float(a["time"]), float(a["duration"]) if a["duration"] > 0 else -1, a["text"])
    finally:
        w.close()
    return info, int(pad)


def stimulus_windows(stimulus: dict) -> list[tuple[float, float]]:
    """Every (onMs, offMs) that ran: C1/C2 stimulus.trials, or the single onMs/offMs window.
    Applies the contract's trial rules (first = onMs/offMs, each on < off, in order, no overlap)."""
    trials = stimulus.get("trials")
    if not trials:
        return [(float(stimulus["onMs"]), float(stimulus["offMs"]))]
    w = [(float(t["onMs"]), float(t["offMs"])) for t in trials]
    if w[0] != (float(stimulus["onMs"]), float(stimulus["offMs"])):
        raise ValueError("stimulus.trials[0] differs from onMs/offMs")
    for i, (a, b) in enumerate(w):
        if a >= b:
            raise ValueError(f"stimulus trial {i}: onMs >= offMs")
        if i and a < w[i - 1][1]:
            raise ValueError(f"stimulus trial {i} overlaps or precedes trial {i - 1}")
    return w


def stimulus_annotations(stimulus: dict) -> list[dict]:
    """Stimulus on (with its duration) and off for every trial, as REACT Note annotations. Times in seconds."""
    what = ",".join(stimulus.get("types") or []) or f"{len(stimulus.get('bodyIds') or [])} cells"
    for txt in (what,):
        if not txt.isascii() or any(c in txt for c in "\x00\x14\x15"):
            raise ValueError("stimulus label must be plain ASCII")
    note = dict(type="Note", code="NOTE", channel=-1)
    w = stimulus_windows(stimulus)
    out = []
    for i, (on, off) in enumerate(w):
        tag = f" trial {i + 1}/{len(w)}" if len(w) > 1 else ""
        out += [dict(time=on / 1000.0, duration=(off - on) / 1000.0, text=f"stim on: {what} {stimulus['rateHz']:g} Hz{tag}", **note),
                dict(time=off / 1000.0, duration=0.0, text=f"stim off: {what}{tag}", **note)]
    return out


# ── spikes.h5 ────────────────────────────────────────────────────────────────────────────────────

def write_spikes_h5(path, spike_unit, spike_t_s, units, duration_s, stimulus, provenance) -> None:
    """Same layout as FLYCNS scripts/export_brainsets.py (temporaldata): /spikes, /units, /trials,
    plus a /stim interval. units: DataFrame with bodyId, type, superclass, somaSide, primaryRoi,
    stimulated, silenced, in unitIndex order. Reloaded and compared before returning."""
    import h5py
    import temporaldata as td

    ts = np.asarray(spike_t_s, dtype="f8")
    ui = np.asarray(spike_unit, dtype="i8")
    order = np.argsort(ts, kind="stable")
    whole = td.Interval(start=np.array([0.0]), end=np.array([float(duration_s)]))
    spikes = td.IrregularTimeSeries(timestamps=ts[order], unit_index=ui[order], domain=whole)
    body = units["bodyId"].to_numpy(dtype="i8")
    fields = dict(id=np.array([f"malecns:{b}" for b in body]), body_id=body)
    for col in ["type", "superclass", "somaSide", "primaryRoi"]:
        fields[col] = units[col].fillna("").astype(str).to_numpy() if col in units else np.full(len(body), "")
    for col in ["stimulated", "silenced"]:
        fields[col] = units[col].fillna(False).to_numpy(dtype=bool) if col in units else np.zeros(len(body), bool)
    w = np.array(stimulus_windows(stimulus)) / 1000.0
    data = td.Data(brainset="flycns_sim", session=Path(path).name.split(".")[0], subject="malecns_v1.0_lif",
                   spikes=spikes, units=td.ArrayDict(**fields),
                   trials=td.Interval(start=np.array([0.0]), end=np.array([float(duration_s)]),
                                      condition=np.array(["run"])),
                   stim=td.Interval(start=w[:, 0].copy(), end=w[:, 1].copy(),
                                    rate_hz=np.full(len(w), float(stimulus["rateHz"]), dtype="f4")),
                   domain=whole)
    with h5py.File(path, "w") as h:
        data.to_hdf5(h)
        h.attrs["kind"] = "SIMULATED"
        h.attrs["stimulus"] = json.dumps(stimulus)
        h.attrs["provenance"] = json.dumps(provenance, sort_keys=True)
    with h5py.File(path, "r") as h:
        back = td.Data.from_hdf5(h, lazy=False)
        ok = (np.array_equal(back.spikes.timestamps, spikes.timestamps)
              and np.array_equal(back.spikes.unit_index, spikes.unit_index)
              and np.array_equal(back.units.body_id, body))
    if not ok:
        raise RuntimeError(f"{path} does not round-trip through temporaldata.Data.from_hdf5")


# ── sidecar ──────────────────────────────────────────────────────────────────────────────────────

def build_sim_sidecar(*, edf_name, spikes_name, traces: RoiTraces, channels, padded, annotations,
                      sim: dict, react_versions: dict, exported_at: str | None = None) -> dict:
    """C2. react_versions: {schemaVersion, pipelineVersion, appVersion} from the app's src/version.js."""
    for k in ("schemaVersion", "pipelineVersion", "appVersion"):
        if not react_versions.get(k):
            raise ValueError(f"react_versions.{k} is required (the app passes it with the export request)")
    return {
        "schemaVersion": react_versions["schemaVersion"],
        "pipelineVersion": react_versions["pipelineVersion"],
        "appVersion": react_versions["appVersion"],
        "sourceFilename": edf_name,
        "exportedAt": exported_at or datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "annotationCount": len(annotations),
        "annotations": annotations,
        "simulation": {
            "simSchemaVersion": SIM_SCHEMA_VERSION,
            "kind": "SIMULATED",
            "engine": "flycns/brian2",
            "exporter": {"name": EXPORTER_NAME, "version": EXPORTER_VERSION},
            "flycnsSha": sim["flycnsSha"],
            "modelHash": sim["modelHash"],
            "dataset": "male-cns:v1.0",
            "dataManifestDigest": sim["dataManifestDigest"],
            "seed": int(sim["seed"]),
            "dtMs": sim["dtMs"],
            "durationSec": float(traces.duration_s),
            "protocol": sim["protocol"],
            "stimulus": sim["stimulus"],
            "silence": sim.get("silence"),
            "signalModel": traces.signal_model,
            "signalParams": traces.params,
            "sampleRateHz": traces.sample_rate_hz,
            "paddedSamples": padded,
            "channels": channels,
            "spikesFile": spikes_name,
            "recordedUnits": {"n": traces.n_units, "mode": sim["recordMode"], "missingRoiData": traces.missing_roi_data},
            "licenses": {"connectome": CONNECTOME_LICENSE, "flycns": "BSD-3-Clause"},
            "notice": NOTICE.format(model=traces.signal_model),
        },
    }


def validate_sidecar(sidecar: dict) -> None:
    from jsonschema import Draft202012Validator
    schema = json.loads(C2_SCHEMA.read_text(encoding="utf-8"))
    errors = sorted(Draft202012Validator(schema).iter_errors(sidecar), key=lambda e: list(e.path))
    if errors:
        raise ValueError("sidecar fails C2: " + "; ".join(f"{list(e.path)}: {e.message}" for e in errors))


def scale_for_display(traces: RoiTraces, peak_au: float = DISPLAY_PEAK_AU) -> RoiTraces:
    """Return a copy with one file-wide factor applied (6 significant digits), recorded in params."""
    peak = float(np.max(np.abs(traces.data))) if traces.data.size else 0.0
    k = float(f"{peak_au / peak:.6g}") if peak > 0 else 1.0
    params = dict(traces.params, auPerEventPerSec=k, displayPeakAu=float(peak_au))
    return dataclasses.replace(traces, data=traces.data * k, params=params)


# ── one call ─────────────────────────────────────────────────────────────────────────────────────

def export_sim_dataset(out_dir, *, traces: RoiTraces, spike_unit, spike_t_s, units, sim: dict,
                       react_versions: dict, seq: int = 1, start: datetime | None = None,
                       exported_at: str | None = None) -> dict:
    """Write <name>.edf, <name>.spikes.h5 and <name>.sim.json; return the C1 exportResult paths.

    sim: flycnsSha, modelHash, dataManifestDigest, seed, dtMs, protocol, stimulus, silence, recordMode.
    The sidecar is validated against contracts/schemas/c2-sim-sidecar.schema.json before anything is written.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    traces = scale_for_display(traces)
    now = datetime.now(timezone.utc)
    start = start or datetime(now.year, 1, 1)                 # Safe Harbor style: year only
    run_key = {k: sim[k] for k in ("flycnsSha", "modelHash", "dataManifestDigest", "seed", "dtMs",
                                   "protocol", "stimulus", "silence", "recordMode")}
    run_key.update(signalModel=traces.signal_model, signalParams=traces.params)
    base = sim_filename(run_key, start.year, seq)
    edf, h5, side = out_dir / f"{base}.edf", out_dir / f"{base}.spikes.h5", out_dir / f"{base}.sim.json"
    if stimulus_windows(sim["stimulus"])[-1][1] / 1000.0 > traces.duration_s:
        raise ValueError("stimulus offMs is after the end of the run")
    annotations = stimulus_annotations(sim["stimulus"])
    # build + validate the sidecar first with provisional ranges, so a contract error writes nothing
    provisional = [dict(label=l, roi=r, unit=traces.unit, nNeurons=int(nn), nSynapses=int(ns), physicalMin=0.0, physicalMax=1.0)
                   for l, r, nn, ns in zip(edf_labels(traces.rois), traces.rois, traces.n_neurons, traces.n_synapses)]
    validate_sidecar(build_sim_sidecar(edf_name=edf.name, spikes_name=h5.name, traces=traces, channels=provisional,
                                       padded=0, annotations=annotations, sim=sim, react_versions=react_versions,
                                       exported_at=exported_at))
    channels, padded = write_sim_edf(edf, traces, annotations, start=start)
    write_spikes_h5(h5, spike_unit, spike_t_s, units, traces.duration_s, sim["stimulus"],
                    provenance={k: sim[k] for k in ("flycnsSha", "modelHash", "dataManifestDigest", "seed", "dtMs")})
    sidecar = build_sim_sidecar(edf_name=edf.name, spikes_name=h5.name, traces=traces, channels=channels,
                                padded=padded, annotations=annotations, sim=sim, react_versions=react_versions,
                                exported_at=exported_at)
    validate_sidecar(sidecar)
    side.write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")
    return {"schemaVersion": "sim-job/1", "edf": str(edf), "spikesH5": str(h5), "sidecar": str(side)}
