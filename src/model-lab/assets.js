// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Jayson Leach
//
// Connectome assets for Model Lab's 3D view: the C3 manifest (assets/2) and somata.bin that WP3
// (services/fly-assets) builds once per machine. Shared by every run, so they are attached once and
// kept in Model Lab's own IndexedDB (store "assets"). Parsing somata.bin belongs to WP4
// (connectome3d/somata.js); this module checks the files and that a run's units point at the right rows.
import { sha256Hex, tx, ASSET_STORE } from "./bundle.js";

export const ASSET_KEY = "c3";

/** Problems with a C3 manifest that Model Lab relies on (the full schema is enforced by WP3's builder). */
export function c3ManifestProblems(m) {
  const out = [];
  if (!m || typeof m !== "object") return ["not a JSON object"];
  if (m.schemaVersion !== "assets/2") out.push(`schemaVersion ${m.schemaVersion ?? "missing"} (need assets/2)`);
  if (m.dataset !== "male-cns:v1.0") out.push(`dataset ${m.dataset ?? "missing"} (need male-cns:v1.0)`);
  const s = m.somata;
  if (!s || s.path !== "somata.bin" || !Number.isInteger(s.bytes) || !/^[0-9a-f]{64}$/.test(s.sha256 ?? "")) out.push("somata entry needs path somata.bin, bytes and sha256");
  if (!/^[0-9a-f]{64}$/.test(m.assetsManifestDigest ?? "")) out.push("assetsManifestDigest missing");
  return out;
}

/** somata.bin must be the exact file the manifest describes. */
export async function somataFileProblems(manifest, buf) {
  const want = manifest.somata;
  if (buf.byteLength !== want.bytes) return [`somata.bin is ${buf.byteLength} bytes, manifest says ${want.bytes}`];
  const got = await sha256Hex(buf);
  return got === want.sha256 ? [] : ["somata.bin sha256 does not match the manifest"];
}

/** Every recorded unit with a somaIndex must land on its own bodyId. A mismatch means the run was made
 *  against other assets: drawing it would put spikes on the wrong cells. `bodyIds` is the parsed
 *  somata bodyId column (BigUint64Array or array of numbers/bigints). */
export function somaMappingProblems(units, bodyIds) {
  let bad = 0, missing = 0, first = null;
  for (const u of units) {
    if (u.somaIndex == null) { missing += 1; continue; }
    const at = u.somaIndex < bodyIds.length ? BigInt(bodyIds[u.somaIndex]) : null;
    if (at !== BigInt(u.bodyId)) { bad += 1; first ??= u; }
  }
  const out = bad ? [`${bad} unit(s) point at another cell's soma (first: bodyId ${first.bodyId}, somaIndex ${first.somaIndex}); these assets are not the ones the run used`] : [];
  return { problems: out, noSoma: missing };
}

export const saveAssets = (entry) => tx("readwrite", (s) => s.put(entry, ASSET_KEY), ASSET_STORE);
export const loadAssets = () => tx("readonly", (s) => s.get(ASSET_KEY), ASSET_STORE);
export const deleteAssets = () => tx("readwrite", (s) => s.delete(ASSET_KEY), ASSET_STORE);
