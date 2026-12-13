# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Model Lab analyses of one simulated run (WP2b). Output = C5 `sim-analysis/1` sections
(contracts/schemas/c5-sim-analysis.schema.json). REACT renders these; it never recomputes them, so
this module is the reference implementation.

Inputs are the same arrays the exporter already has:
  spike_unit  int[n]   index into `units`
  spike_t_s   float[n] seconds from t = 0
  units       DataFrame in unitIndex order: bodyId, type, superclass, primaryRoi, stimulated
  edges       FLYCNS edge table: pre, post (bodyIds), weight (synapses), sign (+1/-1)

Definitions (each written into the output, so a reader never has to guess):
  psth        rate = spikes / (nUnits * bin seconds), per group per bin
  latency     baseline-threshold: rate > baseline mean + k*SD for m consecutive bins at or after
              stimulus onset; latency = start of the first such bin - onset; null if never
  cascade     active cells only (>= 1 spike); stimulated cells are hop 0 (even if silent);
              hop = BFS distance over edges between active cells; only edges from hop h to h+1 kept
  population  PCA (SVD of the centred bins x groups rate matrix) of the psth
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone

import numpy as np
import pandas as pd

PRODUCER = {"name": "flysim-svc/analysis", "version": "0.2.0"}
GROUP_COLUMN = {"neuropil": "primaryRoi", "cellType": "type", "superclass": "superclass"}


def _check_inputs(spike_unit, spike_t_s, units, duration_s):
    u = np.asarray(spike_unit)
    t = np.asarray(spike_t_s, dtype=np.float64)
    if u.shape != t.shape or u.ndim != 1:
        raise ValueError("spike_unit and spike_t_s must be 1-D and the same length")
    if u.size and (u.min() < 0 or u.max() >= len(units)):
        raise ValueError("spike_unit index out of range of units")
    if t.size and (not np.isfinite(t).all() or t.min() < 0 or t.max() >= duration_s):
        raise ValueError(f"spike times must be finite and in [0, {duration_s}) s")
    return u.astype(np.int64), t


def _group_index(units: pd.DataFrame, grouping: str):
    """(keys sorted, per-unit group position or -1, units per group)."""
    col = GROUP_COLUMN[grouping]
    vals = units[col] if col in units else pd.Series([None] * len(units))
    vals = vals.where(vals.notna() & (vals.astype(str) != ""), None)
    keys = sorted({str(v) for v in vals if v is not None})
    pos = {k: i for i, k in enumerate(keys)}
    gidx = np.array([pos[str(v)] if v is not None else -1 for v in vals], dtype=np.int64)
    n_units = np.bincount(gidx[gidx >= 0], minlength=len(keys))
    return keys, gidx, n_units


