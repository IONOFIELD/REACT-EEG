// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Jayson Leach
// Contract checks (M0), JS side. Same cases as contracts/tests/test_contracts.py, run with Ajv so
// the browser-side consumers (sim-client, sim-clock, connectome3d) and the Python services agree on
// one set of schemas. These are JSON shape checks only: no signal data, real or synthetic.
import { describe, it, expect } from "vitest";
import { readFileSync, readdirSync } from "node:fs";
import Ajv2020 from "ajv/dist/2020.js";

const root = new URL("../contracts/", import.meta.url);
const readJson = (rel) => JSON.parse(readFileSync(new URL(rel, root), "utf8"));
const schemaFiles = readdirSync(new URL("schemas/", root)).filter((f) => f.endsWith(".json"));
const index = readJson("examples/index.json");

function compile(schemaFile, def) {
  const ajv = new Ajv2020({ strict: true, allErrors: true });
  const schema = readJson(`schemas/${schemaFile}`);
  ajv.addSchema(schema, schemaFile);
  return def ? ajv.getSchema(`${schemaFile}#/$defs/${def}`) : ajv.getSchema(schemaFile);
}

describe("contracts: schemas compile in strict mode", () => {
  for (const f of schemaFiles) it(f, () => expect(compile(f)).toBeTypeOf("function"));
});

describe("contracts: every example validates", () => {
  it("index lists every example on disk", () => {
    const onDisk = readdirSync(new URL("examples/", root)).filter((f) => f.endsWith(".json") && f !== "index.json");
    expect(new Set(index.map((e) => e.example))).toEqual(new Set(onDisk));
  });
  for (const e of index) {
    it(e.example, () => {
      const v = compile(e.schema, e.def);
      const ok = v(readJson(`examples/${e.example}`));
      expect(v.errors ?? []).toEqual([]);
      expect(ok).toBe(true);
    });
  }
});

const BAD = [
  ["c1-sim.schema.json", "jobRequest", "c1-job-request.json", (d) => { d.schemaVersion = "sim-job/2"; }, "unknown version"],
  ["c1-sim.schema.json", "jobRequest", "c1-job-request.json", (d) => { delete d.stimulus; }, "custom without stimulus"],
  ["c1-sim.schema.json", "jobRequest", "c1-job-request.json", (d) => { d.dtMs = 0.2; }, "dt FLYCNS never ran"],
  ["c1-sim.schema.json", "jobRequest", "c1-job-request.json", (d) => { delete d.stimulus.types; }, "stimulus selects nothing"],
  ["c1-sim.schema.json", "jobRequest", "c1-job-request.json", (d) => { delete d.record.roi; }, "roi mode without rois"],
  ["c1-sim.schema.json", "jobStatus", "c1-job-status.json", (d) => { d.progress = 1.5; }, "progress > 1"],
  ["c1-sim.schema.json", "units", "c1-units.json", (d) => { delete d[0].somaIndex; }, "unit without somaIndex"],
  ["c1-sim.schema.json", "embedRequest", "c1ml-embed-request.json", (d) => { d.windowSec = 10; }, "UBM windows are 8 s"],
  ["c2-sim-sidecar.schema.json", null, "c2-sim-sidecar.json", (d) => { d.simulation.kind = "RECORDED"; }, "not marked SIMULATED"],
  ["c2-sim-sidecar.schema.json", null, "c2-sim-sidecar.json", (d) => { delete d.simulation.notice; }, "no proxy notice"],
  ["c2-sim-sidecar.schema.json", null, "c2-sim-sidecar.json", (d) => { d.simulation.channels[0].label = "GNG"; }, "label without ROI prefix"],
  ["c2-sim-sidecar.schema.json", null, "c2-sim-sidecar.json", (d) => { d.simulation.channels[0].label = "ROI ABCDEFGHIJKLM"; }, "label over 16 chars"],
  ["c3-assets.schema.json", "manifest", "c3-manifest.json", (d) => { d.transform.scale = 0.004; }, "wrong voxel size"],
  ["c3-assets.schema.json", "manifest", "c3-manifest.json", (d) => { d.somata.blocks[1].dtype = "float64"; }, "dtype not allowed"],
  ["c3-assets.schema.json", "manifest", "c3-manifest.json", (d) => { d.schemaVersion = "assets/1"; }, "old assets/1 version"],
  ["c3-assets.schema.json", "manifest", "c3-manifest.json", (d) => { d.dataManifestDigest = d.assetsManifestDigest; delete d.assetsManifestDigest; }, "old digest name"],
  ["c3-assets.schema.json", "manifest", "c3-manifest.json", (d) => { d.transform.axes = "+x+y+z"; }, "other axis order"],
  ["c3-assets.schema.json", "manifest", "c3-manifest.json", (d) => { delete d.transform.check; }, "transform without check point"],
  ["c3-assets.schema.json", "synapses", "c3-synapses.json", (d) => { d.schemaVersion = "assets/1"; }, "synapses at assets/1"],
  ["c4-sim-clock.schema.json", null, "c4-clock.json", (d) => { d.source = "both"; }, "unknown source"],
  ["c4-sim-clock.schema.json", null, "c4-clock.json", (d) => { delete d.seq; }, "no seq"],
  ["c1-sim.schema.json", "jobRequest", "c1-job-request-loom.json", (d) => { d.stimulus.trials.push({ onMs: 1 }); }, "trial without offMs"],
  ["c1-sim.schema.json", "jobRequest", "c1-job-request-loom.json", (d) => { d.stimulus.trials = []; }, "empty trials"],
  ["c1-sim.schema.json", "jobRequest", "c1-job-request-loom.json", (d) => { delete d.stimulus.schedule.source; }, "schedule without source"],
  ["c1-sim.schema.json", "jobStatus", "c1-job-status.json", (d) => { d.provenance.modelHash = "abc"; }, "short model hash"],
  ["c1-sim.schema.json", "exportRequest", "c1-export-request.json", (d) => { delete d.reactVersions; }, "export without versions"],
  ["c1-sim.schema.json", "exportRequest", "c1-export-request.json", (d) => { d.roiSynapses[0].pre = -1; }, "negative synapse count"],
  ["c1-sim.schema.json", "exportRequest", "c1-export-request.json", (d) => { d.roiSynapses = []; }, "empty roiSynapses"],
];

