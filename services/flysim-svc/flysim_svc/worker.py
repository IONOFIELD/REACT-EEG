# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""One process per simulation dt.

``FLYCNS_DT_MS`` is set before FLYCNS is imported. The parent never imports
``flycns.model``; this process does, after the variable is in the environment.
Stdout is handed to stderr so the parent's single ``{"port","token"}`` line
stays the only thing on stdout.
"""
from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path


class _Cancel:
    """Looks up a job id in the manager dict the worker inherited. ``Event`` cannot cross a queue."""

    def __init__(self, table, job_id: str):
        self.table = table
        self.job_id = job_id

    def is_set(self) -> bool:
        return bool(self.table.get(self.job_id))


def worker_main(dt_ms: float, job_queue, event_queue, data_dir, somata_manifest, cancelled) -> None:
    sys.stdout = sys.stderr
    os.environ["FLYCNS_DT_MS"] = "0.1" if abs(float(dt_ms) - 0.1) < 1e-9 else "0.05"
    flycns_root = os.environ.get("FLYCNS_ROOT")
    if flycns_root and flycns_root not in sys.path:
        sys.path.insert(0, flycns_root)
    svc_root = str(Path(__file__).resolve().parents[1])
    if svc_root not in sys.path:
        sys.path.insert(0, svc_root)

    from flysim_svc.engine import Cancelled

    try:
        if os.environ.get("FLYSIM_ENGINE") == "tests.fake_engine":
            import tests.fake_engine as backend
            provenance = backend.provenance()

            def run(request, cancel, on_progress):
                return backend.run_job(request, cancel, on_progress)
        else:
            from flysim_svc.engine import FlycnsRunner
            runner = FlycnsRunner(data_dir, somata_manifest)
            provenance = runner.provenance()
            run = runner.run_job
    except (Exception, SystemExit) as exc:
        event_queue.put({"kind": "fatal", "dtMs": float(dt_ms), "error": f"{type(exc).__name__}: {exc}"})
        return

    event_queue.put({"kind": "ready", "dtMs": float(dt_ms), "provenance": provenance})
    while True:
        message = job_queue.get()
        if message is None:
            return
        job_id = message["id"]
        cancel = _Cancel(cancelled, job_id)
        request = message["request"]
        if cancel is not None and cancel.is_set():
            event_queue.put({"kind": "cancelled", "id": job_id, "simulatedMs": 0.0})
            continue
        event_queue.put({"kind": "running", "id": job_id})
        try:
            def on_progress(fraction, simulated_ms, _id=job_id):
                event_queue.put({
                    "kind": "progress", "id": _id,
                    "progress": float(fraction), "simulatedMs": float(simulated_ms),
                })

            result = run(request, cancel, on_progress)
            if result.get("cancelled"):
                event_queue.put({
                    "kind": "cancelled", "id": job_id,
                    "simulatedMs": float(result.get("simulatedMs") or 0.0),
                })
            else:
                event_queue.put({"kind": "done", "id": job_id, "result": result})
        except Cancelled:
            event_queue.put({"kind": "cancelled", "id": job_id})
        except (Exception, SystemExit) as exc:
            traceback.print_exc(file=sys.stderr)
            event_queue.put({"kind": "error", "id": job_id, "error": f"{type(exc).__name__}: {exc}"[:2000]})
