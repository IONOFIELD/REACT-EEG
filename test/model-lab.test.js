// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Jayson Leach
// Model Lab data layer: bundle manifests, file matching, hash checks, spikes.bin format, raster
// ordering and the C4 clock. Inputs are manifests, unit metadata, byte headers and plain number
// lists only. No spike trains or signal samples are built (test/seed-fixtures.js rule); an empty
// spikes.bin (count 0) exercises the parser's format checks.
import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { parseSpikesBin, sha256Hex, manifestProblems, matchFiles, verifyBuffers, bundleRecordProblems, SPK_HEADER_BYTES } from "../src/model-lab/bundle.js";
import { lowerBound, windowRange, orderUnits, groupBreaks, psthRowOrder, superclassColor, heat, stimulusWindows } from "../src/model-lab/logic.js";
import { createSimClock } from "../src/sim-clock.js";

const MANIFEST = JSON.parse(readFileSync(new URL("../contracts/examples/c5-bundle.json", import.meta.url), "utf8"));
const ANALYSIS = JSON.parse(readFileSync(new URL("../contracts/examples/c5-analysis.json", import.meta.url), "utf8"));
const UNITS = JSON.parse(readFileSync(new URL("../contracts/examples/c1-units.json", import.meta.url), "utf8"));

function spkHeader({ magic = "FLYSPK1\u0000", version = 1, nUnits = 3, t0 = 0, count = 0 } = {}, extra = 0) {
  const buf = new ArrayBuffer(SPK_HEADER_BYTES + extra), dv = new DataView(buf);
  new Uint8Array(buf, 0, 8).set(new TextEncoder().encode(magic).subarray(0, 8));
  dv.setUint32(8, version, true); dv.setUint32(12, nUnits, true); dv.setFloat64(16, t0, true); dv.setUint32(24, count, true);
  return buf;
}

describe("spikes.bin format", () => {
  it("parses an empty file and keeps its header", () => {
    const s = parseSpikesBin(spkHeader({ nUnits: 7, t0: 2.5 }));
    expect(s).toMatchObject({ nUnits: 7, t0: 2.5, count: 0 });
    expect(s.unit.length).toBe(0);
  });
  it.each([
    [spkHeader({ magic: "NOTSPK1\u0000" }), /bad magic/],
    [spkHeader({ version: 2 }), /unsupported version/],
    [spkHeader({ count: 1 }), /length does not match/],
    [spkHeader({}, 8), /length does not match/],
    [new ArrayBuffer(10), /too short/],
  ])("rejects malformed file %#", (buf, msg) => {
    expect(() => parseSpikesBin(buf)).toThrow(msg);
  });
});

describe("bundle manifest", () => {
  it("the contract example passes", () => expect(manifestProblems(MANIFEST)).toEqual([]));
  it.each([
    [(m) => { m.kind = "CLINICAL"; }, "not marked SIMULATED"],
    [(m) => { m.schemaVersion = "run-bundle/2"; }, "unsupported schemaVersion"],
    [(m) => { m.files = m.files.filter((f) => f.role !== "units"); }, "missing role units"],
    [(m) => { m.files.push({ ...m.files[0] }); }, "listed twice"],
    [(m) => { m.files[0].path = "a/b.edf"; }, "path with a folder"],
    [(m) => { m.name = "run1"; }, "off convention"],
  ])("catches a bad manifest %#", (mutate, msg) => {
    const m = structuredClone(MANIFEST); mutate(m);
    expect(manifestProblems(m).join(" ")).toContain(msg);
  });
  it("matches picked files by name; spikes.h5 and analysis are optional in the browser", () => {
    const pick = MANIFEST.files.filter((f) => !["spikes-h5", "analysis"].includes(f.role)).map((f) => ({ name: f.path }));
    const r = matchFiles(MANIFEST, [...pick, { name: "notes.txt" }]);
    expect(Object.keys(r.byRole).sort()).toEqual(["edf", "sidecar", "spikes-bin", "units"]);
    expect(r.missing).toEqual([]);
    expect(r.extra).toEqual(["notes.txt"]);
    expect(matchFiles(MANIFEST, pick.slice(1)).missing).toEqual([MANIFEST.files[0].path]);
  });
});

describe("bundle belongs to the open record", () => {
  const edfPath = MANIFEST.files.find((f) => f.role === "edf").path;
  it("accepts the record imported from the bundle's own EDF", () => {
    expect(bundleRecordProblems(MANIFEST, { sourceFile: edfPath })).toEqual([]);
  });
  it("refuses another run's files", () => {
    expect(bundleRecordProblems(MANIFEST, { sourceFile: "FLYCNS-SIM-ABCDEF-20260101-009.edf" })[0]).toMatch(/imported from FLYCNS-SIM-ABCDEF/);
  });
  it("falls back to channel count and sample rate for older records", () => {
    expect(bundleRecordProblems(MANIFEST, { channels: 4, sampleRate: 1000 }, { numSignals: 4, sampleRate: 1000 })).toEqual([]);
    expect(bundleRecordProblems(MANIFEST, { channels: 21, sampleRate: 256 }, { numSignals: 4, sampleRate: 1000 })).toHaveLength(2);
  });
});

