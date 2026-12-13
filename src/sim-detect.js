// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Jayson Leach
//
// Recognise simulated (SIM) recordings written by FLYCNS / flysim-svc (WP2) and validate them on
// their own terms. A SIM file is model output, not a recording of anyone: it gets study type SIM,
// sourceType "simulation" and nonClinical: true, and the scalp-EEG import checks (10-20 labels,
// a 19-channel minimum, µV amplitude limits) don't apply to it.
//
// Evidence, strongest first (contracts/INTERFACES.md, WP2 export_edf.py):
//   1. every data channel's EDF transducer field starts with "SIMULATED". The de-identification
//      scrub (src/deid.js) does not touch transducer fields, so this survives import.
//   2. the file name matches FLYCNS-SIM-<6 hex>-<YYYYMMDD>-<seq>.edf.
// Either one marks the file simulated. The cost of a false positive (a real recording labelled
// non-clinical) is lower than the cost of a false negative (simulated data passing as clinical).

export const SIM_STUDY_TYPE = "SIM";
export const SIM_SOURCE_TYPE = "simulation";
export const SIM_TRANSDUCER_PREFIX = "SIMULATED";
const SIM_FILENAME = /^FLYCNS-SIM-([0-9A-F]{6})-(\d{4})(\d{2})(\d{2})-(\d{3})\.edf$/i;
const ROI_LABEL = /^ROI \S/;

/** True for a FLYCNS virtual-electrode label ("ROI GNG", "ROI LegNp(T1)(R)"). */
export function isRoiLabel(label) {
  return ROI_LABEL.test(String(label ?? "").trim());
}

const isAnnotationLabel = (l) => String(l ?? "").toUpperCase().includes("ANNOTATION");

/**
 * Per-signal labels and transducer fields from the start of an EDF header. Only signals whose
 * fields lie inside `bytes` are returned, so a 16 KB header slice is enough for ~60 signals.
 * @param {Uint8Array|ArrayBuffer} bytes
 * @returns {{label:string, transducer:string}[]}
 */
export function readHeaderSignals(bytes) {
  const u8 = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  if (u8.length < 256) return [];
  const dec = new TextDecoder("ascii");
  const ns = parseInt(dec.decode(u8.subarray(252, 256)).trim(), 10);
  if (!(ns > 0 && ns < 4096)) return [];
  const offTrans = 256 + ns * 16;
  const out = [];
  for (let i = 0; i < ns; i++) {
    const lo = 256 + i * 16, to = offTrans + i * 80;
    if (to + 80 > u8.length) break;
    out.push({ label: dec.decode(u8.subarray(lo, lo + 16)).trim(), transducer: dec.decode(u8.subarray(to, to + 80)).trim() });
  }
  return out;
}

/**
 * Decide whether a file is a simulated recording.
 * @param {{filename?:string, signals?:{label:string, transducer?:string}[]}} input
 *   signals: from readHeaderSignals() or parseEDFFile().signals (annotation signals are ignored)
 * @returns {{simulated:boolean, byTransducer:boolean, byFilename:boolean, mixed:boolean,
 *            runHash:string|null, suggestedSubjectId:string|null, reasons:string[]}}
 */
export function detectSimulatedEdf({ filename = "", signals = [] } = {}) {
  const data = signals.filter((s) => !isAnnotationLabel(s.label));
  const marked = data.filter((s) => String(s.transducer ?? "").trim().toUpperCase().startsWith(SIM_TRANSDUCER_PREFIX));
  const byTransducer = data.length > 0 && marked.length === data.length;
  const mixed = marked.length > 0 && marked.length < data.length;
  const m = String(filename).match(SIM_FILENAME);
  const byFilename = !!m;
  const reasons = [];
  if (byTransducer) reasons.push(`all ${data.length} data channels are marked ${SIM_TRANSDUCER_PREFIX} in the EDF transducer field`);
  if (mixed) reasons.push(`${marked.length} of ${data.length} data channels are marked ${SIM_TRANSDUCER_PREFIX}; treating the whole file as simulated`);
  if (byFilename) reasons.push("file name follows the FLYCNS-SIM convention");
  const runHash = m ? m[1].toUpperCase() : null;
  return {
    simulated: byTransducer || mixed || byFilename,
    byTransducer, byFilename, mixed, runHash,
    suggestedSubjectId: runHash ? `FLYCNS-${runHash}` : (byTransducer || mixed ? "FLYCNS-SIM" : null),
    reasons,
  };
}