def _rates(u, t, gidx, n_units, n_groups, bin_ms, t_start_ms, n_bins):
    """rates[g, b] in Hz."""
    g = gidx[u] if u.size else np.zeros(0, np.int64)
    b = np.floor((t * 1000.0 - t_start_ms) / bin_ms + 1e-9).astype(np.int64) if t.size else np.zeros(0, np.int64)
    keep = (g >= 0) & (b >= 0) & (b < n_bins)
    counts = np.zeros((n_groups, n_bins))
    np.add.at(counts, (g[keep], b[keep]), 1.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(n_units[:, None] > 0, counts / (n_units[:, None] * bin_ms / 1000.0), 0.0)


def _whole_bins(span_ms, bin_ms, what):
    n = span_ms / bin_ms
    if n < 1 or abs(n - round(n)) > 1e-6:
        raise ValueError(f"{what}: {span_ms} ms is not a whole number of {bin_ms} ms bins")
    return int(round(n))


def compute_psth(spike_unit, spike_t_s, units, duration_s, *, grouping="neuropil", bin_ms=5.0,
                 baseline_ms=(0.0, 200.0)) -> dict:
    u, t = _check_inputs(spike_unit, spike_t_s, units, duration_s)
    if not (0 <= baseline_ms[0] < baseline_ms[1] <= duration_s * 1000):
        raise ValueError("baseline_ms must satisfy 0 <= start < end <= duration")
    n_bins = _whole_bins(duration_s * 1000.0, bin_ms, "psth")
    keys, gidx, n_units = _group_index(units, grouping)
    r = _rates(u, t, gidx, n_units, len(keys), bin_ms, 0.0, n_bins)
    return {"grouping": grouping, "binMs": float(bin_ms), "tStartMs": 0.0, "nBins": n_bins,
            "baselineMs": [float(baseline_ms[0]), float(baseline_ms[1])],
            "groups": [{"key": k, "nUnits": int(n_units[i]), "rateHz": [float(x) for x in r[i]]}
                       for i, k in enumerate(keys) if n_units[i] > 0]}


def compute_latency(spike_unit, spike_t_s, units, duration_s, *, stimulus_on_ms, grouping="neuropil",
                    bin_ms=1.0, k=3.0, consecutive_bins=2, baseline_ms=(0.0, 200.0)) -> dict:
    u, t = _check_inputs(spike_unit, spike_t_s, units, duration_s)
    if not (0 <= baseline_ms[0] < baseline_ms[1] <= stimulus_on_ms):
        raise ValueError("baseline must end at or before stimulus onset")
    n_bins = _whole_bins(duration_s * 1000.0, bin_ms, "latency")
    keys, gidx, n_units = _group_index(units, grouping)
    r = _rates(u, t, gidx, n_units, len(keys), bin_ms, 0.0, n_bins)
    return _latency_section(r, keys, n_units, grouping=grouping, t_start_ms=0.0, bin_ms=bin_ms,
                            stimulus_on_ms=stimulus_on_ms, baseline_ms=baseline_ms, k=k, consecutive_bins=consecutive_bins)


def _latency_section(r, keys, n_units, *, grouping, t_start_ms, bin_ms, stimulus_on_ms, baseline_ms, k,
                     consecutive_bins) -> dict:
    """The baseline-threshold rule on rates r[g, b] whose bin 0 starts at t_start_ms. Shared by the
    whole-run latency and the trial-aligned one so both follow the same rule."""
    n_bins = r.shape[1]
    b0 = int(round((baseline_ms[0] - t_start_ms) / bin_ms))
    b1 = int(round((baseline_ms[1] - t_start_ms) / bin_ms))
    onset = int(np.floor((stimulus_on_ms - t_start_ms) / bin_ms + 1e-9))
    groups = []
    for i, key in enumerate(keys):
        if n_units[i] == 0:
            continue
        base = r[i, b0:b1]
        thr = base.mean() + k * base.std()
        above = r[i, onset:] > thr
        lat = None
        run = 0
        for j, a in enumerate(above):
            run = run + 1 if a else 0
            if run == consecutive_bins:
                lat = float((onset + j - consecutive_bins + 1) * bin_ms + t_start_ms - stimulus_on_ms)
                break
        groups.append({"key": key, "latencyMs": lat, "peakRateHz": float(r[i, onset:].max()) if onset < n_bins else 0.0})
    groups.sort(key=lambda g: (g["latencyMs"] is None, g["latencyMs"] if g["latencyMs"] is not None else 0.0, g["key"]))
    return {"grouping": grouping, "stimulusOnMs": float(stimulus_on_ms),
            "rule": {"kind": "baseline-threshold", "k": float(k), "consecutiveBins": int(consecutive_bins),
                     "binMs": float(bin_ms), "baselineMs": [float(baseline_ms[0]), float(baseline_ms[1])]},
            "groups": groups}


def compute_trials(spike_unit, spike_t_s, units, duration_s, *, onsets_ms, pre_ms, post_ms, grouping="neuropil",
                   bin_ms=5.0, latency_bin_ms=1.0, k=3.0, consecutive_bins=2) -> dict:
    """C5 trials: spikes cut into [onset - pre, onset + post) around every onset and pooled.
    rate = spikes / (nUnits * nTrials * bin). Times in the result are ms from trial onset.
    Windows may overlap if the caller asks for it; compute_analysis chooses them so they do not."""
    u, t = _check_inputs(spike_unit, spike_t_s, units, duration_s)
    onsets = [float(x) for x in onsets_ms]
    if len(onsets) < 2:
        raise ValueError("trial alignment needs at least 2 onsets")
    if any(b <= a for a, b in zip(onsets, onsets[1:])):
        raise ValueError("onsets must be ascending")
    if pre_ms <= 0 or post_ms <= 0:
        raise ValueError("pre_ms and post_ms must be positive (pre is the baseline)")
    if onsets[0] - pre_ms < -1e-9 or onsets[-1] + post_ms > duration_s * 1000.0 + 1e-9:
        raise ValueError("a trial window falls outside the run")
    n_bins = _whole_bins(pre_ms + post_ms, bin_ms, "trials psth")
    n_lat = _whole_bins(pre_ms + post_ms, latency_bin_ms, "trials latency")
    t_ms = t * 1000.0
    pu, pt = [], []
    for on in onsets:
        sel = (t_ms >= on - pre_ms) & (t_ms < on + post_ms)
        pu.append(u[sel]); pt.append((t_ms[sel] - on) / 1000.0)
    pu = np.concatenate(pu) if pu else np.zeros(0, np.int64)
    pt = np.concatenate(pt) if pt else np.zeros(0)
    keys, gidx, n_units = _group_index(units, grouping)
    n = len(onsets)
    r = _rates(pu, pt, gidx, n_units, len(keys), bin_ms, -pre_ms, n_bins) / n
    rl = _rates(pu, pt, gidx, n_units, len(keys), latency_bin_ms, -pre_ms, n_lat) / n
    base = (-float(pre_ms), 0.0)
    psth = {"grouping": grouping, "binMs": float(bin_ms), "tStartMs": -float(pre_ms), "nBins": n_bins,
            "baselineMs": list(base),
            "groups": [{"key": kk, "nUnits": int(n_units[i]), "rateHz": [float(x) for x in r[i]]}
                       for i, kk in enumerate(keys) if n_units[i] > 0]}
    latency = _latency_section(rl, keys, n_units, grouping=grouping, t_start_ms=-pre_ms, bin_ms=latency_bin_ms,
                               stimulus_on_ms=0.0, baseline_ms=base, k=k, consecutive_bins=consecutive_bins)
    return {"nTrials": n, "onsetsMs": onsets, "preMs": float(pre_ms), "postMs": float(post_ms),
            "psth": psth, "latency": latency}


def trial_windows(trials: list[dict], duration_s: float, *, bin_ms=5.0, max_pre_ms=200.0):
    """Default (pre, post) for a schedule: pre up to max_pre_ms of baseline, post up to the next onset,
    both whole bins and inside the run, so trial windows never overlap."""
    onsets = [float(tr["onMs"]) for tr in trials]
    spacing = min(b - a for a, b in zip(onsets, onsets[1:]))
    pre = min(max_pre_ms, onsets[0], spacing / 2)
    pre = np.floor(pre / bin_ms + 1e-9) * bin_ms
    post = min(spacing - pre, duration_s * 1000.0 - onsets[-1])
    post = np.floor(post / bin_ms + 1e-9) * bin_ms
    return float(pre), float(post)


def compute_cascade(spike_unit, spike_t_s, units, edges: pd.DataFrame, duration_s, *, max_hops=6,
                    max_nodes=5000) -> dict:
    u, t = _check_inputs(spike_unit, spike_t_s, units, duration_s)
    body = units["bodyId"].to_numpy(dtype=np.int64)
    stim = [int(b) for b, s in zip(body, units["stimulated"].fillna(False).astype(bool)) if s]
    if not stim:
        raise ValueError("cascade needs at least one stimulated unit")
    first = {}
    for ui, ti in zip(u, t):
        b = int(body[ui])
        if b not in first or ti < first[b]:
            first[b] = float(ti)
    active = set(first) | set(stim)
    e = edges[edges["pre"].isin(active) & edges["post"].isin(active)]
    out_edges = {}
    for pre, post, w, s in zip(e["pre"].to_numpy(), e["post"].to_numpy(), e["weight"].to_numpy(), e["sign"].to_numpy()):
        out_edges.setdefault(int(pre), []).append((int(post), int(w), int(np.sign(s))))
    hop = {b: 0 for b in stim}
    q = deque(stim)
    truncated = False
    while q:
        b = q.popleft()
        if hop[b] >= max_hops:
            truncated = truncated or bool(out_edges.get(b))
            continue
        for post, _, _ in out_edges.get(b, ()):
            if post not in hop:
                if len(hop) >= max_nodes:
                    truncated = True
                    break
                hop[post] = hop[b] + 1
                q.append(post)
    nodes = [{"bodyId": b, "hop": h, "firstSpikeMs": round(first[b] * 1000.0, 4) if b in first else None}
             for b, h in sorted(hop.items(), key=lambda kv: (kv[1], kv[0]))]
    kept = [{"pre": pre, "post": post, "synapses": w, "sign": s}
            for pre, lst in out_edges.items() if pre in hop
            for post, w, s in lst if post in hop and hop[post] == hop[pre] + 1 and s in (-1, 1)]
    kept.sort(key=lambda d: (hop[d["pre"]], d["pre"], d["post"]))
    return {"stimulated": sorted(stim), "maxHops": int(max_hops), "truncated": truncated, "nodes": nodes, "edges": kept}


def compute_population(psth: dict, run_ref: dict, *, label="run", components=3) -> dict:
    groups = psth["groups"]
    if len(groups) < 2:
        raise ValueError("population needs at least two groups")
    X = np.array([g["rateHz"] for g in groups]).T          # bins x groups
    X = X - X.mean(axis=0, keepdims=True)
    _, s, vt = np.linalg.svd(X, full_matrices=False)
    k = int(min(components, len(s)))
    var = s**2
    total = var.sum()
    ev = (var[:k] / total) if total > 0 else np.zeros(k)
    traj = X @ vt[:k].T
    return {"method": "pca", "grouping": psth["grouping"], "binMs": psth["binMs"], "components": k,
            "explainedVariance": [float(v) for v in ev],
            "conditions": [{"label": label, "runRef": run_ref, "trajectory": [[float(x) for x in row] for row in traj]}]}


def compute_analysis(spike_unit, spike_t_s, units, duration_s, *, run_ref: dict, stimulus: dict,
                     edges: pd.DataFrame | None = None, grouping="neuropil", psth_bin_ms=5.0,
                     baseline_ms=None, computed_at: str | None = None) -> dict:
    """All sections that the inputs allow. Baseline defaults to [0, stimulus onset)."""
    on = float(stimulus["onMs"])
    base = baseline_ms or (0.0, on)
    out = {"schemaVersion": "sim-analysis/1", "kind": "SIMULATED", "runRef": run_ref, "producer": PRODUCER,
           "computedAt": computed_at or datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")}
    if base[1] > base[0]:
        out["psth"] = compute_psth(spike_unit, spike_t_s, units, duration_s, grouping=grouping, bin_ms=psth_bin_ms, baseline_ms=base)
        out["latency"] = compute_latency(spike_unit, spike_t_s, units, duration_s, stimulus_on_ms=on, grouping=grouping, baseline_ms=base)
        if len(out["psth"]["groups"]) >= 2:
            out["population"] = compute_population(out["psth"], run_ref)
    trials = stimulus.get("trials") or []
    if len(trials) >= 2:
        pre, post = trial_windows(trials, duration_s, bin_ms=psth_bin_ms)
        if pre > 0 and post > 0:
            out["trials"] = compute_trials(spike_unit, spike_t_s, units, duration_s,
                                           onsets_ms=[tr["onMs"] for tr in trials], pre_ms=pre, post_ms=post,
                                           grouping=grouping, bin_ms=psth_bin_ms)
    if edges is not None and units["stimulated"].fillna(False).astype(bool).any():
        out["cascade"] = compute_cascade(spike_unit, spike_t_s, units, edges, duration_s)
    return out