describe("hash checks", () => {
  it("sha256 of 'abc' is the standard test vector", async () => {
    expect(await sha256Hex(new TextEncoder().encode("abc").buffer)).toBe("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
  });
  it("passes a matching file and flags size and hash mismatches", async () => {
    const bytes = new TextEncoder().encode("units").buffer;
    const m = { files: [{ role: "units", path: "x.units.json", bytes: bytes.byteLength, sha256: await sha256Hex(bytes) },
      { role: "sidecar", path: "x.sim.json", bytes: 99, sha256: "0".repeat(64) },
      { role: "edf", path: "x.edf", bytes: 5, sha256: "0".repeat(64) }] };
    const r = await verifyBuffers(m, { units: bytes, sidecar: bytes, edf: bytes });
    expect(r.map((x) => [x.role, x.ok, x.reason ?? ""])).toEqual([["units", true, ""], ["sidecar", false, "size 5 != 99"], ["edf", false, "sha256 mismatch"]]);
  });
});

describe("raster ordering", () => {
  // summaries written by hand (no spike data): unit 0 fired first, unit 1 never fired but was stimulated
  const units = UNITS.map((u) => ({ ...u }));
  const summary = { count: [3, 0], first: [0.2051, null] };
  it("shows fired or stimulated units, ordered by hop then first spike", () => {
    const cascade = { nodes: [{ bodyId: units[1].bodyId, hop: 0, firstSpikeMs: null }, { bodyId: units[0].bodyId, hop: 1, firstSpikeMs: 205.1 }] };
    expect(orderUnits(units, summary, "hop", cascade)).toEqual([1, 0]);
    expect(orderUnits(units, summary, "firstSpike")).toEqual([0, 1]);
    expect(groupBreaks([1, 0], units, "hop", cascade).map((b) => b.label)).toEqual(["hop 0", "hop 1"]);
  });
  it("hides units that neither fired nor were stimulated", () => {
    const quiet = [{ ...units[0], stimulated: false }, { ...units[1], stimulated: false }];
    expect(orderUnits(quiet, summary, "superclass")).toEqual([0]);
  });
  it("rejects an unknown sort mode", () => expect(() => orderUnits(units, summary, "random")).toThrow(/unknown sort mode/));
});

describe("PSTH rows and colours", () => {
  it("orders responders by latency, non-responders last", () => {
    expect(psthRowOrder(ANALYSIS.psth, ANALYSIS.latency).map((g) => g.key)).toEqual(["AMMC(R)", "GNG"]);
  });
  it("colours", () => {
    expect(superclassColor("sensory")).toBe("#F59E0B");
    expect(superclassColor("made_up")).toBe("#9CA3AF");
    expect(heat(0)).toBe("rgb(13,8,135)");
    expect(heat(1)).toBe("rgb(240,249,33)");
  });
});

describe("stimulus windows", () => {
  it("a single window when there are no trials", () => {
    expect(stimulusWindows({ onMs: 200, offMs: 700 })).toEqual([[0.2, 0.7]]);
  });
  it("every trial when the sidecar lists them", () => {
    const loom = JSON.parse(readFileSync(new URL("../contracts/examples/c1-job-request-loom.json", import.meta.url), "utf8"));
    expect(stimulusWindows(loom.stimulus)).toEqual([[0.3, 0.36], [0.66, 0.72], [1.02, 1.08]]);
  });
});

describe("window lookups", () => {
  const sorted = [1, 2, 2, 3, 5, 8];
  it("lowerBound / windowRange", () => {
    expect(lowerBound(sorted, 2)).toBe(1);
    expect(lowerBound(sorted, 4)).toBe(4);
    expect(lowerBound(sorted, 99)).toBe(6);
    expect(windowRange(sorted, 2, 5)).toEqual([1, 4]);
  });
});

describe("C4 clock", () => {
  it("delivers the other source's messages in order and drops echoes and stale seq", () => {
    const clock = createSimClock(), seen = [];
    clock.subscribe("3d", (m) => seen.push([m.source, m.seq, m.tSec]));
    clock.publish("trace", { tSec: 0.2 });
    clock.publish("3d", { tSec: 0.3 });          // its own echo: dropped for the 3d subscriber
    clock.publish("trace", { tSec: 0.25 });
    expect(seen).toEqual([["trace", 1, 0.2], ["trace", 2, 0.25]]);
    expect(clock.get()).toMatchObject({ schemaVersion: "sim-clock/1", source: "trace", seq: 2, tSec: 0.25 });
  });
  it("refuses bad sources and values", () => {
    const clock = createSimClock();
    expect(() => clock.publish("both", {})).toThrow(/unknown clock source/);
    expect(() => clock.publish("trace", { tSec: -1 })).toThrow(/tSec/);
    expect(() => clock.publish("trace", { rate: 0 })).toThrow(/rate/);
  });
});
