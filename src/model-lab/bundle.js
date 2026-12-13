// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Jayson Leach
//
// Model Lab run bundles (C5 run-bundle/1, contracts/INTERFACES.md): parse spikes.bin, match picked
// files to bundle.json, verify every sha256, and keep verified bundles in their own IndexedDB
// database ("react-eeg-model-lab"), separate from the app's EDF database so no app migration is
// needed. The desktop app's webview has IndexedDB too, so this works in both builds. (Storing the
// bundle inside the desktop per-record folder needs new Tauri commands: a later WP7 change.)

export const SPK_MAGIC = "FLYSPK1\u0000";
export const SPK_HEADER_BYTES = 32;
export const SPK_RECORD_BYTES = 8;
export const BUNDLE_ROLES = ["edf", "spikes-h5", "spikes-bin", "units", "analysis", "sidecar"];
export const REQUIRED_ROLES = ["edf", "spikes-h5", "spikes-bin", "units", "sidecar"];
// spikes.h5 is the ground truth on disk, but the browser never reads it, so it need not be attached.
export const BROWSER_ROLES = ["edf", "spikes-bin", "units", "sidecar"];

/**
 * Parse a spikes.bin (version 1).
 * @param {ArrayBuffer} buf
 * @returns {{unit: Uint32Array, t: Float64Array, nUnits: number, t0: number, count: number}}
 */
export function parseSpikesBin(buf) {
  if (!(buf instanceof ArrayBuffer) || buf.byteLength < SPK_HEADER_BYTES) throw new Error("spikes.bin: too short");
  const dv = new DataView(buf);
  const magic = new TextDecoder("ascii").decode(new Uint8Array(buf, 0, 8));
  if (magic !== SPK_MAGIC) throw new Error("spikes.bin: bad magic");
  const version = dv.getUint32(8, true);
  if (version !== 1) throw new Error(`spikes.bin: unsupported version ${version}`);
  const nUnits = dv.getUint32(12, true);
  const t0 = dv.getFloat64(16, true);
  const count = dv.getUint32(24, true);
  if (buf.byteLength !== SPK_HEADER_BYTES + count * SPK_RECORD_BYTES) throw new Error("spikes.bin: length does not match its count");
  const unit = new Uint32Array(count), t = new Float64Array(count);
  let prev = -Infinity;
  for (let i = 0, off = SPK_HEADER_BYTES; i < count; i++, off += SPK_RECORD_BYTES) {
    const u = dv.getUint32(off, true);
    if (u >= nUnits) throw new Error(`spikes.bin: unit index ${u} >= nUnits ${nUnits}`);
    const ti = t0 + dv.getFloat32(off + 4, true);
    if (ti < prev) throw new Error("spikes.bin: records are not sorted by time");
    unit[i] = u; t[i] = ti; prev = ti;
  }
  return { unit, t, nUnits, t0, count };
}

/** Lowercase hex sha256 of an ArrayBuffer (Web Crypto). */
export async function sha256Hex(buf) {
  const d = await crypto.subtle.digest("SHA-256", buf);
  return Array.from(new Uint8Array(d), (b) => b.toString(16).padStart(2, "0")).join("");
}

/** Shape checks on a bundle.json beyond JSON parsing; returns a list of problems ([] = fine). */
export function manifestProblems(m) {
  const out = [];
  if (!m || typeof m !== "object") return ["bundle.json is not an object"];
  if (m.schemaVersion !== "run-bundle/1") out.push(`unsupported schemaVersion ${m.schemaVersion}`);
  if (m.kind !== "SIMULATED") out.push("bundle is not marked SIMULATED");
  if (!/^FLYCNS-SIM-[0-9A-F]{6}-\d{8}-\d{3}$/.test(String(m.name || ""))) out.push("bundle name is off convention");
  if (!Array.isArray(m.files)) return [...out, "files missing"];
  const roles = m.files.map((f) => f.role);
  for (const r of REQUIRED_ROLES) if (!roles.includes(r)) out.push(`missing role ${r}`);
  for (const r of new Set(roles)) if (roles.filter((x) => x === r).length > 1) out.push(`role ${r} listed twice`);
  for (const f of m.files) {
    if (!BUNDLE_ROLES.includes(f.role)) out.push(`unknown role ${f.role}`);
    if (!/^[0-9a-f]{64}$/.test(String(f.sha256 || ""))) out.push(`bad sha256 for ${f.path}`);
    if (/[\\/]/.test(String(f.path || ""))) out.push(`path with a folder: ${f.path}`);
  }
  return out;
}