describe("contracts: known-bad payloads are rejected", () => {
  for (const [schema, def, ex, mutate, why] of BAD) {
    it(why, () => {
      const d = structuredClone(readJson(`examples/${ex}`));
      mutate(d);
      expect(compile(schema, def)(d)).toBe(false);
    });
  }
});

// ── C3 arithmetic JSON Schema cannot express (same rules as contracts/tests/test_contracts.py) ──
const DTYPE_BYTES = { float32: 4, uint8: 1, uint16: 2, uint32: 4, uint64: 8, int32: 4 };
const AXIS = { x: 0, y: 1, z: 2 };
const WANT = { xyz: ["float32", 3], bodyId: ["uint64", 1], superclassIdx: ["uint8", 1] };

function somataProblems(manifest) {
  const som = manifest.somata, out = [];
  const spans = som.blocks.map((b) => {
    const size = DTYPE_BYTES[b.dtype];
    if (b.offset % size) out.push(`${b.name} offset ${b.offset} not aligned to ${size}`);
    const [dt, comp] = WANT[b.name];
    if (b.dtype !== dt || b.components !== comp) out.push(`${b.name} must be ${dt}×${comp}`);
    return [b.offset, b.offset + b.count * b.components * size, b.name];
  }).sort((a, b) => a[0] - b[0]);
  for (let i = 1; i < spans.length; i++) if (spans[i][0] < spans[i - 1][1]) out.push(`${spans[i - 1][2]} and ${spans[i][2]} overlap`);
  const end = spans.length ? spans[spans.length - 1][1] : 0;
  if (som.bytes < end) out.push(`bytes ${som.bytes} < end of last block ${end}`);
  if (new Set(som.blocks.map((b) => b.count)).size !== 1) out.push("blocks disagree on N");
  return out;
}

// scene_um = axes(voxel * scale) - offset; offset in scene µm, applied after the permutation.
function toScene(voxel, t) {
  const um = voxel.map((v) => v * t.scale);
  return [0, 2, 4].map((i, k) => (t.axes[i] === "+" ? 1 : -1) * um[AXIS[t.axes[i + 1]]] - t.offset[k]);
}

function transformProblems(manifest) {
  const t = manifest.transform, got = toScene(t.check.voxel, t);
  return got.some((v, i) => Math.abs(v - t.check.sceneUm[i]) > 1e-6) ? [`check.sceneUm != ${got}`] : [];
}

