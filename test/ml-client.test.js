// The research-embedding client and its sidecar provenance. The service is not
// started here: fetch is replaced, so the suite never touches the network or a model.
import { describe, it, expect } from "vitest";
import { createMlClient, DEFAULT_ML_BASE_URL } from "../src/ml-client.js";
import { APP_VERSION, PIPELINE_VERSION, SCHEMA_VERSION } from "../src/version.js";
import {
  buildAnnotationSidecar, buildModelPredictionsBlock, parseAnnotationSidecar,
} from "../src/sidecar.js";

function mockFetch(handler) {
  const calls = [];
  const fetchImpl = async (url, options = {}) => {
    calls.push({ url, options });
    const result = await handler(url, options);
    const body = typeof result.body === "string" ? result.body : JSON.stringify(result.body);
    return {
      ok: result.status >= 200 && result.status < 300,
      status: result.status,
      async text() { return body; },
    };
  };
  return { fetchImpl, calls };
}

describe("createMlClient", () => {
  it("defaults to the loopback research service and strips a trailing slash", () => {
    const client = createMlClient({ baseUrl: "http://127.0.0.1:8766/", fetchImpl: async () => ({ ok: true, status: 200, text: async () => "null" }) });
    expect(DEFAULT_ML_BASE_URL).toBe("http://127.0.0.1:8766");
    expect(client.baseUrl).toBe("http://127.0.0.1:8766");
  });

  it("health() GETs /health and returns the payload", async () => {
    const { fetchImpl, calls } = mockFetch(async () => ({
      status: 200,
      body: {
        ok: true,
        loaded: true,
        researchOnly: true,
        notDiagnostic: true,
        modelId: "facebook/universal-brain-tiny",
        weightsLicense: "CC-BY-NC-4.0",
        weightsBundled: false,
        host: "127.0.0.1",
      },
    }));
    const health = await createMlClient({ fetchImpl }).health();
    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe("http://127.0.0.1:8766/health");
    expect(calls[0].options?.method).toBeUndefined();
    expect(health.researchOnly).toBe(true);
    expect(health.weightsBundled).toBe(false);
    expect(health.modelId).toBe("facebook/universal-brain-tiny");
  });

  it("embed() POSTs the local path and labels, and does not send sample values", async () => {
    const { fetchImpl, calls } = mockFetch(async () => ({
      status: 200,
      body: { shape: [7, 192], embeddings: [[0.1, 0.2]], keptChannels: ["Fp1"] },
    }));
    const client = createMlClient({ fetchImpl });
    const res = await client.embed({
      edfPath: "/data/MAT-S00-rest.edf",
      channelLabels: ["EEG Fp1", "EEG Fp2"],
    });
    expect(res.shape).toEqual([7, 192]);
    const sent = JSON.parse(calls[0].options.body);
    expect(calls[0].url).toBe("http://127.0.0.1:8766/embed");
    expect(calls[0].options.method).toBe("POST");
    expect(sent).toEqual({
      edfPath: "/data/MAT-S00-rest.edf",
      channelLabels: ["EEG Fp1", "EEG Fp2"],
    });
    expect(sent.samples).toBeUndefined();
    expect(sent.channelData).toBeUndefined();
  });

  it("surfaces a bipolar rejection without throwing away the service message", async () => {
    const { fetchImpl } = mockFetch(async () => ({
      status: 422,
      body: {
        error: "bipolar",
        message: "This recording is bipolar or derived-only: its EEG labels are differences such as FP1-F7.",
      },
    }));
    const client = createMlClient({ fetchImpl });
    await expect(client.embed({ edfPath: "/data/chb.edf" })).rejects.toMatchObject({
      code: "bipolar",
      status: 422,
    });
  });

  it("refuses to call embed without a path", async () => {
    const client = createMlClient({ fetchImpl: async () => { throw new Error("should not be called"); } });
    await expect(client.embed({})).rejects.toMatchObject({ code: "bad-request" });
  });
});

describe("model prediction provenance", () => {
  const sample = [{ id: 1, time: 1.0, duration: 0.5, type: "Spike", channel: -1 }];

  it("leaves annotation sidecars unchanged unless a block is passed", () => {
    const sc = buildAnnotationSidecar(sample, "file.edf");
    expect(sc.modelPredictions).toBeUndefined();
    expect(sc.schemaVersion).toBe(SCHEMA_VERSION);
    expect(sc.pipelineVersion).toBe(PIPELINE_VERSION);
    expect(sc.appVersion).toBe(APP_VERSION);
  });

  it("stamps app versions on the research block and round-trips it", () => {
    const block = buildModelPredictionsBlock({
      modelId: "facebook/universal-brain-tiny",
      revision: "666e42d5bd724131ad33e6d50315abd2fe0b6d8b",
      weightsLicense: "CC-BY-NC-4.0",
      mlPipelineVersion: "react-eeg-ml-0.1.0",
      embeddingShape: [7, 192],
      channelCount: 19,
      windowSec: 8,
      createdAt: "2026-12-10T00:00:00.000Z",
    });
    expect(block).toMatchObject({
      kind: "react-eeg-model-predictions",
      researchOnly: true,
      notDiagnostic: true,
      schemaVersion: SCHEMA_VERSION,
      pipelineVersion: PIPELINE_VERSION,
      appVersion: APP_VERSION,
      weightsLicense: "CC-BY-NC-4.0",
      embeddingShape: [7, 192],
      channelCount: 19,
    });
    const sc = buildAnnotationSidecar(sample, "file.edf", { modelPredictions: block });
    const parsed = parseAnnotationSidecar(JSON.stringify(sc));
    expect(parsed.annotations).toEqual(sample);
    expect(parsed.modelPredictions).toEqual(block);
  });

  it("does not invent a block when parsing an ordinary annotation sidecar", () => {
    const parsed = parseAnnotationSidecar(JSON.stringify(buildAnnotationSidecar(sample, "file.edf")));
    expect(parsed.modelPredictions).toBeUndefined();
  });
});