/**
 * Pair picked files with manifest entries by file name.
 * @param {object} manifest bundle.json
 * @param {{name:string}[]} files picked File-like objects (anything with .name)
 * @returns {{byRole: Record<string, any>, missing: string[], extra: string[]}}
 *   missing = browser-needed roles with no file (spikes.h5 and analysis are optional here)
 */
export function matchFiles(manifest, files) {
  const byName = new Map(files.map((f) => [f.name, f]));
  const byRole = {}, missing = [];
  for (const entry of manifest.files) {
    const f = byName.get(entry.path);
    if (f) byRole[entry.role] = f;
    else if (BROWSER_ROLES.includes(entry.role)) missing.push(entry.path);
  }
  const known = new Set(manifest.files.map((e) => e.path));
  const extra = files.map((f) => f.name).filter((n) => !known.has(n) && !n.endsWith(".bundle.json"));
  return { byRole, missing, extra };
}

/**
 * Check each provided file's size and sha256 against the manifest.
 * @param {object} manifest
 * @param {Record<string, ArrayBuffer>} buffers role -> bytes
 * @returns {Promise<{role:string, path:string, ok:boolean, reason?:string}[]>}
 */
export async function verifyBuffers(manifest, buffers) {
  const out = [];
  for (const entry of manifest.files) {
    const buf = buffers[entry.role];
    if (!buf) continue;
    if (buf.byteLength !== entry.bytes) { out.push({ role: entry.role, path: entry.path, ok: false, reason: `size ${buf.byteLength} != ${entry.bytes}` }); continue; }
    const h = await sha256Hex(buf);
    out.push(h === entry.sha256 ? { role: entry.role, path: entry.path, ok: true }
      : { role: entry.role, path: entry.path, ok: false, reason: "sha256 mismatch" });
  }
  return out;
}

// ── storage ──────────────────────────────────────────────────────────────────────────────────
// v1: bundles (one run per record). v2 adds assets (connectome files shared by every run).
const DB_NAME = "react-eeg-model-lab", DB_VERSION = 2, STORE = "bundles", ASSET_STORE = "assets";

function openDb() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      for (const name of [STORE, ASSET_STORE]) if (!req.result.objectStoreNames.contains(name)) req.result.createObjectStore(name);
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

export async function tx(mode, fn, store = STORE) {
  const db = await openDb();
  try {
    return await new Promise((resolve, reject) => {
      const t = db.transaction(store, mode);
      const req = fn(t.objectStore(store));
      t.oncomplete = () => resolve(req?.result ?? null);
      t.onerror = () => reject(t.error);
    });
  } finally { db.close(); }
}

/** Saved entry: { manifest, buffers: {role: ArrayBuffer}, verified: [...], attachedAt } keyed by the record's filename. */
export const saveBundle = (recordFilename, entry) => tx("readwrite", (s) => s.put(entry, recordFilename));
export const loadBundle = (recordFilename) => tx("readonly", (s) => s.get(recordFilename));
export const deleteBundle = (recordFilename) => tx("readwrite", (s) => s.delete(recordFilename));
export { ASSET_STORE };

/** A bundle may only be attached to the record imported from its own EDF. `record.sourceFile` is the
 *  picked file's name at import; records without it fall back to channel count and sample rate. */
export function bundleRecordProblems(manifest, record, edfHeader) {
  const edf = manifest?.files?.find((f) => f.role === "edf");
  if (!edf) return ["bundle has no edf file"];
  if (record?.sourceFile) {
    return record.sourceFile === edf.path ? [] : [`these run files are for ${edf.path}, but this record was imported from ${record.sourceFile}`];
  }
  const out = [];
  if (edfHeader && record?.channels != null && Number(record.channels) !== edfHeader.numSignals) out.push(`channel count ${edfHeader.numSignals} != record ${record.channels}`);
  if (edfHeader && record?.sampleRate != null && Number(record.sampleRate) !== edfHeader.sampleRate) out.push(`sample rate ${edfHeader.sampleRate} != record ${record.sampleRate}`);
  return out;
}
