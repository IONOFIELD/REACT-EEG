// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Jayson Leach
//
// Pure helpers for Model Lab panels: row ordering for the raster, window lookups, per-unit spike
// summaries, colours. No drawing and no I/O here, so they are unit-tested on metadata alone.

/** First index i with arr[i] >= x in a sorted numeric array (binary search). */
export function lowerBound(arr, x) {
  let lo = 0, hi = arr.length;
  while (lo < hi) { const mid = (lo + hi) >>> 1; if (arr[mid] < x) lo = mid + 1; else hi = mid; }
  return lo;
}

/** [i0, i1) index range of sorted times within [t0, t1). */
export function windowRange(t, t0, t1) {
  return [lowerBound(t, t0), lowerBound(t, t1)];
}

/** Per-unit spike count and first-spike time (s, or null) from parsed spikes. */
export function unitSummaries(spikes, nUnits) {
  const count = new Uint32Array(nUnits), first = new Float64Array(nUnits).fill(Infinity);
  for (let i = 0; i < spikes.count; i++) {
    const u = spikes.unit[i];
    count[u]++;
    if (spikes.t[i] < first[u]) first[u] = spikes.t[i];
  }
  return { count, first: Array.from(first, (v) => (Number.isFinite(v) ? v : null)) };
}

export const SORT_MODES = ["hop", "superclass", "neuropil", "firstSpike"];

/**
 * Raster row order (unit indices). Only units that fired, or that were stimulated, get a row.
 *  hop        cascade hop (analysis.cascade), then first spike; units outside the cascade follow
 *  superclass grouped by superclass, then first spike
 *  neuropil   grouped by primary ROI, then first spike
 *  firstSpike earliest first
 */
export function orderUnits(units, summary, mode = "hop", cascade = null) {
  const shown = units.filter((u) => summary.count[u.unitIndex] > 0 || u.stimulated).map((u) => u.unitIndex);
  const first = (i) => summary.first[i] ?? Infinity;
  const hop = new Map((cascade?.nodes || []).map((n) => [n.bodyId, n.hop]));
  const key = {
    hop: (i) => [hop.has(units[i].bodyId) ? hop.get(units[i].bodyId) : Infinity, first(i)],
    superclass: (i) => [units[i].superclass ?? "￿", first(i)],
    neuropil: (i) => [units[i].primaryRoi ?? "￿", first(i)],
    firstSpike: (i) => [first(i), 0],
  }[mode];
  if (!key) throw new Error(`unknown sort mode ${mode}`);
  return shown.sort((a, b) => {
    const ka = key(a), kb = key(b);
    for (let j = 0; j < ka.length; j++) {
      if (ka[j] < kb[j]) return -1;
      if (ka[j] > kb[j]) return 1;
    }
    return a - b;
  });
}

/** Boundaries between groups in an ordered row list, for divider lines and labels. */
export function groupBreaks(order, units, mode, cascade = null) {
  const hop = new Map((cascade?.nodes || []).map((n) => [n.bodyId, n.hop]));
  const label = {
    hop: (i) => (hop.has(units[i].bodyId) ? `hop ${hop.get(units[i].bodyId)}` : "off-cascade"),
    superclass: (i) => units[i].superclass ?? "unknown",
    neuropil: (i) => units[i].primaryRoi ?? "unknown",
    firstSpike: () => null,
  }[mode];
  const out = [];
  let prev;
  order.forEach((u, row) => {
    const l = label(u);
    if (l !== null && l !== prev) { out.push({ row, label: l }); prev = l; }
  });
  return out;
}

// Superclass colours (MaleCNS superclass names); anything else falls back to grey.
const SUPERCLASS_COLORS = {
  sensory: "#F59E0B", ascending_neuron: "#A78BFA", descending_neuron: "#F472B6", motor: "#EF4444",
  central: "#7ec8d9", optic: "#34D399", visual_projection: "#34D399", visual_centrifugal: "#10B981",
  endocrine: "#FBBF24", efferent: "#FB7185", intrinsic_neuron: "#60A5FA", sensory_ascending: "#FCD34D",
};
export const superclassColor = (s) => SUPERCLASS_COLORS[s] || "#9CA3AF";

/** Viridis-like ramp for heatmaps, t in [0, 1]. */
export function heat(t) {
  const x = Math.max(0, Math.min(1, t));
  const stops = [[13, 8, 135], [84, 2, 163], [139, 10, 165], [185, 50, 137], [219, 92, 104], [244, 136, 73], [254, 188, 43], [240, 249, 33]];
  const f = x * (stops.length - 1), i = Math.min(stops.length - 2, Math.floor(f)), r = f - i;
  const c = stops[i].map((v, k) => Math.round(v + (stops[i + 1][k] - v) * r));
  return `rgb(${c[0]},${c[1]},${c[2]})`;
}

/** Groups to show in a PSTH heatmap, ordered by latency (responders first), then by peak rate. */
export function psthRowOrder(psth, latency) {
  const lat = new Map((latency?.groups || []).map((g) => [g.key, g.latencyMs]));
  const peak = (g) => Math.max(0, ...g.rateHz);
  return [...(psth?.groups || [])].sort((a, b) => {
    const la = lat.get(a.key), lb = lat.get(b.key);
    const na = la == null, nb = lb == null;
    if (na !== nb) return na ? 1 : -1;
    if (!na && la !== lb) return la - lb;
    return peak(b) - peak(a);
  });
}

/** Every stimulus window in seconds, [[on, off], ...]: C1/C2 stimulus.trials, or the single onMs/offMs. */
export function stimulusWindows(stimulus) {
  const list = stimulus?.trials?.length ? stimulus.trials : [{ onMs: stimulus.onMs, offMs: stimulus.offMs }];
  return list.map((t) => [t.onMs / 1000, t.offMs / 1000]);
}
