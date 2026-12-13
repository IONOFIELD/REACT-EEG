# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""roi-rate-alpha/1 on a hand-built 10-neuron graph. Each test states the number it expects and why.

Run from services/flysim-svc:  python -m pytest export/tests -q
"""
import numpy as np
import pandas as pd
import pytest

from export.roi_proxy import alpha_kernel, compute_roi_traces, roi_psp_proxy, roi_rate_alpha
from export.tests.toy_graph import BODY_IDS, ROI_SYNAPSES, toy_spikes

FS = 1000


def run(u, t, duration=1.0, **kw):
    return roi_rate_alpha(u, t, BODY_IDS, ROI_SYNAPSES, duration, **kw)


def ch(tr, roi):
    return tr.data[tr.rois.index(roi)]


def test_kernel_has_unit_area_and_peaks_at_tau():
    k = alpha_kernel(5.0, 10_000)
    assert abs(k.sum() / 10_000 - 1.0) < 1e-12
    assert abs(np.argmax(k) / 10_000 - 0.005) < 1e-4          # alpha peaks at t = tau


def test_single_spike_area_equals_synapse_count_and_peaks_at_tau():
    # unit 0 has 30 output synapses, all in AMMC(L): area under the trace = 30 events
    tr = run(np.array([0]), np.array([0.300]))
    x = ch(tr, "AMMC(L)")
    assert abs(x.sum() / FS - 30.0) < 30 * 1e-3
    assert abs((np.argmax(x) / FS) - 0.305) <= 0.001           # spike + tau, within one 1 kHz sample
    assert np.abs(np.delete(tr.data, tr.rois.index("AMMC(L)"), axis=0)).max() == 0.0


def test_superposition():
    a = run(np.array([0]), np.array([0.300]))
    b = run(np.array([2]), np.array([0.410]))
    both = run(np.array([0, 2]), np.array([0.300, 0.410]))
    np.testing.assert_allclose(both.data, a.data + b.data, atol=1e-9)


def test_split_follows_synapse_counts():
    # unit 2 (index 2): pre AMMC(L) 10, GNG 30 -> areas 10 and 30, ratio 1:3
    tr = run(np.array([2]), np.array([0.300]))
    assert abs(ch(tr, "AMMC(L)").sum() / FS - 10) < 0.01
    assert abs(ch(tr, "GNG").sum() / FS - 30) < 0.03


def test_post_side_uses_input_counts():
    # unit 6 (index 6): post GNG 60
    tr = run(np.array([6]), np.array([0.300]), side="post")
    assert abs(ch(tr, "GNG").sum() / FS - 60) < 0.06


def test_fraction_weighting_gives_each_spike_area_one():
    u, t = toy_spikes()
    tr = run(u, t, weighting="fraction")
    # 10 spikes; unit 8 (no roiInfo) adds nothing, so total area = 9
    assert abs(tr.data.sum() / FS - 9.0) < 0.01


def test_total_area_is_conserved_on_the_toy_cascade():
    u, t = toy_spikes()
    tr = run(u, t)
    pre = ROI_SYNAPSES.groupby("bodyId").pre.sum()
    expected = sum(pre.get(BODY_IDS[i], 0) for i in u)
    assert abs(tr.data.sum() / FS - expected) < expected * 1e-3
    assert tr.missing_roi_data == 1                             # unit 8 has no roiInfo row
    assert tr.n_units == 10
    gng = tr.rois.index("GNG")
    assert tr.n_neurons[gng] == 5 and tr.n_synapses[gng] == 30 + 40 + 20 + 5 + 5   # units 2,3,4,6,7; 8 has no row


def test_restricting_channels_keeps_fraction_weights():
    u, t = toy_spikes()
    full = run(u, t, weighting="fraction")
    only = run(u, t, weighting="fraction", rois=["GNG"])
    np.testing.assert_allclose(only.data[0], ch(full, "GNG"), atol=1e-12)


def test_anti_aliasing_beats_naive_decimation():
    # 625 Hz train: period 1.6 ms = exactly 16 sim bins, so the binned train has no jitter
    # subharmonics. At 1 kHz output, 625 Hz folds to 375 Hz. Naive [::10] keeps what the alpha
    # kernel leaves at 625 Hz (about 2.6e-3 of DC); the FIR must cut the 375 Hz alias far below that.
    t = np.arange(1250) * 0.0016
    u = np.zeros(len(t), dtype=int)
    good = run(u, t, duration=2.0).data[0]
    naive = run(u, t, duration=2.0, out_rate_hz=10_000).data[0][::10]

    def alias_ratio(x):
        x = x[200:-200] - x[200:-200].mean()                   # drop onset and end transients
        f = np.fft.rfftfreq(len(x), 1 / FS)
        s = np.abs(np.fft.rfft(x * np.hanning(len(x)))) * 2 / (0.5 * len(x))   # Hann-corrected amplitude
        dc = 30 * 625                                           # 30 synapses * 625 spikes/s
        return s[np.argmin(np.abs(f - 375))] / dc

    assert alias_ratio(naive) > 1e-4
    assert alias_ratio(good) < alias_ratio(naive) / 100


def test_steady_train_has_no_end_of_record_ringing():
    # constant 500 Hz drive: steady state = 30 * 500 = 15,000 events/s. The last samples of the record
    # must stay within 1% of it (zero padding at the end used to overshoot by ~9%).
    t = np.arange(500) * 0.002
    tr = run(np.zeros(len(t), dtype=int), t, duration=1.0)
    x = tr.data[0]
    assert np.abs(x[-20:] / 15_000 - 1).max() < 0.01
    assert np.abs(x[300:-20] / 15_000 - 1).max() < 0.01


def test_deterministic():
    u, t = toy_spikes()
    np.testing.assert_array_equal(run(u, t).data, run(u, t).data)


def test_bodyid_above_uint32_is_kept():
    tr = run(np.array([9]), np.array([0.300]))
    assert abs(ch(tr, "SAD").sum() / FS - 12) < 0.012


@pytest.mark.parametrize("u,t,dur,msg", [
    ([0], [1.0], 1.0, "in \\[0"),
    ([0], [-0.1], 1.0, "in \\[0"),
    ([10], [0.1], 1.0, "out of range"),
    ([0], [np.nan], 1.0, "finite"),
    ([0], [0.1], 1.00005, "whole number"),
])
def test_rejects_bad_input(u, t, dur, msg):
    with pytest.raises(ValueError, match=msg):
        run(np.array(u), np.array(t), duration=dur)


def test_rejects_bad_roi_table():
    bad = pd.concat([ROI_SYNAPSES, ROI_SYNAPSES.iloc[[0]]])
    with pytest.raises(ValueError, match="duplicate"):
        roi_rate_alpha(np.array([0]), np.array([0.1]), BODY_IDS, bad, 1.0)


def test_psp_proxy_is_an_explicit_stub():
    with pytest.raises(NotImplementedError, match="stub"):
        roi_psp_proxy()
    with pytest.raises(ValueError, match="unknown signal model"):
        compute_roi_traces("roi-lfp/9")
