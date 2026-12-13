// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Jayson Leach
// SIM (FLYCNS model output) recognition. Inputs here are file names, channel labels and EDF *header
// text* only. No signal samples are built or read, so this stays inside the repo rule against
// synthetic signal data in tests (test/seed-fixtures.js).
import { describe, it, expect } from "vitest";
import {
  SIM_STUDY_TYPE, SIM_SOURCE_TYPE, SIM_NOTICE, isRoiLabel, readHeaderSignals, detectSimulatedEdf,
  validateSimImport, isSimRecord, simRecordTags,
} from "../src/sim-detect.js";
import { classifyStructure, recommendMontage, describeStructure, MONTAGE } from "../src/eeg-structure.js";

// An EDF header's text fields only (main header + per-signal label/transducer/physDim/…/nsamp);
// it ends where the data records would start, and none follow.
function headerText(signals) {
  const pad = (s, n) => String(s).padEnd(n, " ").slice(0, n);
  const ns = signals.length;
  let h = pad("0", 8) + pad("SIM X X SIMULATED", 80) + pad("Startdate 01-JAN-2026 X X flycns-brian2", 80)
    + pad("01.01.26", 8) + pad("00.00.00", 8) + pad(String(256 * (ns + 1)), 8) + pad("EDF+C", 44)
    + pad("3", 8) + pad("1", 8) + pad(String(ns), 4);
  const field = (k, n) => signals.map((s) => pad(s[k] ?? "", n)).join("");
  h += field("label", 16) + field("transducer", 80) + field("physDim", 8) + field("physMin", 8) + field("physMax", 8)
    + field("digMin", 8) + field("digMax", 8) + field("prefilter", 80) + field("nsamp", 8) + signals.map(() => pad("", 32)).join("");
  return new TextEncoder().encode(h);
}
const roi = (name) => ({ label: `ROI ${name}`, transducer: "SIMULATED flycns roi-rate-alpha/1", physDim: "a.u.", physMin: "0", physMax: "52000", digMin: "-32768", digMax: "32767", nsamp: "1000" });
const ANN = { label: "EDF Annotations", transducer: "", physDim: "", physMin: "-1", physMax: "1", digMin: "-32768", digMax: "32767", nsamp: "60" };
const SIM_NAME = "FLYCNS-SIM-1A2B3C-20260101-001.edf";

describe("isRoiLabel", () => {
  it("accepts FLYCNS virtual-electrode labels, incl. shortened long names", () => {
    for (const l of ["ROI GNG", "ROI AMMC(L)", "ROI LegNp(T1)(R)", "ROI CentralB~3F2", "  ROI SAD  "]) expect(isRoiLabel(l)).toBe(true);
  });
  it("rejects scalp, bare and empty labels", () => {
    for (const l of ["EEG Fp1-Ref", "Fp1", "ROI", "ROI ", "roi gng", "", null, undefined]) expect(isRoiLabel(l)).toBe(false);
  });
});

describe("readHeaderSignals", () => {
  it("reads labels and transducers from header text", () => {
    const sigs = readHeaderSignals(headerText([roi("GNG"), roi("SAD"), ANN]));
    expect(sigs.map((s) => s.label)).toEqual(["ROI GNG", "ROI SAD", "EDF Annotations"]);
    expect(sigs[0].transducer).toBe("SIMULATED flycns roi-rate-alpha/1");
  });
  it("returns only signals whose fields fit in a truncated slice", () => {
    const full = headerText(Array.from({ length: 10 }, (_, i) => roi(`R${i}`)));
    expect(readHeaderSignals(full.subarray(0, 256 + 10 * 16 + 3 * 80)).length).toBe(3);
  });
  it("returns [] for non-EDF bytes", () => {
    expect(readHeaderSignals(new Uint8Array(10))).toEqual([]);
    expect(readHeaderSignals(new TextEncoder().encode("x".repeat(300)))).toEqual([]);
  });
});