/**
 * Import checks for a SIM file, in place of the scalp-EEG checks.
 * @param {{channelLabels?:string[], signals?:{label:string, physDim?:string, transducer?:string, sampleRate?:number}[], totalDuration?:number}} parsed
 * @returns {{errors:string[], warnings:string[], passed:string[]}}
 */
export function validateSimImport(parsed) {
  const errors = [], warnings = [], passed = [];
  const sigs = (parsed?.signals || []).filter((s) => !isAnnotationLabel(s.label));
  passed.push("SIMULATED recording (FLYCNS model output): 10-20, channel-count and µV amplitude checks do not apply");
  if (sigs.length === 0) { errors.push("No data channels"); return { errors, warnings, passed }; }
  const nonRoi = sigs.filter((s) => !isRoiLabel(s.label)).map((s) => s.label.trim());
  if (nonRoi.length === 0) passed.push(`${sigs.length} ROI virtual-electrode channels`);
  else warnings.push(`Channels without the "ROI " prefix: ${nonRoi.slice(0, 5).join(", ")}${nonRoi.length > 5 ? ` (+${nonRoi.length - 5} more)` : ""}`);
  const unmarked = sigs.filter((s) => s.transducer !== undefined && !String(s.transducer).toUpperCase().startsWith(SIM_TRANSDUCER_PREFIX));
  if (unmarked.length) warnings.push(`${unmarked.length} channel(s) lack the ${SIM_TRANSDUCER_PREFIX} transducer mark`);
  else if (sigs.every((s) => s.transducer !== undefined)) passed.push(`Every channel marked ${SIM_TRANSDUCER_PREFIX}`);
  const dims = [...new Set(sigs.map((s) => String(s.physDim ?? "").trim()))];
  if (dims.length === 1 && dims[0] === "a.u.") passed.push("Units: a.u. (proxy signal, not µV)");
  else warnings.push(`Units ${dims.join(", ")}: SIM channels are expected in a.u.; amplitude readouts assume µV`);
  const rates = [...new Set(sigs.map((s) => s.sampleRate).filter(Boolean))];
  if (rates.length === 1) passed.push(`Consistent sample rate: ${rates[0]} Hz`);
  else if (rates.length > 1) warnings.push(`Mixed sample rates: ${rates.join(", ")} Hz`);
  if (parsed?.totalDuration > 0) passed.push(`Duration: ${parsed.totalDuration} s`);
  return { errors, warnings, passed };
}

/** Banner text for any view showing a SIM record. */
export const SIM_NOTICE = "SIMULATED — FLYCNS model output, not a recording. Channels are per-neuropil proxies (a.u.), not EEG or LFP. Not for clinical use.";

/** True if a library record is simulated. */
export function isSimRecord(rec) {
  return !!rec && (rec.sourceType === SIM_SOURCE_TYPE || rec.studyType === SIM_STUDY_TYPE);
}

/**
 * The provenance fields a SIM library record gets. Deliberately NOT isSimulated or
 * fileType:"simulated": App.jsx deletes records carrying those on every launch (legacy cleanup of
 * synthetic demo data). test/sim-detect.test.js guards this.
 */
export function simRecordTags() {
  return { studyType: SIM_STUDY_TYPE, sourceType: SIM_SOURCE_TYPE, nonClinical: true };
}
