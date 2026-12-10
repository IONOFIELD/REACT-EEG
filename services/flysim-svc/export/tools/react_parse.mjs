// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Jayson Leach
// Read an EDF with REACT-EEG's OWN parsers and print what the app would see, as JSON.
//
//   node react_parse.mjs <file.edf> <react-eeg repo root>
//
// - parseEDFHeader / parseEDFWindow: imported from src/edf.js (the windowed decoder).
// - parseEDFAnnotationBlock: lives inside src/App.jsx and is not exported, so its source is cut out of
//   App.jsx and evaluated here unchanged. If that function is renamed or moved this script fails loudly
//   rather than silently testing a copy.
// Used by export/tests/test_export_edf.py. Reads files only; writes nothing.
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { join } from "node:path";

const [edfPath, reactRoot] = process.argv.slice(2);
if (!edfPath || !reactRoot) { console.error("usage: node react_parse.mjs <file.edf> <react-eeg root>"); process.exit(2); }

const { parseEDFHeader, parseEDFWindow } = await import(pathToFileURL(join(reactRoot, "src", "edf.js")).href);

const app = readFileSync(join(reactRoot, "src", "App.jsx"), "utf8");
const start = app.indexOf("function parseEDFAnnotationBlock(");
const endMarker = "\n  return tals;\n}";
const end = app.indexOf(endMarker, start);
if (start < 0 || end < 0) { console.error("parseEDFAnnotationBlock not found in App.jsx"); process.exit(3); }
const parseEDFAnnotationBlock = new Function(`${app.slice(start, end + endMarker.length)}\nreturn parseEDFAnnotationBlock;`)();

const u8 = readFileSync(edfPath);
const buf = u8.buffer.slice(u8.byteOffset, u8.byteOffset + u8.byteLength);
const h = parseEDFHeader(buf);
if (h.error) { console.log(JSON.stringify({ error: h.error })); process.exit(0); }
const w = parseEDFWindow(buf);

// Annotation signals, decoded exactly the way parseEDFFile does it (App.jsx), incl. dropping the
// empty-text per-record timekeeping TALs.
const bytes = new Uint8Array(buf);
const annotations = [];
for (let rec = 0; rec < h.numRecords; rec++) {
  let rOff = h.headerBytes + rec * h.samplesPerRecord * 2;
  for (const s of h.sigs) {
    if (s.isAnnotation) for (const t of parseEDFAnnotationBlock(bytes, rOff, s.numSamples * 2)) if (t.text) annotations.push(t);
    rOff += s.numSamples * 2;
  }
}

console.log(JSON.stringify({
  channelLabels: h.channelLabels,
  physDims: h.dataSigs.map((s) => s.physDim),
  sampleRate: h.sampleRate,
  numRecords: h.numRecords,
  recordDuration: h.recordDuration,
  totalDuration: h.totalDuration,
  patientId: h.patientId,
  recordingId: h.recordingId,
  channelData: w.channelData.map((a) => Array.from(a)),
  annotations,
}));
