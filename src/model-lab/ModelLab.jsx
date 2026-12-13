// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Jayson Leach
//
// Model Lab (WP8): the Review workspace for a FLYCNS run. Replaces the EEG toolset when a SIM record
// is open. Renders a verified run bundle (C5 run-bundle/1); every number comes from the bundle's
// files (analysis computed by the Python engine), nothing is recomputed here except per-unit spike
// counts for the raster. Lazy-loaded from App.jsx so the EEG app does not grow.
import { useState, useEffect, useMemo, useRef, useCallback, lazy, Suspense } from "react";
import { parseEDFWindow, parseEDFHeader } from "../edf.js";
import { createSimClock } from "../sim-clock.js";
import { parseSpikesBin, manifestProblems, matchFiles, verifyBuffers, saveBundle, loadBundle, deleteBundle, bundleRecordProblems } from "./bundle.js";
import { c3ManifestProblems, somataFileProblems, somaMappingProblems, saveAssets, loadAssets, deleteAssets } from "./assets.js";
import { windowRange, unitSummaries, orderUnits, groupBreaks, superclassColor, heat, psthRowOrder, stimulusWindows, SORT_MODES } from "./logic.js";

// WP4's 3D connectome lives in ./connectome3d/ (Grok). import.meta.glob matches nothing until those
// files exist, so Model Lab builds and runs without them and picks them up when they land; three.js
// stays in their lazy chunk.
const C3D_LOADER = Object.values(import.meta.glob("./connectome3d/Connectome3D.jsx"))[0];
const SOMATA_LOADER = Object.values(import.meta.glob("./connectome3d/somata.js"))[0];
const Connectome3D = C3D_LOADER ? lazy(C3D_LOADER) : null;
export const HAS_3D = Boolean(C3D_LOADER && SOMATA_LOADER);

const C = {
  bg: "#070707", panel: "#0c0c0c", line: "#1c1c1c", text: "#d4d4d4", quiet: "#777", faint: "#444",
  accent: "#7ec8d9", sim: "#F59E0B", stim: "rgba(245,158,11,0.13)", cursor: "#F59E0B", exc: "#7ec8d9", inh: "#EF4444",
};
const MONO = "'IBM Plex Mono', monospace";
const short = (s, n = 10) => (s ? String(s).slice(0, n) : "—");
const fmtMs = (s) => `${(s * 1000).toFixed(1)} ms`;

// ── data ─────────────────────────────────────────────────────────────────────────────────────
const readJson = (buf) => JSON.parse(new TextDecoder("utf-8").decode(buf));

function useRunBundle(record) {
  const recordFilename = record?.filename || "";
  const [state, setState] = useState({ status: "loading", entry: null, error: null, report: null });
  useEffect(() => {
    let live = true;
    setState({ status: "loading", entry: null, error: null, report: null });
    loadBundle(recordFilename)
      .then((entry) => live && setState({ status: entry ? "ready" : "missing", entry, error: null, report: null }))
      .catch((e) => live && setState({ status: "error", entry: null, error: String(e?.message || e), report: null }));
    return () => { live = false; };
  }, [recordFilename]);

  const attach = useCallback(async (fileList) => {
    const files = Array.from(fileList || []);
    const mf = files.find((f) => f.name.endsWith(".bundle.json"));
    if (!mf) { setState((s) => ({ ...s, status: s.entry ? "ready" : "missing", report: { problems: ["No .bundle.json among the selected files."] } })); return; }
    try {
      const manifest = readJson(await mf.arrayBuffer());
      const problems = manifestProblems(manifest);
      const { byRole, missing } = matchFiles(manifest, files);
      if (problems.length || missing.length) {
        setState((s) => ({ ...s, report: { problems: [...problems, ...missing.map((m) => `missing file: ${m}`)] } }));
        return;
      }
      const buffers = {};
      for (const [role, f] of Object.entries(byRole)) if (role !== "spikes-h5") buffers[role] = await f.arrayBuffer();
      const wrong = bundleRecordProblems(manifest, record, parseEDFHeader(buffers.edf));
      if (wrong.length) { setState((s) => ({ ...s, report: { problems: wrong } })); return; }
      const verified = await verifyBuffers(manifest, buffers);
      const bad = verified.filter((v) => !v.ok);
      if (bad.length) { setState((s) => ({ ...s, report: { problems: bad.map((b) => `${b.path}: ${b.reason}`) } })); return; }
      const entry = { manifest, buffers, verified, attachedAt: new Date().toISOString() };
      await saveBundle(recordFilename, entry);
      setState({ status: "ready", entry, error: null, report: { ok: verified.map((v) => v.path) } });
    } catch (e) {
      setState((s) => ({ ...s, report: { problems: [String(e?.message || e)] } }));
    }
  }, [recordFilename, record]);

  const detach = useCallback(async () => {
    await deleteBundle(recordFilename);
    setState({ status: "missing", entry: null, error: null, report: null });
  }, [recordFilename]);

  return { ...state, attach, detach };
}

function useParsed(entry) {
  return useMemo(() => {
    if (!entry) return null;
    try {
      const b = entry.buffers;
      const sidecar = readJson(b.sidecar);
      const units = readJson(b.units);
      const analysis = b.analysis ? readJson(b.analysis) : null;
      const spikes = parseSpikesBin(b["spikes-bin"]);
      if (spikes.nUnits !== units.length) throw new Error(`spikes.bin has ${spikes.nUnits} units, units.json ${units.length}`);
      const edf = parseEDFWindow(b.edf);
      if (edf.error) throw new Error(`EDF: ${edf.error}`);
      const sim = sidecar.simulation;
      const summary = unitSummaries(spikes, units.length);
      const byBody = new Map(units.map((u) => [u.bodyId, u.unitIndex]));
      return { manifest: entry.manifest, sidecar, sim, units, analysis, spikes, edf, summary, byBody,
        duration: sim.durationSec, stimOn: sim.stimulus.onMs / 1000, stimOff: sim.stimulus.offMs / 1000,
        windows: stimulusWindows(sim.stimulus) };
    } catch (e) {
      return { error: String(e?.message || e) };
    }
  }, [entry]);
}

