// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Jayson Leach
// Thin client for the optional local research-embedding service
// (react-eeg-ml/). Not wired into the Review UI. The service speaks JSON on
// 127.0.0.1; this module only checks health and asks for an embedding.
//
// Embeddings are research features, not a diagnosis. The model card puts
// clinical decisions out of scope, and the weights (CC BY-NC 4.0) are not
// bundled with REACT EEG.

export const DEFAULT_ML_BASE_URL = "http://127.0.0.1:8766";

/**
 * @param {{ baseUrl?: string, fetchImpl?: typeof fetch }} [opts]
 */
export function createMlClient({ baseUrl = DEFAULT_ML_BASE_URL, fetchImpl = globalThis.fetch } = {}) {
  const root = String(baseUrl || DEFAULT_ML_BASE_URL).replace(/\/+$/, "");

  async function request(path, options) {
    if (typeof fetchImpl !== "function") {
      throw Object.assign(new Error("No fetch implementation available"), { code: "no-fetch" });
    }
    const res = await fetchImpl(root + path, options);
    const text = await res.text();
    let body = null;
    if (text) {
      try { body = JSON.parse(text); }
      catch { body = { error: "bad-json", message: text.slice(0, 200) }; }
    }
    if (!res.ok) {
      const message = (body && body.message) || `ML service responded ${res.status}`;
      const err = new Error(message);
      err.status = res.status;
      err.code = (body && body.error) || "http";
      err.body = body;
      throw err;
    }
    return body;
  }

  return {
    baseUrl: root,
    /** @returns {Promise<object>} */
    health() {
      return request("/health");
    },
    /**
     * @param {{ edfPath: string, channelLabels?: string[], windowSec?: number }} args
     * The path is read by the local service. This client does not upload samples.
     */
    async embed({ edfPath, channelLabels, windowSec } = {}) {
      if (!edfPath || typeof edfPath !== "string") {
        throw Object.assign(new Error("embed() needs a local edfPath"), { code: "bad-request" });
      }
      const payload = { edfPath };
      if (Array.isArray(channelLabels) && channelLabels.length) payload.channelLabels = channelLabels;
      if (Number.isFinite(windowSec)) payload.windowSec = windowSec;
      return request("/embed", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(payload),
      });
    },
  };
}