describe("contracts: C3 arithmetic cross-checks", () => {
  const m = () => structuredClone(readJson("examples/c3-manifest.json"));
  it("example somata layout fits, aligns, does not overlap", () => expect(somataProblems(m())).toEqual([]));
  it("example transform check point matches the formula", () => expect(transformProblems(m())).toEqual([]));
  it("hand-worked point", () => {
    const got = toScene([50000, 30000, 20000], { scale: 0.008, axes: "+x-z+y", offset: [300, 200, 150] });
    [100, -360, 90].forEach((v, i) => expect(got[i]).toBeCloseTo(v, 9));
  });
  const BAD_LAYOUT = [
    [(d) => { d.somata.bytes = 32; }, "< end of last block"],
    [(d) => { d.somata.blocks[1].offset = 28; }, "not aligned"],
    [(d) => { d.somata.blocks[2].offset = 30; }, "overlap"],
    [(d) => { d.somata.blocks[2].count = 3; }, "disagree on N"],
    [(d) => { d.somata.blocks[1].dtype = "uint32"; }, "must be"],
  ];
  for (const [mutate, msg] of BAD_LAYOUT) {
    it(`catches: ${msg}`, () => { const d = m(); mutate(d); expect(somataProblems(d).some((p) => p.includes(msg))).toBe(true); });
  }
  const BAD_T = [
    (t) => { t.offset = [150, 200, 300]; },
    (t) => { t.check.sceneUm = [100, 360, 90]; },
    (t) => { t.check.sceneUm = [-200, -560, -60]; },
  ];
  BAD_T.forEach((mutate, i) => it(`catches bad transform check #${i + 1}`, () => { const d = m(); mutate(d.transform); expect(transformProblems(d).length).toBe(1); }));
});

// ── C5 arithmetic JSON Schema cannot express (same rules as contracts/tests/test_contracts.py) ──
const C5 = "c5-sim-analysis.schema.json";
const BUNDLE_REQUIRED = ["edf", "spikes-h5", "spikes-bin", "units", "sidecar"];

function stimulusProblems(stim, durationMs) {
  const out = [], trials = stim.trials;
  if (!trials || !trials.length) return out;
  if (trials[0].onMs !== stim.onMs || trials[0].offMs !== stim.offMs) out.push("trials[0] differs from onMs/offMs");
  trials.forEach((t, i) => {
    if (t.onMs >= t.offMs) out.push(`trial ${i} on >= off`);
    if (i && t.onMs < trials[i - 1].offMs) out.push(`trial ${i} overlaps or precedes trial ${i - 1}`);
  });
  if (durationMs != null && trials[trials.length - 1].offMs > durationMs) out.push("last trial ends after durationMs");
  return out;
}

function psthProblems(p, label = "psth") {
  const out = [];
  if (p.baselineMs[0] >= p.baselineMs[1]) out.push(`${label} baseline start >= end`);
  for (const g of p.groups) if (g.rateHz.length !== p.nBins) out.push(`${label} group ${g.key} has ${g.rateHz.length} bins, nBins ${p.nBins}`);
  if (new Set(p.groups.map((g) => g.key)).size !== p.groups.length) out.push(`${label} group keys repeat`);
  return out;
}

function analysisProblems(a) {
  const out = [];
  const p = a.psth;
  if (p) {
    out.push(...psthProblems(p));
    if (p.tStartMs < 0) out.push("whole-run psth starts before t = 0");
  }
  const tr = a.trials;
  if (tr) {
    const tp = tr.psth;
    out.push(...psthProblems(tp, "trials psth"));
    if (tr.onsetsMs.length !== tr.nTrials) out.push("onsetsMs length != nTrials");
    if (tr.onsetsMs.some((v, i) => i && v <= tr.onsetsMs[i - 1])) out.push("trial onsets not ascending");
    if (Math.abs(tp.tStartMs + tr.preMs) > 1e-9) out.push("trials psth tStartMs != -preMs");
    if (Math.abs(tp.nBins * tp.binMs - (tr.preMs + tr.postMs)) > 1e-6) out.push("trials psth bins do not cover preMs + postMs");
    if (tr.latency.stimulusOnMs !== 0) out.push("trials latency is not measured from onset 0");
  }
  if (a.latency && a.latency.rule.baselineMs[0] >= a.latency.rule.baselineMs[1]) out.push("latency baseline start >= end");
  const c = a.cascade;
  if (c) {
    const hop = new Map(c.nodes.map((n) => [n.bodyId, n.hop]));
    if (hop.size !== c.nodes.length) out.push("cascade node repeats");
    for (const s of c.stimulated) if (hop.get(s) !== 0) out.push(`stimulated ${s} is not a hop-0 node`);
    for (const e of c.edges) {
      if (!hop.has(e.pre) || !hop.has(e.post)) out.push(`edge ${e.pre}->${e.post} references a missing node`);
      else if (hop.get(e.post) > hop.get(e.pre) + 1) out.push(`edge ${e.pre}->${e.post} jumps more than one hop`);
    }
    if ([...hop.values()].some((h) => h > c.maxHops)) out.push("a node exceeds maxHops");
  }
  const pop = a.population;
  if (pop) {
    if (pop.explainedVariance.length !== pop.components) out.push("explainedVariance length != components");
    if (pop.explainedVariance.reduce((s, v) => s + v, 0) > 1 + 1e-9) out.push("explainedVariance sums above 1");
    for (const cond of pop.conditions) if (cond.trajectory.some((pt) => pt.length !== pop.components)) out.push(`trajectory ${cond.label} point length != components`);
  }
  return out;
}

