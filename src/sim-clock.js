// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Jayson Leach
//
// C4 time-sync bus (contracts/schemas/c4-sim-clock.schema.json, sim-clock/1). One clock shared by
// every Model Lab view: the trace/raster side publishes as "trace", the 3D connectome as "3d".
// A subscriber ignores its own echoes and any message whose seq is not newer than the last one it
// saw from that source.

export const CLOCK_SCHEMA = "sim-clock/1";

export function createSimClock(initial = {}) {
  let state = { schemaVersion: CLOCK_SCHEMA, tSec: 0, playing: false, rate: 1, source: "trace", seq: 0, jobId: null, ...initial };
  const subs = new Set();
  const seqBySource = { trace: 0, "3d": 0 };
  return {
    get: () => state,
    /** Publish a change from `source`; returns the message sent. */
    publish(source, patch) {
      if (source !== "trace" && source !== "3d") throw new Error(`unknown clock source ${source}`);
      seqBySource[source] += 1;
      const msg = { ...state, ...patch, schemaVersion: CLOCK_SCHEMA, source, seq: seqBySource[source] };
      if (!(msg.tSec >= 0) || !(msg.rate > 0 && msg.rate <= 16)) throw new Error("clock: tSec must be >= 0 and rate in (0, 16]");
      state = msg;
      for (const fn of subs) fn(msg);
      return msg;
    },
    /** Subscribe as `self`; fn gets only messages from the other source, in seq order. */
    subscribe(self, fn) {
      const last = { trace: 0, "3d": 0 };
      const wrapped = (msg) => {
        if (msg.source === self || msg.seq <= last[msg.source]) return;
        last[msg.source] = msg.seq;
        fn(msg);
      };
      subs.add(wrapped);
      return () => subs.delete(wrapped);
    },
  };
}
