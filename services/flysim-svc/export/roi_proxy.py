# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Per-neuropil "virtual electrode" signals from simulated spikes (WP2).

These are model proxies, not biophysical local field potentials. Every output says so.

Signal models
-------------
roi-rate-alpha/1   (implemented)
    For each ROI r:

        x_r(t) = sum over recorded units u, sum over spikes k of u:  W[u, r] * a(t - t_uk)

    a(t) = (t / tau^2) * exp(-t / tau) for t >= 0, normalised to unit area, so x_r is in
    *synaptic release events per second* (alpha-smoothed) when W counts synapses.

    W[u, r] comes from neuPrint roiInfo (C3 roi_synapses.parquet):
      side="pre"  (default): u's OUTPUT synapses in r. A spike of u releases transmitter at u's
                  output synapses, so this is where the synaptic current it causes is located.
      side="post": u's INPUT synapses in r (the side the debrief named; kept as an option).
      weighting="synapses" (default): W is the synapse count, so a cell with 1,000 synapses in r
                  weighs 100x one with 10.
      weighting="fraction": each row of W sums to 1, so every spike adds the same total.

    Spikes are binned at the simulation rate (default 10 kHz, dt 0.1 ms), convolved with a(t)
    there, then resampled to the output rate (default 1 kHz) with scipy.signal.resample_poly,
    which applies a Kaiser-windowed FIR anti-alias filter. That filter is symmetric, so the
    output can show a tiny ripple a few ms before a spike's onset; it is not strictly causal.
    Ends are extended with a straight line (padtype="line"), not zeros, so the last ~10 ms of a
    record do not ring; the last samples still depend on that assumption.

roi-psp-proxy/1    (stub, raises NotImplementedError; see roi_psp_proxy)

Only recorded units contribute. If a job recorded a subset (record.mode "roi" or "bodyIds"),
the traces cover that subset only; RoiTraces.n_units and the sidecar record this.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction

import numpy as np
import pandas as pd
from scipy.signal import oaconvolve, resample_poly

SIGNAL_MODELS = ("roi-rate-alpha/1", "roi-psp-proxy/1")
ANTI_ALIAS = "scipy.signal.resample_poly (Kaiser beta=5 FIR, padtype=line)"
KERNEL_SPAN_TAUS = 15.0          # alpha mass beyond 15 tau is (1 + 15) e^-15 = 5e-6; renormalised anyway


@dataclass(frozen=True)
class RoiTraces:
    signal_model: str
    rois: tuple[str, ...]
    data: np.ndarray                 # (n_rois, n_samples) float64
    sample_rate_hz: int
    unit: str                        # EDF physical dimension (<= 8 chars)
    n_neurons: np.ndarray            # per ROI: recorded units with >= 1 synapse there (chosen side)
    n_synapses: np.ndarray           # per ROI: those units' synapses there (chosen side), raw counts
    n_units: int                     # recorded units passed in
    missing_roi_data: int            # recorded units with no row in roi_synapses
    params: dict = field(default_factory=dict)

    @property
    def duration_s(self) -> float:
        return self.data.shape[1] / self.sample_rate_hz


def alpha_kernel(tau_ms: float, rate_hz: float) -> np.ndarray:
    """a(t) = t/tau^2 * exp(-t/tau), sampled at t = k/rate, scaled so sum(a) / rate == 1."""
    if tau_ms <= 0 or rate_hz <= 0:
        raise ValueError("tau_ms and rate_hz must be positive")
    tau = tau_ms / 1000.0
    n = int(np.ceil(KERNEL_SPAN_TAUS * tau * rate_hz)) + 1
    t = np.arange(n) / rate_hz
    k = (t / tau**2) * np.exp(-t / tau)
    return k * (rate_hz / k.sum())


def _whole_samples(duration_s: float, rate_hz: float, what: str) -> int:
    n = duration_s * rate_hz
    if abs(n - round(n)) > 1e-6:
        raise ValueError(f"duration {duration_s} s is not a whole number of {what} samples at {rate_hz} Hz")
    return int(round(n))


def _weights(unit_body_ids, roi_synapses: pd.DataFrame, side: str, weighting: str, rois):
    if side not in ("pre", "post"):
        raise ValueError(f"side must be 'pre' or 'post', not {side!r}")
    if weighting not in ("synapses", "fraction"):
        raise ValueError(f"weighting must be 'synapses' or 'fraction', not {weighting!r}")
    need = {"bodyId", "roi", side}
    if not need <= set(roi_synapses.columns):
        raise ValueError(f"roi_synapses needs columns {sorted(need)}; has {sorted(roi_synapses.columns)}")
    ids = pd.Index(np.asarray(unit_body_ids, dtype=np.int64))
    if ids.has_duplicates:
        raise ValueError("unit_body_ids has duplicates")
    tab = roi_synapses[roi_synapses["bodyId"].isin(ids) & (roi_synapses[side] > 0)]
    if (tab[side] < 0).any():
        raise ValueError("negative synapse counts")
    if tab.duplicated(["bodyId", "roi"]).any():
        raise ValueError("roi_synapses has duplicate (bodyId, roi) rows")
    roi_list = tuple(sorted(tab["roi"].unique())) if rois is None else tuple(rois)
    roi_pos = pd.Series(np.arange(len(roi_list)), index=list(roi_list))
    tab = tab[tab["roi"].isin(roi_pos.index)]
    counts = np.zeros((len(ids), len(roi_list)), dtype=np.float64)
    counts[ids.get_indexer(tab["bodyId"]), roi_pos.loc[tab["roi"]].to_numpy()] = tab[side].to_numpy(dtype=np.float64)
    covered = set(roi_synapses.loc[roi_synapses["bodyId"].isin(ids), "bodyId"])
    missing = int(len(ids) - len(covered))
    W = counts.copy()
    if weighting == "fraction":
        # normalise over ALL of a unit's ROIs on this side, not only the selected ones, so
        # restricting the channel list never inflates the channels that remain
        tot = roi_synapses[roi_synapses["bodyId"].isin(ids)].groupby("bodyId")[side].sum()
        denom = tot.reindex(ids).fillna(0).to_numpy(dtype=np.float64)
        with np.errstate(invalid="ignore", divide="ignore"):
            W = np.where(denom[:, None] > 0, W / denom[:, None], 0.0)
    return roi_list, W, counts, missing