function checksProblems(c) {
  const out = [];
  if (new Set(c.checks.map((k) => k.id)).size !== c.checks.length) out.push("check ids repeat");
  const count = (items) => ({ scored: items.length, pass: items.filter((k) => k.verdict === "pass").length,
    fail: items.filter((k) => k.verdict === "fail").length, unresolved: items.filter((k) => k.verdict === "unresolved").length });
  const t = c.totals, all = count(c.checks), ind = count(c.checks.filter((k) => k.independent));
  if (["scored", "pass", "fail", "unresolved"].some((k) => t[k] !== all[k])) out.push("totals do not match the checks");
  if (["scored", "pass", "fail", "unresolved"].some((k) => t.independent[k] !== ind[k])) out.push("independent totals do not match");
  const src = c.source?.modelHash;
  for (const k of c.checks) if (src && k.runRef && k.runRef.modelHash !== src) out.push(`check ${k.id} runRef.modelHash differs from source.modelHash (use the model-only hash; the per-benchmark hash goes in registration)`);
  return out;
}

function bundleProblems(b) {
  const out = [], roles = b.files.map((f) => f.role), paths = b.files.map((f) => f.path);
  for (const r of BUNDLE_REQUIRED) if (!roles.includes(r)) out.push(`missing role ${r}`);
  for (const r of new Set(roles)) if (roles.filter((x) => x === r).length > 1) out.push(`role ${r} listed twice`);
  if (new Set(paths).size !== paths.length) out.push("paths repeat");
  for (const p of paths) if (!p.startsWith(`${b.name}.`)) out.push(`${p} does not start with the bundle name`);
  return out;
}

