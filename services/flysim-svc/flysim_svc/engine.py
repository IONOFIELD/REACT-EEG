# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Run one C1 job on FLYCNS.

FLYCNS reads ``FLYCNS_DT_MS`` when ``flycns.model`` is imported (``LIFParams.dt_ms``).
The worker process sets that variable before the import. ``run_simulation`` refuses
to start if the imported default does not match the job.

Stimulus
    An explicit ``stimulus`` block is one Poisson window at ``rateHz`` between
    ``onMs`` and ``offMs``, on exact cell-type names (``CNSModel``). ``stimulus.bodyIds``
    is rejected by the HTTP layer.
    ``protocol: loom`` with no stimulus block calls ``flycns.protocols.loom_protocol``
    (the gf_escape arm): 300 ms gap, 60 ms burst, 300 ms tail, repeated for as many
    whole trials as fit in ``durationMs``. That is the schedule whose spike times
    match a direct FLYCNS call. The C1 stimulus object can name only one window, so
    the recorded stimulus is the first burst (see the PR notes).

Silencing
    Cells named by ``silence.types`` / ``silence.bodyIds`` lose their outgoing chemical
    edges before ``CNSModel`` is built. Declared electrical pairs are not in that
    table; ``CNSModel`` still adds them from type identity.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
import pandas as pd

from flysim_svc.somata import load_soma_index

# loom_protocol defaults (flycns/protocols.py). One trial is gap + burst + trailing gap.
LOOM_GAP_MS = 300.0
LOOM_BURST_MS = 60.0
# One auditory pulse, the timing and rate in benchmarks/auditory.py (JO_HZ, 60 ms after a 300 ms gap).
SOUND_WINDOW = {"rateHz": 150.0, "onMs": 300.0, "offMs": 360.0}
# benchmarks/screen_afferents.py drives a candidate type at 50 Hz for 200 ms.
TASTE_WINDOW = {"rateHz": 50.0, "onMs": 0.0, "offMs": 200.0}
CHUNK_MS = 10.0


class Cancelled(Exception):
    """The client cancelled the job between chunks."""


class RequestError(ValueError):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def canonical_dt(value) -> float:
    number = float(value)
    for dt in (0.1, 0.05):
        if abs(number - dt) < 1e-9:
            return dt
    raise RequestError(422, f"dtMs must be 0.1 or 0.05, not {value!r}")


def _on_grid(ms: float, dt: float) -> bool:
    steps = round(ms / dt)
    return abs(ms - steps * dt) <= max(dt, 1.0) * 1e-8


def loom_windows(n_trials: int, gap_ms: float = LOOM_GAP_MS, burst_ms: float = LOOM_BURST_MS) -> list[dict]:
    """The windows ``loom_protocol`` actually runs: gap, burst, gap, burst, … then a trailing gap.

    Onset spacing is gap + burst (360 ms at the defaults). The illustrative list on contract
    PR #13 spaces the second window at 960 ms; that is not this function.
    """
    windows = []
    clock = 0.0
    for _ in range(n_trials):
        clock += gap_ms
        windows.append({"onMs": clock, "offMs": clock + burst_ms})
        clock += burst_ms
    return windows


