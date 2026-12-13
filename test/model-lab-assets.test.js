// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Jayson Leach
// Model Lab connectome assets: C3 manifest checks, somata.bin identity, and that a run's units point
// at their own soma rows. Inputs are manifests, byte strings and bodyId lists, no signal data
// (test/seed-fixtures.js rule).
import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { c3ManifestProblems, somataFileProblems, somaMappingProblems } from "../src/model-lab/assets.js";

const C3 = JSON.parse(readFileSync(new URL("../contracts/examples/c3-manifest.json", import.meta.url), "utf8"));
const ABC_SHA = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";

describe("C3 manifest", () => {
  it("the contract example is accepted", () => expect(c3ManifestProblems(C3)).toEqual([]));
  it.each([
    [(m) => { m.schemaVersion = "assets/1"; }, "need assets/2"],
    [(m) => { m.dataset = "hemibrain:v1.2.1"; }, "need male-cns:v1.0"],
    [(m) => { delete m.somata.sha256; }, "somata entry"],
    [(m) => { delete m.assetsManifestDigest; }, "assetsManifestDigest"],
  ])("rejects a bad manifest %#", (mutate, msg) => {
    const m = structuredClone(C3); mutate(m);
    expect(c3ManifestProblems(m).join(" ")).toContain(msg);
  });
});

describe("somata.bin identity", () => {
  const abc = new TextEncoder().encode("abc").buffer;
  const manifest = (bytes, sha256) => ({ somata: { path: "somata.bin", bytes, sha256 } });
  it("accepts the exact file", async () => expect(await somataFileProblems(manifest(3, ABC_SHA), abc)).toEqual([]));
  it("rejects a wrong size", async () => expect((await somataFileProblems(manifest(42, ABC_SHA), abc))[0]).toMatch(/3 bytes, manifest says 42/));
  it("rejects a wrong hash", async () => expect((await somataFileProblems(manifest(3, "0".repeat(64)), abc))[0]).toMatch(/sha256/));
});

describe("units point at their own somata", () => {
  const bodyIds = new BigUint64Array([10001n, 5813105172n, 9000000006n]);   // sorted, as in somata.bin
  const unit = (bodyId, somaIndex) => ({ bodyId, somaIndex });
  it("matching rows pass and null somaIndex is counted, not an error", () => {
    expect(somaMappingProblems([unit(10001, 0), unit(5813105172, 1), unit(77, null)], bodyIds)).toEqual({ problems: [], noSoma: 1 });
  });
  it("a row holding another cell is refused", () => {
    const r = somaMappingProblems([unit(10001, 1), unit(9000000006, 2)], bodyIds);
    expect(r.problems[0]).toMatch(/1 unit\(s\) point at another cell's soma \(first: bodyId 10001, somaIndex 1\)/);
  });
  it("an index past the end is refused", () => {
    expect(somaMappingProblems([unit(10001, 3)], bodyIds).problems).toHaveLength(1);
  });
  it("bodyIds above 2^32 compare exactly", () => {
    expect(somaMappingProblems([unit(9000000006, 2)], [10001, 5813105172, 9000000006]).problems).toEqual([]);
  });
});