describe("contracts: C5 schema and arithmetic", () => {
  const ex = (n) => structuredClone(readJson(`examples/${n}`));
  it("examples pass the arithmetic checks", () => {
    expect(analysisProblems(ex("c5-analysis.json"))).toEqual([]);
    expect(checksProblems(ex("c5-checks.json"))).toEqual([]);
    expect(bundleProblems(ex("c5-bundle.json"))).toEqual([]);
    expect(analysisProblems(ex("c5-analysis-trials.json"))).toEqual([]);
    const loom = ex("c1-job-request-loom.json");
    expect(stimulusProblems(loom.stimulus, loom.durationMs)).toEqual([]);
    expect(stimulusProblems(ex("c2-sim-sidecar.json").simulation.stimulus)).toEqual([]);
  });
  const BAD_TRIALS = [
    [(s) => { s.trials[0].onMs = 310; }, "trials[0] differs"],
    [(s) => { s.trials[1].onMs = 350; }, "overlaps"],
    [(s) => { s.trials.reverse(); }, "overlaps"],
    [(s) => { s.trials[2].onMs = 1700; s.trials[2].offMs = 1690; }, "on >= off"],
    [(s) => { s.trials[2].offMs = 2400; }, "after durationMs"],
  ];
  BAD_TRIALS.forEach(([mutate, msg], i) => it(`catches bad trials #${i + 1}: ${msg}`, () => {
    const loom = ex("c1-job-request-loom.json"); mutate(loom.stimulus);
    expect(stimulusProblems(loom.stimulus, loom.durationMs).some((p) => p.includes(msg))).toBe(true);
  }));
  const BAD = [
    ["analysis", "c5-analysis.json", (d) => { d.schemaVersion = "sim-analysis/2"; }, "analysis version"],
    ["analysis", "c5-analysis.json", (d) => { d.kind = "RECORDED"; }, "analysis not SIMULATED"],
    ["analysis", "c5-analysis.json", (d) => { d.psth.grouping = "lobe"; }, "unknown grouping"],
    ["analysis", "c5-analysis.json", (d) => { d.latency.rule.kind = "half-max"; }, "unknown latency rule"],
    ["analysis", "c5-analysis.json", (d) => { d.cascade.edges[0].sign = 0; }, "edge sign 0"],
    ["analysis", "c5-analysis.json", (d) => { d.population.components = 0; }, "zero components"],
    ["checks", "c5-checks.json", (d) => { d.checks[0].verdict = "maybe"; }, "unknown verdict"],
    ["checks", "c5-checks.json", (d) => { delete d.checks[0].citation; }, "check without citation"],
    ["checks", "c5-checks.json", (d) => { d.checks[0].citation.url = "http://x.org"; }, "citation url not https"],
    ["bundle", "c5-bundle.json", (d) => { d.name = "run-1"; }, "bundle name off convention"],
    ["bundle", "c5-bundle.json", (d) => { d.files[0].path = "sub/x.edf"; }, "path with a folder"],
    ["bundle", "c5-bundle.json", (d) => { d.provenance.dtMs = 0.2; }, "dt FLYCNS never ran"],
    ["bundle", "c5-bundle.json", (d) => { d.kind = "CLINICAL"; }, "bundle not SIMULATED"],
    ["analysis", "c5-analysis-trials.json", (d) => { d.trials.nTrials = 1; }, "one trial is not trial-aligned"],
    ["analysis", "c5-analysis-trials.json", (d) => { delete d.trials.preMs; }, "trials without preMs"],
  ];
  for (const [def, name, mutate, why] of BAD) {
    it(`rejects: ${why}`, () => { const d = ex(name); mutate(d); expect(compile(C5, def)(d)).toBe(false); });
  }
  const ARITH = [
    ["c5-analysis.json", analysisProblems, (d) => { d.psth.groups[0].rateHz.pop(); }, "bins"],
    ["c5-analysis.json", analysisProblems, (d) => { d.cascade.edges.push({ pre: 10001, post: 99, synapses: 1, sign: 1 }); }, "missing node"],
    ["c5-analysis.json", analysisProblems, (d) => { d.cascade.nodes[0].hop = 1; }, "not a hop-0 node"],
    ["c5-analysis.json", analysisProblems, (d) => { d.cascade.edges.push({ pre: 10001, post: 5813105172, synapses: 3, sign: 1 }); }, "jumps more than one hop"],
    ["c5-analysis.json", analysisProblems, (d) => { d.population.explainedVariance.push(0.1); }, "explainedVariance length"],
    ["c5-analysis.json", analysisProblems, (d) => { d.psth.tStartMs = -5; }, "before t = 0"],
    ["c5-analysis-trials.json", analysisProblems, (d) => { d.trials.onsetsMs.pop(); }, "onsetsMs length"],
    ["c5-analysis-trials.json", analysisProblems, (d) => { d.trials.onsetsMs.reverse(); }, "not ascending"],
    ["c5-analysis-trials.json", analysisProblems, (d) => { d.trials.psth.tStartMs = 0; }, "!= -preMs"],
    ["c5-analysis-trials.json", analysisProblems, (d) => { d.trials.postMs = 250; }, "do not cover"],
    ["c5-analysis-trials.json", analysisProblems, (d) => { d.trials.latency.stimulusOnMs = 300; }, "onset 0"],
    ["c5-analysis-trials.json", analysisProblems, (d) => { d.trials.psth.groups[1].rateHz.pop(); }, "trials psth group GF"],
    ["c5-checks.json", checksProblems, (d) => { d.totals.pass = 2; }, "totals do not match"],
    ["c5-checks.json", checksProblems, (d) => { d.checks[1].independent = true; }, "independent totals"],
    ["c5-checks.json", checksProblems, (d) => { d.checks[0].runRef.modelHash = "3a46de67" + "0".repeat(56); }, "differs from source.modelHash"],
    ["c5-bundle.json", bundleProblems, (d) => { d.files.splice(2, 1); }, "missing role spikes-bin"],
    ["c5-bundle.json", bundleProblems, (d) => { d.files.push({ ...d.files[0] }); }, "listed twice"],
  ];
  for (const [name, check, mutate, msg] of ARITH) {
    it(`catches: ${msg}`, () => { const d = ex(name); mutate(d); expect(check(d).some((p) => p.includes(msg))).toBe(true); });
  }
});