def _check_trial_list(stimulus: dict, duration_ms: float, dt: float) -> None:
    trials = stimulus.get("trials")
    if not isinstance(trials, list) or not trials:
        raise RequestError(422, "stimulus.trials must be a non-empty list of {onMs, offMs}")
    first = trials[0]
    if float(first.get("onMs", -1)) != float(stimulus["onMs"]) or float(first.get("offMs", -1)) != float(stimulus["offMs"]):
        raise RequestError(422, "stimulus.trials[0] must equal stimulus.onMs and stimulus.offMs")
    previous_off = -1.0
    for index, window in enumerate(trials):
        try:
            on, off = float(window["onMs"]), float(window["offMs"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RequestError(422, f"stimulus.trials[{index}] needs numeric onMs and offMs") from exc
        if off <= on:
            raise RequestError(422, f"stimulus.trials[{index}] offMs must be after onMs")
        if on < previous_off:
            raise RequestError(422, "stimulus.trials overlap or are out of order")
        if not _on_grid(on, dt) or not _on_grid(off, dt):
            raise RequestError(422, f"stimulus.trials[{index}] must fall on dtMs steps ({dt})")
        previous_off = off
    if previous_off > duration_ms + 1e-9:
        raise RequestError(422, "the last stimulus trial ends after durationMs")


def check_request(request: dict) -> dict:
    """Schema plus the rules JSON Schema cannot see. Returns a copy with canonical dtMs."""
    from flysim_svc.contract import schema, require

    stimulus = request.get("stimulus") if isinstance(request, dict) else None
    allows_trials = "trials" in schema()["$defs"]["stimulus"].get("properties", {})
    if isinstance(stimulus, dict) and stimulus.get("trials") and not allows_trials:
        raise RequestError(
            422,
            "stimulus.trials is not in this branch's C1 schema yet. Omit it, or send one onMs/offMs window. "
            "protocol loom with no stimulus block runs flycns.protocols.loom_protocol.",
        )
    if isinstance(stimulus, dict) and stimulus.get("trials") and allows_trials:
        try:
            dt = canonical_dt(request["dtMs"])
            _check_trial_list(stimulus, float(request["durationMs"]), dt)
        except RequestError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise RequestError(422, "stimulus.trials needs durationMs and dtMs") from exc
    try:
        require("jobRequest", request)
    except ValueError as exc:
        raise RequestError(422, str(exc)) from exc
    stimulus = request.get("stimulus")
    if stimulus and stimulus.get("bodyIds"):
        raise RequestError(
            422,
            "stimulus.bodyIds is not supported: CNSModel selects stimulated cells by exact type name. "
            "Send stimulus.types. Per-cell stimulus is rejected until it can be done without editing "
            "frozen model files.",
        )
    dt = canonical_dt(request["dtMs"])
    duration = float(request["durationMs"])
    if not _on_grid(duration, dt):
        raise RequestError(422, f"durationMs must be a whole number of dtMs steps ({dt})")
    if stimulus:
        on, off = float(stimulus["onMs"]), float(stimulus["offMs"])
        if off <= on:
            raise RequestError(422, "stimulus.offMs must be after stimulus.onMs")
        if off > duration + 1e-9:
            raise RequestError(422, "stimulus.offMs is after durationMs")
        for name, ms in (("stimulus.onMs", on), ("stimulus.offMs", off)):
            if not _on_grid(ms, dt):
                raise RequestError(422, f"{name} must be a whole number of dtMs steps ({dt})")
    elif request["protocol"] == "loom" and duration + 1e-9 < LOOM_GAP_MS + LOOM_BURST_MS + LOOM_GAP_MS:
        raise RequestError(
            422,
            "protocol loom with no stimulus runs flycns.protocols.loom_protocol "
            "(300 ms gap, 60 ms burst, 300 ms tail). durationMs must be at least 660, or send stimulus.",
        )
    elif request["protocol"] == "sound" and duration + 1e-9 < SOUND_WINDOW["offMs"]:
        raise RequestError(
            422,
            "protocol sound with no stimulus is one 150 Hz pulse from 300 ms to 360 ms. "
            "durationMs must be at least 360, or send stimulus.",
        )
    elif request["protocol"] == "taste" and duration + 1e-9 < TASTE_WINDOW["offMs"]:
        raise RequestError(
            422,
            "protocol taste with no stimulus drives gustatory types at 50 Hz from 0 to 200 ms. "
            "durationMs must be at least 200, or send stimulus.",
        )
    out = {**request, "dtMs": dt}
    return out


def loom_schedule(duration_ms: float) -> tuple[int, float]:
    """(n_trials, leftover_ms) for loom_protocol inside duration_ms."""
    cycle = LOOM_GAP_MS + LOOM_BURST_MS
    minimum = cycle + LOOM_GAP_MS
    if duration_ms + 1e-6 < minimum:
        raise ValueError(f"durationMs {duration_ms} is shorter than one loom trial ({minimum:g} ms)")
    trials = int((duration_ms - LOOM_GAP_MS) // cycle)
    used = trials * cycle + LOOM_GAP_MS
    return trials, duration_ms - used


def read_provenance() -> dict:
    """FLYCNS git SHA, registry.model_state()['hash'], and the MANIFEST digest that hash includes."""
    import flycns
    from flycns.registry import model_state

    root = Path(flycns.__file__).resolve().parents[1]
    sha = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    state = model_state()
    return {
        "flycnsSha": sha,
        "modelHash": state["hash"],
        "dataManifestDigest": state["files"].get("data/MANIFEST.json"),
    }


def silence_edges(edges: pd.DataFrame, neurons: pd.DataFrame, silence: dict | None):
    """Drop outgoing chemical edges of the silenced cells. Returns (edges, bodyId set)."""
    frame = edges.reset_index(drop=True)
    if not silence:
        return frame, set()
    ids: set[int] = set()
    types = silence.get("types") or []
    if types:
        ids.update(int(b) for b in neurons.loc[neurons["type"].isin(list(types)), "bodyId"].tolist())
    for body in silence.get("bodyIds") or []:
        ids.add(int(body))
    if not ids:
        return frame, set()
    kept = frame.loc[~frame["pre"].isin(ids)].reset_index(drop=True)
    return kept, ids


def stim_types_for(request: dict, neurons: pd.DataFrame) -> list[str]:
    stimulus = request.get("stimulus") or {}
    if stimulus.get("types"):
        return [str(t) for t in stimulus["types"]]
    protocol = request["protocol"]
    if protocol == "loom":
        from flycns.protocols import LOOM_TUNING
        return list(LOOM_TUNING)
    if protocol == "sound":
        from flycns.graph import afferents_by_subclass
        found = afferents_by_subclass(neurons, ["auditory"])
        return [t for t in found if not str(t).endswith("unclear")]
    if protocol == "taste":
        from flycns.graph import gustatory_afferents
        return list(gustatory_afferents(neurons))
    raise ValueError("protocol custom requires stimulus.types")


def _opt_str(value):
    if value is None:
        return None
    try:
        if value != value:  # NaN
            return None
    except Exception:
        pass
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    text = str(value)
    return text if text else None


def _side(value):
    text = _opt_str(value)
    return text if text in ("L", "R", "M") else None


def _roi_lookup(neurons: pd.DataFrame, data_dir: str | None) -> pd.Series | None:
    if "dominant_roi" in neurons.columns:
        return neurons.set_index("bodyId")["dominant_roi"]
    if not data_dir:
        return None
    path = Path(data_dir) / "roi_membership.parquet"
    if not path.exists():
        return None
    table = pd.read_parquet(path, columns=["bodyId", "dominant_roi"])
    return table.set_index("bodyId")["dominant_roi"]


def _install_chunking(model, dt_ms: float, total_ms: float, cancel, on_progress) -> None:
    """Split model.run so progress and cancellation land on dt boundaries.

    Brian2 continues a network across run() calls. Chunks are whole steps of dt, so a
    chunked run is the same schedule as one run() of the same length.
    """
    original = model.run
    chunk_steps = max(1, int(round(CHUNK_MS / dt_ms)))

    def run(duration_ms):
        steps = int(round(float(duration_ms) / dt_ms))
        done = 0
        while done < steps:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            n = min(chunk_steps, steps - done)
            original(n * dt_ms)
            done += n
            if on_progress is not None and total_ms > 0:
                simulated = float(model.t_ms)
                on_progress(min(1.0, simulated / total_ms), simulated)

    model.run = run


def _run_windows(model, duration_ms: float, windows: list[dict], rate_hz: float) -> None:
    """Silence, then each [on, off) at rate_hz, then silence to duration_ms. One flat rate for every window."""
    n = len(model.stim)
    zeros = np.zeros(n)
    rates = np.full(n, float(rate_hz))
    clock = 0.0
    for window in windows:
        on, off = float(window["onMs"]), float(window["offMs"])
        if on > clock:
            model.set_stim_rates(zeros)
            model.run(on - clock)
        model.set_stim_rates(rates)
        model.run(off - on)
        clock = off
    if duration_ms > clock + 1e-9:
        model.set_stim_rates(zeros)
        model.run(duration_ms - clock)


def _run_window(model, duration_ms: float, on_ms: float, off_ms: float, rate_hz: float) -> None:
    n = len(model.stim)
    zeros = np.zeros(n)
    if on_ms > 0:
        model.set_stim_rates(zeros)
        model.run(on_ms)
    model.set_stim_rates(np.full(n, float(rate_hz)))
    model.run(off_ms - on_ms)
    if duration_ms > off_ms + 1e-9:
        model.set_stim_rates(zeros)
        model.run(duration_ms - off_ms)


def _units(model, neurons, silenced: set[int], record, roi_of, soma_of) -> list[dict]:
    meta = neurons.drop_duplicates("bodyId").set_index("bodyId")
    lif = [int(b) for b in np.asarray(model.lif_ids).tolist()]
    stim_ids = [int(b) for b in model.stim["bodyId"].tolist()]
    stim_set = set(stim_ids)
    present = []
    seen = set()
    for body in lif + stim_ids + [int(b) for b in silenced]:
        if body in seen or body not in meta.index:
            continue
        seen.add(body)
        present.append(body)
    mode = (record or {}).get("mode", "all")
    if mode == "bodyIds":
        wanted = {int(b) for b in record["bodyIds"]}
        present = [b for b in present if b in wanted]
    elif mode == "roi":
        rois = set(record["roi"])
        present = [b for b in present if roi_of is not None and _opt_str(_lookup(roi_of, b)) in rois]
    present.sort()
    units = []
    for index, body in enumerate(present):
        row = meta.loc[body]
        roi = _lookup(roi_of, body) if roi_of is not None else None
        soma = None if not soma_of else soma_of.get(int(body))
        units.append({
            "unitIndex": index,
            "bodyId": int(body),
            "type": _opt_str(row.get("type") if hasattr(row, "get") else row["type"]),
            "superclass": _opt_str(row["superclass"]) if "superclass" in row.index else None,
            "side": _side(row["somaSide"]) if "somaSide" in row.index else None,
            "primaryRoi": _opt_str(roi),
            "stimulated": body in stim_set,
            "silenced": body in silenced,
            "somaIndex": None if soma is None else int(soma),
        })
    return units


def _lookup(series, body):
    if series is None or body not in series.index:
        return None
    return series.loc[body]


def _spikes(model, units: list[dict], duration_s: float):
    index_of = {int(u["bodyId"]): int(u["unitIndex"]) for u in units}
    frame = model.spike_frame()
    if frame.empty:
        return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.float64)
    body = frame["bodyId"].astype("int64")
    keep = body.isin(index_of)
    times = frame.loc[keep, "t_ms"].to_numpy(dtype=np.float64) / 1000.0
    unit = body.loc[keep].map(index_of).to_numpy(dtype=np.int64)
    inside = (times >= 0.0) & (times < duration_s)
    return unit[inside], times[inside]


def run_simulation(neurons: pd.DataFrame, edges: pd.DataFrame, request: dict, *,
                   cancel=None, on_progress=None, soma_of: dict | None = None,
                   data_dir: str | None = None, provenance: dict | None = None) -> dict:
    """Build a CNSModel and run the job. ``request`` is a checked jobRequest."""
    from flycns.graph import drop_mixed_chemical
    from flycns.model import CNSModel, LIFParams

    dt = canonical_dt(request["dtMs"])
    imported = float(LIFParams().dt_ms)
    if abs(imported - dt) > 1e-9:
        raise RuntimeError(
            f"flycns.model was imported with FLYCNS_DT_MS={imported}; this job asks for {dt}. "
            "A different dt needs its own worker process, with the variable set before import."
        )
    if cancel is not None and cancel.is_set():
        raise Cancelled()

    neurons = neurons.reset_index(drop=True)
    edges, silenced = silence_edges(edges, neurons, request.get("silence"))
    edges = drop_mixed_chemical(edges, neurons)
    types = stim_types_for(request, neurons)
    if not types:
        raise ValueError(
            f"protocol {request['protocol']!r} matched no cell types. "
            "Pass stimulus.types, or load neurons that carry the protocol's annotations."
        )
    model = CNSModel(neurons, edges, types, LIFParams(seed=int(request["seed"])), electrical=True)
    duration_ms = float(request["durationMs"])
    _install_chunking(model, dt, duration_ms, cancel, on_progress)

    stimulus_in = request.get("stimulus")
    extra_stimulus: dict = {}
    if stimulus_in and stimulus_in.get("trials"):
        rate_hz = float(stimulus_in["rateHz"])
        on_ms, off_ms = float(stimulus_in["onMs"]), float(stimulus_in["offMs"])
        _run_windows(model, duration_ms, stimulus_in["trials"], rate_hz)
        extra_stimulus = {"trials": [{"onMs": float(w["onMs"]), "offMs": float(w["offMs"])} for w in stimulus_in["trials"]]}
        if stimulus_in.get("schedule"):
            extra_stimulus["schedule"] = stimulus_in["schedule"]
    elif request["protocol"] == "loom" and not stimulus_in:
        from flycns.protocols import GAIN_SIGMA_DEFAULT, PEAK_HZ_DEFAULT, loom_protocol
        n_trials, leftover = loom_schedule(duration_ms)
        # Onsets come back from loom_protocol itself: [(onset_ms, gain), ...]. offMs is that
        # onset plus the burst we asked it to run. Gains are not on the trial object.
        returned = loom_protocol(model, n_trials=n_trials, burst_ms=LOOM_BURST_MS, gap_ms=LOOM_GAP_MS,
                                 seed=int(request["seed"]))
        if leftover > 1e-9:
            model.run(leftover)
        if len(returned) != n_trials:
            raise RuntimeError(f"loom_protocol returned {len(returned)} trials, asked for {n_trials}")
        windows = []
        for onset, _gain in returned:
            # Brian2's clock is a hair off whole milliseconds (300 → 300.0000000000001).
            on = round(float(onset), 4)
            windows.append({"onMs": on, "offMs": round(on + LOOM_BURST_MS, 4)})
        rate_hz = float(PEAK_HZ_DEFAULT)
        on_ms, off_ms = windows[0]["onMs"], windows[0]["offMs"]
        extra_stimulus = {
            "trials": windows,
            "schedule": {
                "source": "flycns.protocols.loom_protocol",
                "params": {
                    "n_trials": n_trials,
                    "burst_ms": LOOM_BURST_MS,
                    "gap_ms": LOOM_GAP_MS,
                    "peak_hz": float(PEAK_HZ_DEFAULT),
                    "gain_sigma": float(GAIN_SIGMA_DEFAULT),
                    "seed": int(request["seed"]),
                },
            },
        }
    else:
        window = stimulus_in or _default_window(request["protocol"])
        rate_hz = float(window["rateHz"])
        on_ms, off_ms = float(window["onMs"]), float(window["offMs"])
        _run_window(model, duration_ms, on_ms, off_ms, rate_hz)

    if on_progress is not None:
        on_progress(1.0, duration_ms)

    roi_of = _roi_lookup(neurons, data_dir)
    units = _units(model, neurons, silenced, request.get("record"), roi_of, soma_of or {})
    duration_s = duration_ms / 1000.0
    spike_unit, spike_t = _spikes(model, units, duration_s)
    driven = sorted({str(t) for t in model.stim["type"].tolist()})
    prov = provenance or {}
    sim = {
        "flycnsSha": prov.get("flycnsSha"),
        "modelHash": prov.get("modelHash"),
        "dataManifestDigest": prov.get("dataManifestDigest"),
        "seed": int(request["seed"]),
        "dtMs": dt,
        "protocol": request["protocol"],
        "stimulus": {"types": driven, "rateHz": rate_hz, "onMs": on_ms, "offMs": off_ms, **extra_stimulus},
        "silence": request.get("silence"),
        "recordMode": (request.get("record") or {}).get("mode", "all"),
    }
    return {
        "cancelled": False,
        "units": units,
        "spike_unit": spike_unit,
        "spike_t_s": spike_t,
        "edges": edges,
        "sim": sim,
        "simulatedMs": duration_ms,
    }


def _default_window(protocol: str) -> dict:
    if protocol == "sound":
        return dict(SOUND_WINDOW)
    if protocol == "taste":
        return dict(TASTE_WINDOW)
    raise ValueError(f"protocol {protocol!r} requires a stimulus block")


class FlycnsRunner:
    """Loads the MaleCNS graph once per worker and runs jobs against it."""

    def __init__(self, data_dir: str | None, somata_manifest: str | None):
        self.data_dir = data_dir
        self.soma_of = load_soma_index(somata_manifest) if somata_manifest else {}
        self._graph = None
        self._provenance = None

    def provenance(self) -> dict:
        if self._provenance is None:
            self._provenance = read_provenance()
        return self._provenance

    def _frames(self):
        if self._graph is None:
            from flycns import load_graph
            root = Path(__import__("flycns").__file__).resolve().parents[1]
            data_dir = self.data_dir or str(root / "data")
            neurons, edges = load_graph(data_dir)
            self._graph = (neurons, edges, data_dir)
        return self._graph

    def run_job(self, request: dict, cancel, on_progress) -> dict:
        if cancel is not None and cancel.is_set():
            return {"cancelled": True, "simulatedMs": 0.0}
        neurons, edges, data_dir = self._frames()
        try:
            return run_simulation(
                neurons, edges, request, cancel=cancel, on_progress=on_progress,
                soma_of=self.soma_of, data_dir=data_dir, provenance=self.provenance(),
            )
        except Cancelled:
            raise
        except SystemExit as exc:
            raise RuntimeError(str(exc) or "FLYCNS exited") from exc