def roi_rate_alpha(spike_unit, spike_t_s, unit_body_ids, roi_synapses: pd.DataFrame, duration_s: float, *,
                   tau_ms: float = 5.0, side: str = "pre", weighting: str = "synapses",
                   sim_rate_hz: int = 10_000, out_rate_hz: int = 1_000, rois=None) -> RoiTraces:
    """roi-rate-alpha/1. spike_unit indexes unit_body_ids; spike_t_s in seconds, 0 <= t < duration_s."""
    spike_unit = np.asarray(spike_unit)
    spike_t = np.asarray(spike_t_s, dtype=np.float64)
    if spike_unit.shape != spike_t.shape or spike_unit.ndim != 1:
        raise ValueError("spike_unit and spike_t_s must be 1-D and the same length")
    n_units = len(unit_body_ids)
    if spike_unit.size:
        if not np.issubdtype(spike_unit.dtype, np.integer):
            raise ValueError("spike_unit must be integers")
        if spike_unit.min() < 0 or spike_unit.max() >= n_units:
            raise ValueError("spike_unit index out of range of unit_body_ids")
        if not np.isfinite(spike_t).all() or spike_t.min() < 0 or spike_t.max() >= duration_s:
            raise ValueError(f"spike times must be finite and in [0, {duration_s}) s")
    n_sim = _whole_samples(duration_s, sim_rate_hz, "simulation")
    n_out = _whole_samples(duration_s, out_rate_hz, "output")
    ratio = Fraction(int(out_rate_hz), int(sim_rate_hz))

    roi_list, W, counts, missing = _weights(unit_body_ids, roi_synapses, side, weighting, rois)
    kernel = alpha_kernel(tau_ms, sim_rate_hz)
    bins = np.floor(spike_t * sim_rate_hz + 1e-9).astype(np.int64)    # +1e-9: t = k*dt lands in bin k
    bins = np.minimum(bins, n_sim - 1)
    spike_unit = spike_unit.astype(np.int64)
    out = np.zeros((len(roi_list), n_out), dtype=np.float64)
    for r in range(len(roi_list)):
        w = W[spike_unit, r]
        if not w.any():
            continue
        x = np.bincount(bins, weights=w, minlength=n_sim)
        y = oaconvolve(x, kernel)[:n_sim]                              # causal, at sim rate
        z = resample_poly(y, ratio.numerator, ratio.denominator, padtype="line") if ratio != 1 else y
        out[r] = z[:n_out]
    return RoiTraces(
        signal_model="roi-rate-alpha/1", rois=roi_list, data=out, sample_rate_hz=int(out_rate_hz), unit="a.u.",
        n_neurons=(counts > 0).sum(axis=0).astype(np.int64), n_synapses=counts.sum(axis=0).astype(np.int64),
        n_units=int(n_units), missing_roi_data=missing,
        params=dict(tauMs=float(tau_ms), side=side, weighting=weighting, simRateHz=int(sim_rate_hz),
                    antiAlias=f"{ANTI_ALIAS} up={ratio.numerator} down={ratio.denominator}"),
    )


def roi_psp_proxy(*_args, **_kwargs) -> RoiTraces:
    """roi-psp-proxy/1 — NOT IMPLEMENTED.

    TODO(WP2): summed signed synaptic input current per ROI,

        I_r(t) = sum over edges j->i, spikes k of j:  sign_j * w_ji * g(t - t_jk - d) * P(r | j->i)

    with g the PSP/current kernel FLYCNS's LIF model uses (flycns/model.py: tau_syn, w_syn * w_scale),
    sign_j from the edge table (SIGN_MAP), w_ji the edge weight (synapse count), d an optional delay.
    neuPrint gives ROI counts per neuron, not per edge, so P(r | j->i) needs an approximation;
    proposed: P(r | j->i) proportional to pre_j[r] * post_i[r], normalised over r (j's output and i's
    input synapses both in r). Validate that approximation on a sample of edges against
    neuprint fetch_synapse_connections before it is used. Needs the edge table, so it belongs in the
    service process, not the browser.
    """
    raise NotImplementedError("roi-psp-proxy/1 is a stub; use roi-rate-alpha/1 (see the TODO in roi_psp_proxy)")


def compute_roi_traces(signal_model: str, **kwargs) -> RoiTraces:
    if signal_model == "roi-rate-alpha/1":
        return roi_rate_alpha(**kwargs)
    if signal_model == "roi-psp-proxy/1":
        return roi_psp_proxy(**kwargs)
    raise ValueError(f"unknown signal model {signal_model!r}; known: {SIGNAL_MODELS}")
