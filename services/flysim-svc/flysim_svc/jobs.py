# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""In-memory job table and one worker process per dt (0.1 ms and 0.05 ms).

Finished jobs keep their spike arrays in this process until the service exits. A long-lived
server that runs many whole-CNS jobs will need an eviction rule; there isn't one yet.
"""
from __future__ import annotations

import multiprocessing as mp
import queue
import secrets
import threading

from flysim_svc.worker import worker_main


class Job:
    def __init__(self, job_id: str, request: dict):
        self.id = job_id
        self.request = request
        self.state = "queued"
        self.progress = 0.0
        self.simulated_ms = 0.0
        self.error = None
        self.units = None
        self.spike_unit = None
        self.spike_t_s = None
        self.edges = None
        self.sim = None
        self.provenance = None

    def status(self) -> dict:
        body = {
            "schemaVersion": "sim-job/1",
            "jobId": self.id,
            "state": self.state,
            "progress": float(self.progress),
            "simulatedMs": float(self.simulated_ms),
            "error": self.error,
        }
        prov = self.provenance or {}
        sha, model = prov.get("flycnsSha"), prov.get("modelHash")
        if sha and model:
            body["provenance"] = {
                "flycnsSha": sha,
                "modelHash": model,
                "dataManifestDigest": prov.get("dataManifestDigest"),
            }
        return body


class JobManager:
    def __init__(self, data_dir: str | None, somata_manifest: str | None):
        self.data_dir = data_dir
        self.somata_manifest = somata_manifest
        self.ctx = mp.get_context("spawn")
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()
        self.queues: dict[float, object] = {}
        self.procs: dict[float, mp.process.BaseProcess] = {}
        self.provenance: dict[float, dict] = {}
        self._mp = self.ctx.Manager()
        self.cancelled = self._mp.dict()
        self.event_q = self.ctx.Queue()
        self._closed = False
        self.listener = threading.Thread(target=self._listen, name="flysim-events", daemon=True)
        self.listener.start()

    def close(self) -> None:
        self._closed = True
        for job_queue in list(self.queues.values()):
            try:
                job_queue.put(None)
            except Exception:
                pass
        for proc in list(self.procs.values()):
            proc.join(timeout=2)
            if proc.is_alive():
                proc.terminate()
        try:
            self.event_q.put(None)
        except Exception:
            pass
        try:
            self._mp.shutdown()
        except Exception:
            pass

    def submit(self, request: dict) -> str:
        job_id = "job_" + secrets.token_hex(4)
        job = Job(job_id, request)
        dt = float(request["dtMs"])
        self.cancelled[job_id] = False
        with self.lock:
            job.provenance = self.provenance.get(dt)
            self.jobs[job_id] = job
        self._ensure_worker(dt)
        self.queues[dt].put({"id": job_id, "request": request})
        return job_id

    def _ensure_worker(self, dt: float) -> None:
        proc = self.procs.get(dt)
        if proc is not None and proc.is_alive():
            return
        if dt not in self.queues:
            self.queues[dt] = self.ctx.Queue()
        proc = self.ctx.Process(
            target=worker_main,
            name=f"flysim-dt-{dt}",
            args=(dt, self.queues[dt], self.event_q, self.data_dir, self.somata_manifest, self.cancelled),
            daemon=True,
        )
        proc.start()
        self.procs[dt] = proc

    def cancel(self, job_id: str) -> Job:
        job = self.get(job_id)
        if job.state in ("done", "error", "cancelled"):
            return job
        self.cancelled[job_id] = True
        return job

    def get(self, job_id: str) -> Job:
        with self.lock:
            job = self.jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def _listen(self) -> None:
        while not self._closed:
            self._fail_jobs_of_dead_workers()
            try:
                message = self.event_q.get(timeout=0.5)
            except queue.Empty:
                continue
            if message is None:
                return
            self._apply(message)

    def _fail_jobs_of_dead_workers(self) -> None:
        """A worker that dies mid-job (oom, kill) never sends an error. Mark those jobs failed.

        ``_ensure_worker`` starts a replacement on the next submit. A ``done`` that was already
        queued still wins: the process can exit after the result is on the event queue.
        """
        with self.lock:
            for dt, proc in self.procs.items():
                if proc.is_alive():
                    continue
                text = f"worker exited (code {proc.exitcode})"
                for job in self.jobs.values():
                    if abs(float(job.request["dtMs"]) - float(dt)) < 1e-9 and job.state in ("queued", "running"):
                        job.state = "error"
                        job.error = text

    def _apply(self, message: dict) -> None:
        kind = message["kind"]
        with self.lock:
            if kind == "ready":
                dt = float(message["dtMs"])
                self.provenance[dt] = message["provenance"]
                for job in self.jobs.values():
                    if float(job.request["dtMs"]) == dt and job.provenance is None:
                        job.provenance = message["provenance"]
                return
            if kind == "fatal":
                dt = float(message["dtMs"])
                text = message["error"]
                for job in self.jobs.values():
                    if float(job.request["dtMs"]) == dt and job.state in ("queued", "running"):
                        job.state = "error"
                        job.error = text
                return
            job = self.jobs.get(message.get("id"))
            if job is None:
                return
            # A result already on the queue is the job's outcome, even if the worker then exited
            # and the watchdog marked the job failed before this message was read.
            if kind == "done" and job.state == "error" and (job.error or "").startswith("worker exited"):
                pass
            elif job.state in ("done", "cancelled", "error"):
                return
            if kind == "running":
                job.state = "running"
                if job.provenance is None:
                    job.provenance = self.provenance.get(float(job.request["dtMs"]))
            elif kind == "progress":
                job.progress = min(1.0, max(0.0, float(message["progress"])))
                job.simulated_ms = float(message["simulatedMs"])
                if job.state == "queued":
                    job.state = "running"
            elif kind == "done":
                result = message["result"]
                job.units = result["units"]
                job.spike_unit = result["spike_unit"]
                job.spike_t_s = result["spike_t_s"]
                job.edges = result["edges"]
                job.sim = result["sim"]
                job.progress = 1.0
                job.simulated_ms = float(result.get("simulatedMs", job.request["durationMs"]))
                job.error = None
                job.state = "done"
            elif kind == "cancelled":
                job.state = "cancelled"
                job.error = None
                if "simulatedMs" in message:
                    job.simulated_ms = float(message["simulatedMs"])
            elif kind == "error":
                job.state = "error"
                job.error = message["error"]