// ── canvas plumbing ──────────────────────────────────────────────────────────────────────────
function useCanvas(draw, deps) {
  const ref = useRef(null);
  const [size, setSize] = useState({ w: 0, h: 0 });
  useEffect(() => {
    const el = ref.current?.parentElement;
    if (!el) return;
    const ro = new ResizeObserver(() => setSize({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    setSize({ w: el.clientWidth, h: el.clientHeight });
    return () => ro.disconnect();
  }, []);
  useEffect(() => {
    const cv = ref.current;
    if (!cv || !size.w || !size.h) return;
    const dpr = window.devicePixelRatio || 1;
    cv.width = Math.round(size.w * dpr); cv.height = Math.round(size.h * dpr);
    cv.style.width = `${size.w}px`; cv.style.height = `${size.h}px`;
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, size.w, size.h);
    draw(ctx, size.w, size.h);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [size, ...deps]);
  return [ref, size];
}

const PAD_L = 96, PAD_T = 18, PAD_B = 22;

function timeAxis(ctx, w, h, v0, v1) {
  ctx.strokeStyle = C.line; ctx.fillStyle = C.quiet; ctx.font = `10px ${MONO}`; ctx.textAlign = "center";
  const span = v1 - v0, raw = span / 6, mag = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].map((m) => m * mag).find((s) => s >= raw);
  for (let t = Math.ceil(v0 / step) * step; t <= v1 + 1e-12; t += step) {
    const x = PAD_L + ((t - v0) / span) * (w - PAD_L - 8);
    ctx.beginPath(); ctx.moveTo(x, PAD_T); ctx.lineTo(x, h - PAD_B); ctx.stroke();
    ctx.fillText(span < 1 ? `${(t * 1000).toFixed(0)} ms` : `${t.toFixed(2)} s`, x, h - 7);
  }
}
const xOf = (t, v0, v1, w) => PAD_L + ((t - v0) / (v1 - v0)) * (w - PAD_L - 8);
const tOf = (x, v0, v1, w) => v0 + ((x - PAD_L) / (w - PAD_L - 8)) * (v1 - v0);

function shadeStim(ctx, w, h, d, v0, v1) {
  for (const [on, off] of d.windows) shadeOne(ctx, w, h, on, off, v0, v1);
}
function shadeOne(ctx, w, h, on, off, v0, v1) {
  const a = Math.max(v0, on), b = Math.min(v1, off);
  if (b > a) { ctx.fillStyle = C.stim; ctx.fillRect(xOf(a, v0, v1, w), PAD_T, xOf(b, v0, v1, w) - xOf(a, v0, v1, w), h - PAD_T - PAD_B); }
}
function stimLines(ctx, windows, v0, v1, w, y0, y1) {
  ctx.save(); ctx.strokeStyle = C.sim; ctx.setLineDash([3, 3]);
  for (const t of windows.flat()) if (t >= v0 && t <= v1) { const x = xOf(t, v0, v1, w); ctx.beginPath(); ctx.moveTo(x, y0); ctx.lineTo(x, y1); ctx.stroke(); }
  ctx.restore();
}
function drawCursor(ctx, w, h, t, v0, v1) {
  if (t < v0 || t > v1) return;
  const x = xOf(t, v0, v1, w);
  ctx.strokeStyle = C.cursor; ctx.lineWidth = 1.5; ctx.beginPath(); ctx.moveTo(x, PAD_T); ctx.lineTo(x, h - PAD_B); ctx.stroke(); ctx.lineWidth = 1;
}

// ── panels ───────────────────────────────────────────────────────────────────────────────────
function RasterPanel({ d, view, tSec, sortMode, selection, onSelect, onCursor }) {
  const order = useMemo(() => orderUnits(d.units, d.summary, sortMode, d.analysis?.cascade), [d, sortMode]);
  const breaks = useMemo(() => groupBreaks(order, d.units, sortMode, d.analysis?.cascade), [order, d, sortMode]);
  const rowOf = useMemo(() => { const r = new Int32Array(d.units.length).fill(-1); order.forEach((u, i) => { r[u] = i; }); return r; }, [order, d]);
  const [v0, v1] = view;
  const selUnit = selection?.kind === "unit" ? selection.unitIndex : -1;
  const [ref, size] = useCanvas((ctx, w, h) => {
    const rows = order.length || 1, rowH = (h - PAD_T - PAD_B) / rows;
    timeAxis(ctx, w, h, v0, v1); shadeStim(ctx, w, h, d, v0, v1);
    if (selUnit >= 0 && rowOf[selUnit] >= 0) { ctx.fillStyle = "rgba(126,200,217,0.10)"; ctx.fillRect(PAD_L, PAD_T + rowOf[selUnit] * rowH, w - PAD_L - 8, Math.max(1, rowH)); }
    const [i0, i1] = windowRange(d.spikes.t, v0, v1);
    const tickW = Math.max(1, Math.min(2, (w - PAD_L) / 800)), tickH = Math.max(1, rowH * 0.8);
    for (let i = i0; i < i1; i++) {
      const u = d.spikes.unit[i], r = rowOf[u];
      if (r < 0) continue;
      ctx.fillStyle = superclassColor(d.units[u].superclass);
      ctx.fillRect(xOf(d.spikes.t[i], v0, v1, w), PAD_T + r * rowH, tickW, tickH);
    }
    ctx.font = `10px ${MONO}`; ctx.textAlign = "right";
    breaks.forEach((b, k) => {
      const y = PAD_T + b.row * rowH;
      ctx.strokeStyle = C.line; ctx.beginPath(); ctx.moveTo(PAD_L, y); ctx.lineTo(w - 8, y); ctx.stroke();
      const next = breaks[k + 1]?.row ?? rows;
      if ((next - b.row) * rowH >= 11) { ctx.fillStyle = C.quiet; ctx.fillText(String(b.label).slice(0, 13), PAD_L - 6, y + 11); }
    });
    drawCursor(ctx, w, h, tSec, v0, v1);
  }, [d, order, breaks, v0, v1, tSec, selUnit]);
  const pick = (e) => {
    const r = e.currentTarget.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
    const rowH = (size.h - PAD_T - PAD_B) / (order.length || 1), row = Math.floor((y - PAD_T) / rowH);
    if (x >= PAD_L && row >= 0 && row < order.length) { onSelect({ kind: "unit", unitIndex: order[row] }); onCursor(tOf(x, v0, v1, size.w)); }
  };
  return <div style={{ position: "relative", flex: 1, minHeight: 0 }}>
    <canvas ref={ref} onClick={pick} style={{ display: "block", cursor: "crosshair" }} aria-label="Spike raster" />
    {order.length === 0 && <Empty text="No unit fired in this run." />}
  </div>;
}

function PsthPanel({ p, latency, windows, view, tSec, selection, onSelect, onCursor, relative = false }) {
  const rows = useMemo(() => psthRowOrder(p, latency), [p, latency]);
  const [v0, v1] = view;
  const selKey = selection?.kind === "group" ? selection.key : rows[0]?.key;
  const [ref, size] = useCanvas((ctx, w, h) => {
    if (!p) return;
    const heatH = Math.max(40, (h - PAD_T - PAD_B) * 0.68), rowH = heatH / (rows.length || 1);
    const maxR = Math.max(1e-9, ...rows.flatMap((g) => g.rateHz)), lmax = Math.log1p(maxR);
    const bin = p.binMs / 1000, b0 = Math.max(0, Math.floor((v0 - p.tStartMs / 1000) / bin)), b1 = Math.min(p.nBins, Math.ceil((v1 - p.tStartMs / 1000) / bin));
    rows.forEach((g, r) => {
      for (let b = b0; b < b1; b++) {
        const ta = p.tStartMs / 1000 + b * bin, xa = xOf(ta, v0, v1, w), xb = xOf(ta + bin, v0, v1, w);
        ctx.fillStyle = heat(Math.log1p(g.rateHz[b]) / lmax);
        ctx.fillRect(xa, PAD_T + r * rowH, Math.max(1, xb - xa + 0.5), Math.max(1, rowH - (rowH > 4 ? 1 : 0)));
      }
    });
    ctx.font = `10px ${MONO}`; ctx.textAlign = "right";
    rows.forEach((g, r) => { if (rowH >= 10) { ctx.fillStyle = g.key === selKey ? C.accent : C.quiet; ctx.fillText(g.key.slice(0, 13), PAD_L - 6, PAD_T + r * rowH + Math.min(rowH, 12) - 2); } });
    // selected group's rate line under the heatmap
    const g = rows.find((x) => x.key === selKey);
    const top = PAD_T + heatH + 14, bot = h - PAD_B;
    if (g && bot - top > 20) {
      const gm = Math.max(1e-9, ...g.rateHz.slice(b0, b1));
      ctx.strokeStyle = C.line; ctx.strokeRect(PAD_L, top, w - PAD_L - 8, bot - top);
      ctx.strokeStyle = C.accent; ctx.lineWidth = 1.5; ctx.beginPath();
      for (let b = b0; b < b1; b++) {
        const x = xOf(p.tStartMs / 1000 + (b + 0.5) * bin, v0, v1, w), y = bot - (g.rateHz[b] / gm) * (bot - top - 4);
        if (b === b0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.stroke(); ctx.lineWidth = 1;
      ctx.fillStyle = C.quiet; ctx.textAlign = "right"; ctx.fillText(`${g.key}`, PAD_L - 6, top + 11); ctx.fillText(`${gm.toFixed(0)} Hz`, PAD_L - 6, top + 23);
    }
    stimLines(ctx, windows, v0, v1, w, PAD_T, h - PAD_B); timeAxis(ctx, w, h, v0, v1);
    if (!relative) drawCursor(ctx, w, h, tSec, v0, v1);
  }, [p, rows, windows, v0, v1, tSec, selKey, relative]);
  if (!p) return <Empty text="This bundle has no PSTH (analysis.json missing or without a psth section)." />;
  const pick = (e) => {
    const r = e.currentTarget.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
    const heatH = Math.max(40, (size.h - PAD_T - PAD_B) * 0.68), row = Math.floor((y - PAD_T) / (heatH / rows.length));
    if (row >= 0 && row < rows.length) onSelect({ kind: "group", key: rows[row].key });
    if (x >= PAD_L && !relative) onCursor(tOf(x, v0, v1, size.w));
  };
  return <div style={{ position: "relative", flex: 1, minHeight: 0 }}>
    <canvas ref={ref} onClick={pick} style={{ display: "block", cursor: "crosshair" }} aria-label={relative ? "Trial-aligned PSTH heatmap" : "PSTH heatmap"} />
    <div style={{ position: "absolute", right: 12, top: 2, fontSize: 10, color: C.quiet, fontFamily: MONO }}>
      rate per {p.grouping} · {p.binMs} ms bins · colour = log(1 + Hz), max {Math.max(...rows.flatMap((x) => x.rateHz)).toFixed(0)} Hz
    </div>
  </div>;
}

function LatencyPanel({ lat, relative = false, selection, onSelect }) {
  if (!lat) return <Empty text="This bundle has no latency section." />;
  const maxL = Math.max(1, ...lat.groups.map((g) => g.latencyMs ?? 0));
  const r = lat.rule;
  return <div style={{ flex: 1, overflow: "auto", padding: "10px 16px", fontFamily: MONO, fontSize: 11 }}>
    <div style={{ color: C.quiet, marginBottom: 8 }}>
      First response after {relative ? "each trial onset (pooled over trials)" : `stimulus onset (${lat.stimulusOnMs.toFixed(0)} ms)`}: rate &gt; baseline mean + {r.k}·SD for {r.consecutiveBins} × {r.binMs} ms bins; baseline {r.baselineMs[0]}–{r.baselineMs[1]} ms.
    </div>
    {lat.groups.map((g) => {
      const sel = selection?.kind === "group" && selection.key === g.key;
      return <div key={g.key} onClick={() => onSelect({ kind: "group", key: g.key })}
        style={{ display: "grid", gridTemplateColumns: "120px 1fr 90px 80px", alignItems: "center", gap: 8, padding: "2px 4px", cursor: "pointer", background: sel ? "#10232a" : "transparent" }}>
        <span style={{ color: sel ? C.accent : C.text, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{g.key}</span>
        <span style={{ height: 8, background: "#141414", position: "relative" }}>
          {g.latencyMs != null && <span style={{ position: "absolute", left: 0, top: 0, bottom: 0, width: `${(g.latencyMs / maxL) * 100}%`, minWidth: 2, background: C.accent }} />}
        </span>
        <span style={{ color: g.latencyMs == null ? C.faint : C.text, textAlign: "right" }}>{g.latencyMs == null ? "no response" : `${g.latencyMs.toFixed(1)} ms`}</span>
        <span style={{ color: C.quiet, textAlign: "right" }}>{g.peakRateHz.toFixed(0)} Hz pk</span>
      </div>;
    })}
  </div>;
}

function TrialsPanel({ d, selection, onSelect }) {
  const tr = d.analysis?.trials;
  if (!tr) return <Empty text="This run has a single stimulus window; trial alignment needs 2 or more trials." />;
  const view = [-tr.preMs / 1000, tr.postMs / 1000];
  const width = (d.windows[0][1] - d.windows[0][0]);              // first trial's stimulus length, onset-relative
  return <div style={{ flex: 1, display: "flex", flexDirection: "column", minHeight: 0 }}>
    <div style={{ fontSize: 10, color: C.quiet, padding: "6px 16px", fontFamily: MONO }}>
      {tr.nTrials} trials pooled · window {(-tr.preMs).toFixed(0)} to +{tr.postMs.toFixed(0)} ms around each onset · time 0 = onset
    </div>
    <div style={{ flex: 3, display: "flex", minHeight: 0, position: "relative" }}>
      <PsthPanel p={tr.psth} latency={tr.latency} windows={[[0, width]]} view={view} tSec={0} selection={selection} onSelect={onSelect} onCursor={() => {}} relative />
    </div>
    <div style={{ flex: 2, display: "flex", minHeight: 0, borderTop: `1px solid ${C.line}` }}>
      <LatencyPanel lat={tr.latency} relative selection={selection} onSelect={onSelect} />
    </div>
  </div>;
}

function useConnectomeAssets() {
  const [state, setState] = useState({ status: "loading", entry: null, problems: null });
  useEffect(() => {
    let live = true;
    loadAssets().then((entry) => live && setState({ status: entry ? "ready" : "missing", entry, problems: null }))
      .catch((e) => live && setState({ status: "missing", entry: null, problems: [String(e?.message || e)] }));
    return () => { live = false; };
  }, []);
  const attach = useCallback(async (fileList) => {
    const files = Array.from(fileList || []);
    const mf = files.find((f) => f.name.endsWith(".json")), sb = files.find((f) => f.name === "somata.bin");
    const fail = (problems) => setState((s) => ({ ...s, problems }));
    if (!mf || !sb) return fail(["Select both c3-manifest.json and somata.bin from the fly-assets cache folder."]);
    try {
      const manifest = JSON.parse(new TextDecoder().decode(await mf.arrayBuffer()));
      const mp = c3ManifestProblems(manifest);
      if (mp.length) return fail(mp);
      const somata = await sb.arrayBuffer();
      const fp = await somataFileProblems(manifest, somata);
      if (fp.length) return fail(fp);
      const entry = { manifest, somata, attachedAt: new Date().toISOString() };
      await saveAssets(entry);
      setState({ status: "ready", entry, problems: null });
    } catch (e) { fail([String(e?.message || e)]); }
  }, []);
  const detach = useCallback(async () => { await deleteAssets(); setState({ status: "missing", entry: null, problems: null }); }, []);
  return { ...state, attach, detach };
}

function ConnectomePanel({ d, clock, tSec, selection, onSelect }) {
  const assets = useConnectomeAssets();
  const [parsed, setParsed] = useState({ somata: null, problems: null, noSoma: 0 });
  useEffect(() => {
    let live = true;
    setParsed({ somata: null, problems: null, noSoma: 0 });
    if (assets.status !== "ready") return undefined;
    SOMATA_LOADER().then((mod) => {
      const somata = mod.parseSomataBin(assets.entry.somata, assets.entry.manifest);
      const { problems, noSoma } = somaMappingProblems(d.units, somata.bodyId);
      if (live) setParsed({ somata: problems.length ? null : somata, problems: problems.length ? problems : null, noSoma });
    }).catch((e) => live && setParsed({ somata: null, problems: [String(e?.message || e)], noSoma: 0 }));
    return () => { live = false; };
  }, [assets.status, assets.entry, d]);
  const picker = (label) => <label style={{ ...btn, display: "inline-block", padding: "4px 10px" }}>
    {label}<input type="file" multiple accept=".json,.bin" style={{ display: "none" }} onChange={(e) => assets.attach(e.target.files)} />
  </label>;
  if (assets.status === "loading") return <Empty text="Loading connectome assets…" />;
  if (assets.status === "missing") return <div style={{ flex: 1, display: "flex", alignItems: "center", justifyContent: "center", fontFamily: MONO }}>
    <div style={{ maxWidth: 560, fontSize: 12, lineHeight: 1.6, color: C.text }}>
      <div style={{ color: C.accent, fontWeight: 700, marginBottom: 8 }}>3D CONNECTOME · assets needed once</div>
      <div style={{ color: C.quiet, marginBottom: 12 }}>Select <code style={{ color: C.text }}>c3-manifest.json</code> and <code style={{ color: C.text }}>somata.bin</code> from the
        fly-assets cache folder (built by <code style={{ color: C.text }}>python -m fly_assets build</code>). They are checked against the manifest's size and SHA-256 and
        kept for every run on this computer.</div>
      {picker("Select connectome assets…")}
      {assets.problems && <ul style={{ color: C.inh, marginTop: 12, paddingLeft: 18 }}>{assets.problems.map((p) => <li key={p}>{p}</li>)}</ul>}
    </div>
  </div>;
  const m = assets.entry.manifest;
  return <div style={{ flex: 1, display: "flex", flexDirection: "column", minHeight: 0 }}>
    <div style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 10, color: C.quiet, padding: "6px 16px", fontFamily: MONO }}>
      <span>assets {m.assetsManifestDigest.slice(0, 10)} · built {String(m.builtAt).slice(0, 10)}{parsed.noSoma ? ` · ${parsed.noSoma} recorded unit(s) have no soma position` : ""}</span>
      <span style={{ flex: 1 }} />{picker("Replace assets…")}<button style={{ ...btn, color: C.quiet }} onClick={assets.detach}>Detach</button>
    </div>
    <div style={{ flex: 1, position: "relative", minHeight: 0 }}>
      {parsed.problems && <div role="alert" style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center", padding: 24, textAlign: "center", color: C.inh, fontFamily: MONO, fontSize: 11 }}>
        Not drawn: {parsed.problems.join(" · ")}. Replace the assets with the fly-assets cache this run was made with.</div>}
      {!parsed.problems && !parsed.somata && <Empty text="Reading somata…" />}
      {parsed.somata && <Suspense fallback={<Empty text="Loading 3D view…" />}>
        <Connectome3D somata={parsed.somata} units={d.units} spikes={d.spikes} windows={d.windows} clock={clock}
          tSec={tSec} selection={selection} onSelect={onSelect} />
      </Suspense>}
    </div>
  </div>;
}

function CascadePanel({ d, selection, onSelect }) {
  const c = d.analysis?.cascade;
  const layout = useMemo(() => {
    if (!c) return null;
    const PER_COL = 40, cols = [];
    for (const n of c.nodes) (cols[n.hop] ||= []).push(n);
    cols.forEach((col) => col.sort((a, b) => (a.firstSpikeMs ?? Infinity) - (b.firstSpikeMs ?? Infinity)));
    const shownCols = cols.map((col) => col.slice(0, PER_COL));
    const pos = new Map();
    const W = Math.max(640, 140 * cols.length), H = 26 + 16 * Math.max(1, ...shownCols.map((x) => x.length));
    shownCols.forEach((col, h) => col.forEach((n, i) => pos.set(n.bodyId, { x: 70 + h * ((W - 140) / Math.max(1, cols.length - 1)), y: 30 + i * 16 })));
    const edges = c.edges.filter((e) => pos.has(e.pre) && pos.has(e.post)).slice(0, 1500);
    const maxSyn = Math.max(1, ...edges.map((e) => e.synapses));
    return { cols, shownCols, pos, edges, maxSyn, W, H, PER_COL };
  }, [c]);
  if (!c) return <Empty text="This bundle has no cascade (the engine needs the edge table at export)." />;
  const selBody = selection?.kind === "unit" ? d.units[selection.unitIndex]?.bodyId : null;
  const { cols, shownCols, pos, edges, maxSyn, W, H, PER_COL } = layout;
  return <div style={{ flex: 1, overflow: "auto", fontFamily: MONO }}>
    <div style={{ fontSize: 10, color: C.quiet, padding: "6px 16px" }}>
      {c.nodes.length} active cells reachable from {c.stimulated.length} stimulated · {c.edges.length} hop-to-hop edges{c.truncated ? " · truncated by engine caps" : ""} · width = synapses · <span style={{ color: C.exc }}>excitatory</span> / <span style={{ color: C.inh }}>inhibitory</span>
    </div>
    <svg width={W} height={H + 20} role="img" aria-label="Activity cascade by hop">
      {cols.map((col, h) => <text key={h} x={pos.get(shownCols[h][0]?.bodyId)?.x ?? 0} y={16} fill={C.quiet} fontSize="10" textAnchor="middle">hop {h} · {col.length}{col.length > PER_COL ? ` (${PER_COL} shown)` : ""}</text>)}
      {edges.map((e, i) => { const a = pos.get(e.pre), b = pos.get(e.post); return <line key={i} x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke={e.sign > 0 ? C.exc : C.inh} strokeOpacity="0.35" strokeWidth={0.5 + 2.5 * (e.synapses / maxSyn)} />; })}
      {[...pos.entries()].map(([body, p]) => {
        const ui = d.byBody.get(body), u = ui != null ? d.units[ui] : null;
        return <g key={body} onClick={() => ui != null && onSelect({ kind: "unit", unitIndex: ui })} style={{ cursor: ui != null ? "pointer" : "default" }}>
          <circle cx={p.x} cy={p.y} r={body === selBody ? 6 : 4} fill={superclassColor(u?.superclass)} stroke={body === selBody ? "#fff" : "none"} />
          <text x={p.x + 8} y={p.y + 3} fill={C.quiet} fontSize="9">{u?.type || body}</text>
        </g>;
      })}
    </svg>
  </div>;
}

function ElectrodesPanel({ d, view, tSec, onCursor }) {
  const { edf } = d;
  const labels = edf.channelLabels || [];
  const fs = edf.sampleRate || 1000;
  const [v0, v1] = view;
  const peak = useMemo(() => Math.max(1e-9, ...edf.channelData.map((ch) => { let m = 0; for (let i = 0; i < ch.length; i++) m = Math.max(m, Math.abs(ch[i])); return m; })), [edf]);
  const [ref, size] = useCanvas((ctx, w, h) => {
    const n = edf.channelData.length || 1, laneH = (h - PAD_T - PAD_B) / n;
    timeAxis(ctx, w, h, v0, v1); shadeStim(ctx, w, h, d, v0, v1);
    ctx.font = `10px ${MONO}`; ctx.textAlign = "right";
    edf.channelData.forEach((ch, k) => {
      const mid = PAD_T + (k + 0.5) * laneH, i0 = Math.max(0, Math.floor(v0 * fs)), i1 = Math.min(ch.length, Math.ceil(v1 * fs));
      ctx.fillStyle = C.quiet; ctx.fillText(String(labels[k]).slice(0, 13), PAD_L - 6, mid + 3);
      ctx.strokeStyle = C.accent; ctx.beginPath();
      const stride = Math.max(1, Math.floor((i1 - i0) / (w * 2)));
      for (let i = i0; i < i1; i += stride) {
        const x = xOf(i / fs, v0, v1, w), y = mid - (ch[i] / peak) * laneH * 0.45;
        if (i === i0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.stroke();
    });
    drawCursor(ctx, w, h, tSec, v0, v1);
  }, [edf, v0, v1, tSec, peak]);
  return <div style={{ position: "relative", flex: 1, minHeight: 0 }}>
    <canvas ref={ref} onClick={(e) => { const r = e.currentTarget.getBoundingClientRect(); onCursor(tOf(e.clientX - r.left, v0, v1, size.w)); }} style={{ display: "block", cursor: "crosshair" }} aria-label="Virtual electrode traces" />
    <div style={{ position: "absolute", right: 12, top: 2, fontSize: 10, color: C.quiet, fontFamily: MONO }}>one shared scale, peak {peak.toFixed(0)} a.u. · unfiltered · proxy, not an LFP</div>
  </div>;
}

function Inspector({ d, selection }) {
  if (!selection) return <div style={{ color: C.quiet }}>Click a row, cell or neuropil to inspect it.</div>;
  if (selection.kind === "unit") {
    const u = d.units[selection.unitIndex], n = d.summary.count[u.unitIndex], f = d.summary.first[u.unitIndex];
    const node = d.analysis?.cascade?.nodes.find((x) => x.bodyId === u.bodyId);
    const ins = (d.analysis?.cascade?.edges || []).filter((e) => e.post === u.bodyId), outs = (d.analysis?.cascade?.edges || []).filter((e) => e.pre === u.bodyId);
    return <dl style={dl}>
      <Row k="bodyId" v={String(u.bodyId)} /><Row k="type" v={u.type || "—"} /><Row k="superclass" v={u.superclass || "—"} c={superclassColor(u.superclass)} />
      <Row k="side" v={u.side || "—"} /><Row k="neuropil" v={u.primaryRoi || "—"} /><Row k="stimulated" v={u.stimulated ? "yes" : "no"} />
      <Row k="spikes" v={String(n)} /><Row k="first spike" v={f == null ? "—" : fmtMs(f)} /><Row k="hop" v={node ? String(node.hop) : "—"} />
      <Row k="cascade in/out" v={`${ins.length} / ${outs.length}`} />
    </dl>;
  }
  const g = d.analysis?.psth?.groups.find((x) => x.key === selection.key), l = d.analysis?.latency?.groups.find((x) => x.key === selection.key);
  return <dl style={dl}>
    <Row k={d.analysis?.psth?.grouping || "group"} v={selection.key} /><Row k="units" v={g ? String(g.nUnits) : "—"} />
    <Row k="latency" v={l?.latencyMs == null ? "no response" : `${l.latencyMs.toFixed(1)} ms`} /><Row k="peak rate" v={l ? `${l.peakRateHz.toFixed(0)} Hz` : "—"} />
  </dl>;
}
const dl = { display: "grid", gridTemplateColumns: "92px 1fr", rowGap: 4, margin: 0 };
const Row = ({ k, v, c }) => <><dt style={{ color: C.quiet }}>{k}</dt><dd style={{ margin: 0, color: c || C.text, wordBreak: "break-all" }}>{v}</dd></>;
const Empty = ({ text }) => <div style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center", color: C.quiet, fontFamily: MONO, fontSize: 11, padding: 24, textAlign: "center" }}>{text}</div>;

function Timeline({ d, tSec, view, playing, rate, onCursor, onTogglePlay, onRate, onView }) {
  const [ref, size] = useCanvas((ctx, w, h) => {
    const x = (t) => 8 + (t / d.duration) * (w - 16);
    ctx.fillStyle = "#0f0f0f"; ctx.fillRect(8, 8, w - 16, h - 16);
    ctx.fillStyle = "rgba(245,158,11,0.25)";
    for (const [on, off] of d.windows) ctx.fillRect(x(on), 8, Math.max(1, x(off) - x(on)), h - 16);
    ctx.strokeStyle = C.accent; ctx.strokeRect(x(view[0]), 9, x(view[1]) - x(view[0]), h - 18);
    ctx.strokeStyle = C.cursor; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(x(tSec), 4); ctx.lineTo(x(tSec), h - 4); ctx.stroke(); ctx.lineWidth = 1;
  }, [d, tSec, view]);
  const presets = [["Full run", [0, d.duration]], ["Stimulus", [Math.max(0, d.stimOn - 0.05), Math.min(d.duration, d.windows[d.windows.length - 1][1] + 0.05)]],
    ["Onset ±50 ms", [Math.max(0, d.stimOn - 0.05), Math.min(d.duration, d.stimOn + 0.05)]], ["Cursor ±50", [Math.max(0, tSec - 0.05), Math.min(d.duration, tSec + 0.05)]]];
  return <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "6px 12px", borderTop: `1px solid ${C.line}`, fontFamily: MONO, fontSize: 10, color: C.quiet, flexShrink: 0 }}>
    <button onClick={onTogglePlay} style={btn} aria-label={playing ? "Pause" : "Play"}>{playing ? "❚❚" : "▶"}</button>
    <select value={rate} onChange={(e) => onRate(Number(e.target.value))} style={sel} aria-label="Playback rate">{[0.01, 0.05, 0.1, 0.25, 1].map((r) => <option key={r} value={r}>{r}×</option>)}</select>
    <span style={{ color: C.cursor, minWidth: 80 }}>{fmtMs(tSec)}</span>
    <div style={{ position: "relative", flex: 1, height: 32 }}>
      <canvas ref={ref} onClick={(e) => { const r = e.currentTarget.getBoundingClientRect(); onCursor(Math.max(0, Math.min(d.duration, ((e.clientX - r.left - 8) / (size.w - 16)) * d.duration))); }} style={{ display: "block", cursor: "pointer" }} aria-label="Run timeline" />
    </div>
    {d.windows.length > 1 && <TrialStepper d={d} tSec={tSec} onCursor={onCursor} onView={onView} />}
    <span>view</span>
    {presets.map(([label, v]) => <button key={label} onClick={() => onView(v)} style={btn}>{label}</button>)}
  </div>;
}
function TrialStepper({ d, tSec, onCursor, onView }) {
  const n = d.windows.length;
  const cur = Math.max(0, d.windows.findIndex(([on, off], i) => tSec < (d.windows[i + 1]?.[0] ?? Infinity)));
  const go = (k) => {
    const i = Math.max(0, Math.min(n - 1, k)), [on] = d.windows[i];
    const span = Math.min(...d.windows.slice(1).map(([o], j) => o - d.windows[j][0]));
    onCursor(on); onView([Math.max(0, on - span * 0.3), Math.min(d.duration, on + span * 0.7)]);
  };
  return <span style={{ display: "flex", alignItems: "center", gap: 4 }} aria-label="Trial stepper">
    <button style={btn} onClick={() => go(cur - 1)} aria-label="Previous trial">◀</button>
    <span style={{ minWidth: 64, textAlign: "center" }}>trial {cur + 1}/{n}</span>
    <button style={btn} onClick={() => go(cur + 1)} aria-label="Next trial">▶</button>
  </span>;
}
const btn = { background: "#111", border: `1px solid #222`, color: "#7ec8d9", fontSize: 10, padding: "3px 8px", cursor: "pointer", fontFamily: MONO };
const sel = { background: "#111", border: "1px solid #222", color: "#7ec8d9", fontSize: 10, padding: "2px 4px", fontFamily: MONO };

function AttachView({ record, report, onFiles }) {
  return <div style={{ flex: 1, display: "flex", alignItems: "center", justifyContent: "center", fontFamily: MONO }}>
    <div style={{ maxWidth: 560, color: C.text, fontSize: 12, lineHeight: 1.6 }}>
      <div style={{ color: C.sim, fontWeight: 700, marginBottom: 8 }}>MODEL LAB · run files needed</div>
      <div style={{ color: C.quiet, marginBottom: 12 }}>
        {record?.filename} is a simulated recording. To analyse it, select every file from its run folder:
        <code style={{ color: C.text }}> .bundle.json</code>, <code style={{ color: C.text }}>.edf</code>, <code style={{ color: C.text }}>.spikes.bin</code>,
        <code style={{ color: C.text }}> .units.json</code>, <code style={{ color: C.text }}>.sim.json</code> and, if present, <code style={{ color: C.text }}>.analysis.json</code>.
        Each file is checked against the SHA-256 in bundle.json before anything is kept.
      </div>
      <label style={{ ...btn, display: "inline-block", padding: "6px 12px" }}>
        Select run files…
        <input type="file" multiple accept=".json,.bin,.edf,.h5" style={{ display: "none" }} onChange={(e) => onFiles(e.target.files)} />
      </label>
      {report?.problems && <ul style={{ color: C.inh, marginTop: 12, paddingLeft: 18 }}>{report.problems.map((p) => <li key={p}>{p}</li>)}</ul>}
    </div>
  </div>;
}

// ── shell ────────────────────────────────────────────────────────────────────────────────────
const TABS = [["raster", "Raster"], ["psth", "PSTH"], ["latency", "Latency"], ["trials", "Trials"], ["cascade", "Cascade"], ["electrodes", "Electrodes"], ["3d", "3D"]];

export default function ModelLab({ record, onOpenEegView }) {
  const bundle = useRunBundle(record);
  const d = useParsed(bundle.entry);
  const clock = useMemo(() => createSimClock(), []);
  const [tab, setTab] = useState("raster");
  const [sortMode, setSortMode] = useState("hop");
  const [selection, setSelection] = useState(null);
  const [tSec, setTSec] = useState(0);
  const [view, setView] = useState([0, 1]);
  const [playing, setPlaying] = useState(false);
  const [rate, setRate] = useState(0.05);

  useEffect(() => { if (d && !d.error) { setView([0, d.duration]); setTSec(d.stimOn); setSelection(null); } }, [d]);
  const setCursor = useCallback((t) => { setTSec(t); clock.publish("trace", { tSec: Math.max(0, t), playing: false }); }, [clock]);
  useEffect(() => clock.subscribe("trace", (m) => setTSec(m.tSec)), [clock]);
  useEffect(() => {
    if (!playing || !d || d.error) return;
    let raf, last = performance.now();
    const step = (now) => {
      const dt = (now - last) / 1000; last = now;
      setTSec((t) => { const nt = t + dt * rate; if (nt >= d.duration) { setPlaying(false); return d.duration; } return nt; });
      raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [playing, rate, d]);

  if (bundle.status === "loading") return <div style={{ flex: 1, color: C.quiet, padding: 24, fontFamily: MONO }}>Loading run…</div>;
  if (bundle.status === "error") return <div style={{ flex: 1, color: C.inh, padding: 24, fontFamily: MONO }}>Model Lab storage error: {bundle.error}</div>;
  if (bundle.status === "missing") return <AttachView record={record} report={bundle.report} onFiles={bundle.attach} />;
  if (!d || d.error) return <div style={{ flex: 1, padding: 24, fontFamily: MONO, color: C.inh }}>
    This run bundle could not be read: {d?.error}. <button style={btn} onClick={bundle.detach}>Detach it</button>
  </div>;

  const sim = d.sim, m = d.manifest;
  const tabs = TABS.filter(([k]) => (k !== "cascade" || d.analysis?.cascade) && (k !== "trials" || d.analysis?.trials) && (k !== "3d" || HAS_3D));
  return <div style={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0, background: C.bg, color: C.text, fontFamily: MONO }} data-model-lab>
    <div style={{ display: "flex", flex: 1, minHeight: 0 }}>
      {/* left rail: the run */}
      <aside style={{ width: 230, borderRight: `1px solid ${C.line}`, padding: "10px 12px", overflow: "auto", fontSize: 10.5, flexShrink: 0 }}>
        <div style={{ color: C.sim, fontWeight: 700, letterSpacing: "0.05em", marginBottom: 6 }}>RUN</div>
        <div style={{ color: C.text, wordBreak: "break-all", marginBottom: 8 }}>{m.name}</div>
        <dl style={dl}>
          <Row k="protocol" v={sim.protocol} /><Row k="stimulus" v={`${(sim.stimulus.types || []).join(", ") || `${(sim.stimulus.bodyIds || []).length} cells`} @ ${sim.stimulus.rateHz} Hz`} />
          <Row k="window" v={d.windows.length > 1 ? `${d.windows.length} trials, first ${sim.stimulus.onMs}–${sim.stimulus.offMs} ms` : `${sim.stimulus.onMs}–${sim.stimulus.offMs} ms`} />
          {sim.stimulus.schedule && <Row k="schedule" v={sim.stimulus.schedule.source} />}<Row k="silenced" v={sim.silence ? [...(sim.silence.types || []), ...(sim.silence.bodyIds || [])].join(", ") || "—" : "—"} />
          <Row k="duration" v={`${d.duration} s`} /><Row k="seed · dt" v={`${sim.seed} · ${sim.dtMs} ms`} />
          <Row k="units" v={`${d.units.length.toLocaleString()} recorded (${sim.recordedUnits?.mode})`} /><Row k="spikes" v={d.spikes.count.toLocaleString()} />
          <Row k="FLYCNS" v={short(sim.flycnsSha, 7)} /><Row k="model" v={short(sim.modelHash, 10)} /><Row k="dataset" v={sim.dataset} />
        </dl>
        <div style={{ color: C.quiet, margin: "10px 0 4px" }}>files (sha256 verified)</div>
        {bundle.entry.verified.map((v) => <div key={v.path} style={{ color: v.ok ? "#22c55e" : C.inh, wordBreak: "break-all" }}>{v.ok ? "✓" : "✗"} {v.role}</div>)}
        <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 12 }}>
          <button style={btn} onClick={onOpenEegView}>Open traces in EEG Review</button>
          <label style={{ ...btn, textAlign: "center" }}>Replace run files…<input type="file" multiple accept=".json,.bin,.edf,.h5" style={{ display: "none" }} onChange={(e) => bundle.attach(e.target.files)} /></label>
          <button style={{ ...btn, color: C.quiet }} onClick={bundle.detach}>Detach run files</button>
        </div>
        {bundle.report?.problems && <ul style={{ color: C.inh, paddingLeft: 14 }}>{bundle.report.problems.map((p) => <li key={p}>{p}</li>)}</ul>}
        <div style={{ color: C.faint, marginTop: 12, lineHeight: 1.5 }}>{sim.licenses?.connectome}</div>
      </aside>

      {/* stage */}
      <main style={{ flex: 1, display: "flex", flexDirection: "column", minWidth: 0 }}>
        <div role="tablist" style={{ display: "flex", alignItems: "center", gap: 2, borderBottom: `1px solid ${C.line}`, padding: "0 10px", flexShrink: 0 }}>
          {tabs.map(([k, label]) => <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}
            style={{ background: "transparent", border: "none", borderBottom: `2px solid ${tab === k ? C.accent : "transparent"}`, color: tab === k ? C.accent : C.quiet, padding: "7px 10px", fontSize: 11, cursor: "pointer", fontFamily: MONO }}>{label}</button>)}
          <span style={{ flex: 1 }} />
          {tab === "raster" && <label style={{ fontSize: 10, color: C.quiet }}>sort&nbsp;
            <select value={sortMode} onChange={(e) => setSortMode(e.target.value)} style={sel}>{SORT_MODES.map((s) => <option key={s} value={s}>{s}</option>)}</select></label>}
        </div>
        <div style={{ flex: 1, display: "flex", flexDirection: "column", minHeight: 0, position: "relative" }}>
          {tab === "raster" && <RasterPanel d={d} view={view} tSec={tSec} sortMode={sortMode} selection={selection} onSelect={setSelection} onCursor={setCursor} />}
          {tab === "psth" && (d.analysis?.psth
            ? <PsthPanel p={d.analysis.psth} latency={d.analysis.latency} windows={d.windows} view={view} tSec={tSec} selection={selection} onSelect={setSelection} onCursor={setCursor} />
            : <Empty text="This bundle has no PSTH (analysis.json missing or without a psth section)." />)}
          {tab === "latency" && (d.analysis?.latency
            ? <LatencyPanel lat={d.analysis.latency} selection={selection} onSelect={setSelection} />
            : <Empty text="This bundle has no latency section." />)}
          {tab === "trials" && <TrialsPanel d={d} selection={selection} onSelect={setSelection} />}
          {tab === "3d" && HAS_3D && <ConnectomePanel d={d} clock={clock} tSec={tSec} selection={selection} onSelect={setSelection} />}
          {tab === "cascade" && <CascadePanel d={d} selection={selection} onSelect={setSelection} />}
          {tab === "electrodes" && <ElectrodesPanel d={d} view={view} tSec={tSec} onCursor={setCursor} />}
        </div>
      </main>

      {/* right rail: inspector + checks */}
      <aside style={{ width: 240, borderLeft: `1px solid ${C.line}`, padding: "10px 12px", overflow: "auto", fontSize: 10.5, flexShrink: 0 }}>
        <div style={{ color: C.accent, fontWeight: 700, letterSpacing: "0.05em", marginBottom: 8 }}>INSPECTOR</div>
        <Inspector d={d} selection={selection} />
        <div style={{ color: C.accent, fontWeight: 700, letterSpacing: "0.05em", margin: "18px 0 6px" }}>CHECK SCOREBOARD</div>
        <div style={{ color: C.quiet, lineHeight: 1.5 }}>FLYCNS's pre-registered checks (model vs published, pass/fail, citation) appear here once checks.json is available (WP9).</div>
      </aside>
    </div>
    <Timeline d={d} tSec={tSec} view={view} playing={playing} rate={rate} onCursor={setCursor} onTogglePlay={() => setPlaying((p) => !p)} onRate={setRate} onView={setView} />
  </div>;
}