describe("detectSimulatedEdf", () => {
  it("detects by transducer, ignoring the annotation channel", () => {
    const d = detectSimulatedEdf({ filename: "anything.edf", signals: readHeaderSignals(headerText([roi("GNG"), roi("SAD"), ANN])) });
    expect(d).toMatchObject({ simulated: true, byTransducer: true, byFilename: false, mixed: false, suggestedSubjectId: "FLYCNS-SIM" });
  });
  it("detects by the FLYCNS-SIM file name and suggests a subject from the run hash", () => {
    const d = detectSimulatedEdf({ filename: SIM_NAME });
    expect(d).toMatchObject({ simulated: true, byFilename: true, runHash: "1A2B3C", suggestedSubjectId: "FLYCNS-1A2B3C" });
  });
  it("treats a partly marked file as simulated (false positive is the safe side)", () => {
    const d = detectSimulatedEdf({ signals: [roi("GNG"), { label: "EEG Fp1-Ref", transducer: "AgAgCl" }] });
    expect(d.simulated).toBe(true);
    expect(d.mixed).toBe(true);
  });
  it("leaves real recordings alone", () => {
    const helsinki = ["EEG Fp1-Ref", "EEG Fp2-Ref", "EEG Cz-Ref"].map((label) => ({ label, transducer: "" }));
    for (const fn of ["S001R01.edf", "chb01_01.edf", "FLYCNS-SIM-XYZ.edf", "REACT-SIM-1A2B3C-20260101-001.edf"]) {
      expect(detectSimulatedEdf({ filename: fn, signals: helsinki }).simulated).toBe(false);
    }
    expect(detectSimulatedEdf({}).simulated).toBe(false);
  });
});

describe("validateSimImport", () => {
  const parsed = (sigs) => ({ signals: sigs.map((s) => ({ ...s, sampleRate: 1000 })), totalDuration: 3 });
  it("passes a clean SIM file with no errors and no warnings, even with 2 channels", () => {
    const v = validateSimImport(parsed([roi("GNG"), roi("SAD")]));
    expect(v.errors).toEqual([]);
    expect(v.warnings).toEqual([]);
    expect(v.passed.join(" ")).toMatch(/do not apply/);
  });
  it("warns on non-ROI labels, missing marks and µV units", () => {
    const v = validateSimImport(parsed([roi("GNG"), { label: "Fp1", transducer: "", physDim: "uV" }]));
    expect(v.warnings.join(" ")).toMatch(/without the "ROI " prefix: Fp1/);
    expect(v.warnings.join(" ")).toMatch(/lack the SIMULATED/);
    expect(v.warnings.join(" ")).toMatch(/expected in a\.u\./);
  });
  it("errors when there are no data channels", () => {
    expect(validateSimImport({ signals: [ANN] }).errors).toEqual(["No data channels"]);
  });
});

describe("SIM record tags", () => {
  it("are study type SIM, sourceType simulation, non-clinical", () => {
    expect(simRecordTags()).toEqual({ studyType: SIM_STUDY_TYPE, sourceType: SIM_SOURCE_TYPE, nonClinical: true });
    expect(isSimRecord({ ...simRecordTags() })).toBe(true);
    expect(isSimRecord({ studyType: "BL", sourceType: "import" })).toBe(false);
  });
  it("never use the fields App.jsx purges on launch (isSimulated, fileType 'simulated')", () => {
    const t = simRecordTags();
    expect("isSimulated" in t).toBe(false);
    expect(t.fileType).toBeUndefined();
  });
  it("notice says simulated and not for clinical use", () => {
    expect(SIM_NOTICE).toMatch(/SIMULATED/);
    expect(SIM_NOTICE).toMatch(/Not for clinical use/);
  });
});

describe("eeg-structure with ROI channels", () => {
  // canon that WOULD map some tokens to electrodes, to prove ROI labels are skipped before lookup
  const canon = (t) => ({ C3: "C3", GNG: "Cz", FP1: "Fp1" })[String(t).trim().toUpperCase()] || null;
  it("never reads a ROI label as a scalp electrode", () => {
    const s = classifyStructure(["ROI GNG", "ROI C3", "ROI SAD", "EDF Annotations"], canon);
    expect(s).toMatchObject({ kind: "unknown", electrodes: [], system: "roi", roiCount: 3, referentialCount: 0 });
    expect(recommendMontage(s)).toBe(MONTAGE.AS_RECORDED);
    expect(describeStructure(s)).toBe("Simulated ROI virtual electrodes · 3 channels");
  });
  it("leaves scalp files unchanged (roiCount 0)", () => {
    const s = classifyStructure(["Fp1", "C3"], canon);
    expect(s.kind).toBe("referential");
    expect(s.roiCount).toBe(0);
    expect(s.system).toBe("10-20");
  });
});
