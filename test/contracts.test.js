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
  ["c4-sim-clock.schema.json", null, "c4-clock.json", (d) => { d.source = "both"; }, "unknown source"],
  ["c4-sim-clock.schema.json", null, "c4-clock.json", (d) => { delete d.seq; }, "no seq"],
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
