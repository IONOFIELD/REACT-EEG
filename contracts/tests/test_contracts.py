# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Contract checks (M0): every schema is a valid draft 2020-12 schema, every example validates
against the definition index.json names, and known-bad payloads are rejected.

Run:  python -m pytest contracts/tests -q      (needs: jsonschema>=4.18)
"""
import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in (ROOT / "schemas").glob("*.json")}
INDEX = json.loads((ROOT / "examples" / "index.json").read_text(encoding="utf-8"))


def validator(schema_file, definition=None):
    schema = SCHEMAS[schema_file]
    if definition:
        schema = {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": f"#/$defs/{definition}"}
    return Draft202012Validator(schema)


def example(name):
    return json.loads((ROOT / "examples" / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", sorted(SCHEMAS))
def test_schema_is_valid(name):
    Draft202012Validator.check_schema(SCHEMAS[name])


def test_every_example_is_indexed():
    on_disk = {p.name for p in (ROOT / "examples").glob("*.json")} - {"index.json"}
    assert on_disk == {e["example"] for e in INDEX}


@pytest.mark.parametrize("entry", INDEX, ids=lambda e: e["example"])
def test_example_validates(entry):
    errors = list(validator(entry["schema"], entry["def"]).iter_errors(example(entry["example"])))
    assert not errors, [e.message for e in errors]


BAD = [
    # (schema, def, example, mutation, why)
    ("c1-sim.schema.json", "jobRequest", "c1-job-request.json", lambda d: d.update(schemaVersion="sim-job/2"), "unknown version"),
    ("c1-sim.schema.json", "jobRequest", "c1-job-request.json", lambda d: d.pop("stimulus"), "custom without stimulus"),
    ("c1-sim.schema.json", "jobRequest", "c1-job-request.json", lambda d: d.update(dtMs=0.2), "dt FLYCNS never ran"),
    ("c1-sim.schema.json", "jobRequest", "c1-job-request.json", lambda d: d["stimulus"].pop("types"), "stimulus selects nothing"),
    ("c1-sim.schema.json", "jobRequest", "c1-job-request.json", lambda d: d["record"].pop("roi"), "roi mode without rois"),
    ("c1-sim.schema.json", "jobStatus", "c1-job-status.json", lambda d: d.update(progress=1.5), "progress > 1"),
    ("c1-sim.schema.json", "units", "c1-units.json", lambda d: d[0].pop("somaIndex"), "unit without somaIndex"),
    ("c1-sim.schema.json", "embedRequest", "c1ml-embed-request.json", lambda d: d.update(windowSec=10), "UBM windows are 8 s"),
    ("c2-sim-sidecar.schema.json", None, "c2-sim-sidecar.json", lambda d: d["simulation"].update(kind="RECORDED"), "not marked SIMULATED"),
    ("c2-sim-sidecar.schema.json", None, "c2-sim-sidecar.json", lambda d: d["simulation"].pop("notice"), "no proxy notice"),
    ("c2-sim-sidecar.schema.json", None, "c2-sim-sidecar.json", lambda d: d["simulation"]["channels"][0].update(label="GNG"), "label without ROI prefix"),
    ("c2-sim-sidecar.schema.json", None, "c2-sim-sidecar.json", lambda d: d["simulation"]["channels"][0].update(label="ROI ABCDEFGHIJKLM"), "label over 16 chars"),
    ("c3-assets.schema.json", "manifest", "c3-manifest.json", lambda d: d["transform"].update(scale=0.004), "wrong voxel size"),
    ("c3-assets.schema.json", "manifest", "c3-manifest.json", lambda d: d["somata"]["blocks"][1].update(dtype="float64"), "dtype not allowed"),
    ("c3-assets.schema.json", "manifest", "c3-manifest.json", lambda d: d.update(schemaVersion="assets/1"), "old assets/1 version"),
    ("c3-assets.schema.json", "manifest", "c3-manifest.json", lambda d: d.update(dataManifestDigest=d.pop("assetsManifestDigest")), "old digest name"),
    ("c3-assets.schema.json", "manifest", "c3-manifest.json", lambda d: d["transform"].update(axes="+x+y+z"), "other axis order"),
    ("c3-assets.schema.json", "manifest", "c3-manifest.json", lambda d: d["transform"].pop("check"), "transform without check point"),
    ("c3-assets.schema.json", "synapses", "c3-synapses.json", lambda d: d.update(schemaVersion="assets/1"), "synapses at assets/1"),
    ("c4-sim-clock.schema.json", None, "c4-clock.json", lambda d: d.update(source="both"), "unknown source"),
    ("c4-sim-clock.schema.json", None, "c4-clock.json", lambda d: d.pop("seq"), "no seq"),
    ("c1-sim.schema.json", "jobRequest", "c1-job-request-loom.json", lambda d: d["stimulus"]["trials"].append({"onMs": 1}), "trial without offMs"),
    ("c1-sim.schema.json", "jobRequest", "c1-job-request-loom.json", lambda d: d["stimulus"].update(trials=[]), "empty trials"),
    ("c1-sim.schema.json", "jobRequest", "c1-job-request-loom.json", lambda d: d["stimulus"]["schedule"].pop("source"), "schedule without source"),
    ("c1-sim.schema.json", "jobStatus", "c1-job-status.json", lambda d: d["provenance"].update(modelHash="abc"), "short model hash"),
    ("c1-sim.schema.json", "exportRequest", "c1-export-request.json", lambda d: d.pop("reactVersions"), "export without versions"),
    ("c1-sim.schema.json", "exportRequest", "c1-export-request.json", lambda d: d["roiSynapses"][0].update(pre=-1), "negative synapse count"),
    ("c1-sim.schema.json", "exportRequest", "c1-export-request.json", lambda d: d.update(roiSynapses=[]), "empty roiSynapses"),
]


@pytest.mark.parametrize("schema,definition,name,mutate,why", BAD, ids=[b[-1] for b in BAD])
def test_bad_payload_rejected(schema, definition, name, mutate, why):
    d = copy.deepcopy(example(name))
    mutate(d)
    assert list(validator(schema, definition).iter_errors(d)), f"accepted a payload with: {why}"


# ── C3 arithmetic JSON Schema cannot express ─────────────────────────────────────────────────────
DTYPE_BYTES = {"float32": 4, "uint8": 1, "uint16": 2, "uint32": 4, "uint64": 8, "int32": 4}
AXIS = {"x": 0, "y": 1, "z": 2}


def somata_problems(manifest):
    """[] if somata.blocks fit in somata.bytes, are aligned, do not overlap and agree on N."""
    som, out = manifest["somata"], []
    spans = []
    for b in som["blocks"]:
        size = DTYPE_BYTES[b["dtype"]]
        if b["offset"] % size:
            out.append(f"{b['name']} offset {b['offset']} not aligned to {size}")
        spans.append((b["offset"], b["offset"] + b["count"] * b["components"] * size, b["name"]))
    spans.sort()
    for (s0, e0, n0), (s1, _, n1) in zip(spans, spans[1:]):
        if s1 < e0:
            out.append(f"{n0} and {n1} overlap")
    if spans and som["bytes"] < spans[-1][1]:
        out.append(f"bytes {som['bytes']} < end of last block {spans[-1][1]}")
    if len({b["count"] for b in som["blocks"]}) != 1:
        out.append("blocks disagree on N")
    want = {"xyz": ("float32", 3), "bodyId": ("uint64", 1), "superclassIdx": ("uint8", 1)}
    for b in som["blocks"]:
        if (b["dtype"], b["components"]) != want[b["name"]]:
            out.append(f"{b['name']} must be {want[b['name']]}")
    return out


def to_scene(voxel, transform):
    """scene_um = axes(voxel * scale) - offset; offset in scene µm, applied after the permutation."""
    um = [v * transform["scale"] for v in voxel]
    ax = transform["axes"]
    scene = [(1 if ax[i] == "+" else -1) * um[AXIS[ax[i + 1]]] for i in (0, 2, 4)]
    return [p - o for p, o in zip(scene, transform["offset"])]


def transform_problems(manifest):
    t = manifest["transform"]
    got = to_scene(t["check"]["voxel"], t)
    if max(abs(a - b) for a, b in zip(got, t["check"]["sceneUm"])) > 1e-6:
        return [f"check.sceneUm {t['check']['sceneUm']} != axes(voxel*scale) - offset = {got}"]
    return []


def test_example_manifest_arithmetic():
    m = example("c3-manifest.json")
    assert somata_problems(m) == []
    assert transform_problems(m) == []


def test_formula_on_a_hand_worked_point():
    # (50000, 30000, 20000) vox -> (400, 240, 160) µm -> +x-z+y -> (400, -160, 240) -> minus (300, 200, 150)
    t = {"scale": 0.008, "axes": "+x-z+y", "offset": [300.0, 200.0, 150.0]}
    assert to_scene([50000, 30000, 20000], t) == pytest.approx([100.0, -360.0, 90.0])


ARITH_BAD = [
    (lambda m: m["somata"].update(bytes=32), "< end of last block"),                       # the old example's error
    (lambda m: m["somata"]["blocks"][1].update(offset=28), "not aligned"),
    (lambda m: m["somata"]["blocks"][2].update(offset=30), "overlap"),
    (lambda m: m["somata"]["blocks"][2].update(count=3), "disagree on N"),
    (lambda m: m["somata"]["blocks"][1].update(dtype="uint32"), "must be"),
]


@pytest.mark.parametrize("mutate,msg", ARITH_BAD, ids=[b[1] for b in ARITH_BAD])
def test_bad_somata_layout_caught(mutate, msg):
    m = copy.deepcopy(example("c3-manifest.json"))
    mutate(m)
    assert any(msg in p for p in somata_problems(m)), somata_problems(m)


@pytest.mark.parametrize("mutate", [
    lambda t: t.update(offset=[150.0, 200.0, 300.0]),                            # offset in source order
    lambda t: t["check"].update(sceneUm=[100.0, 360.0, 90.0]),                    # sign of the flipped axis
    lambda t: t["check"].update(sceneUm=[-200.0, -560.0, -60.0]),                 # offset added in voxel/source frame
])
def test_bad_transform_check_caught(mutate):
    m = copy.deepcopy(example("c3-manifest.json"))
    mutate(m["transform"])
    assert transform_problems(m)


# ── C5: arithmetic JSON Schema cannot express ────────────────────────────────────────────────────
C5 = "c5-sim-analysis.schema.json"
BUNDLE_REQUIRED = {"edf", "spikes-h5", "spikes-bin", "units", "sidecar"}


def stimulus_problems(stim, duration_ms=None):
    """Trials in order, non-overlapping, each on < off, first trial = onMs/offMs, last off <= duration."""
    out = []
    trials = stim.get("trials")
    if not trials:
        return out
    if (trials[0]["onMs"], trials[0]["offMs"]) != (stim["onMs"], stim["offMs"]):
        out.append("trials[0] differs from onMs/offMs")
    for i, t in enumerate(trials):
        if t["onMs"] >= t["offMs"]:
            out.append(f"trial {i} on >= off")
        if i and t["onMs"] < trials[i - 1]["offMs"]:
            out.append(f"trial {i} overlaps or precedes trial {i - 1}")
    if duration_ms is not None and trials[-1]["offMs"] > duration_ms:
        out.append("last trial ends after durationMs")
    return out


def _psth_problems(p, label="psth"):
    out = []
    if p["baselineMs"][0] >= p["baselineMs"][1]:
        out.append(f"{label} baseline start >= end")
    for g in p["groups"]:
        if len(g["rateHz"]) != p["nBins"]:
            out.append(f"{label} group {g['key']} has {len(g['rateHz'])} bins, nBins {p['nBins']}")
    if len({g["key"] for g in p["groups"]}) != len(p["groups"]):
        out.append(f"{label} group keys repeat")
    return out


def analysis_problems(a):
    out = []
    p = a.get("psth")
    if p:
        out += _psth_problems(p)
        if p["tStartMs"] < 0:
            out.append("whole-run psth starts before t = 0")
    tr = a.get("trials")
    if tr:
        tp = tr["psth"]
        out += _psth_problems(tp, "trials psth")
        if len(tr["onsetsMs"]) != tr["nTrials"]:
            out.append("onsetsMs length != nTrials")
        if any(b <= a_ for a_, b in zip(tr["onsetsMs"], tr["onsetsMs"][1:])):
            out.append("trial onsets not ascending")
        if abs(tp["tStartMs"] + tr["preMs"]) > 1e-9:
            out.append("trials psth tStartMs != -preMs")
        if abs(tp["nBins"] * tp["binMs"] - (tr["preMs"] + tr["postMs"])) > 1e-6:
            out.append("trials psth bins do not cover preMs + postMs")
        if tr["latency"]["stimulusOnMs"] != 0:
            out.append("trials latency is not measured from onset 0")
    lat = a.get("latency")
    if lat and lat["rule"]["baselineMs"][0] >= lat["rule"]["baselineMs"][1]:
        out.append("latency baseline start >= end")
    c = a.get("cascade")
    if c:
        hop = {n["bodyId"]: n["hop"] for n in c["nodes"]}
        if len(hop) != len(c["nodes"]):
            out.append("cascade node repeats")
        for s in c["stimulated"]:
            if hop.get(s) != 0:
                out.append(f"stimulated {s} is not a hop-0 node")
        for e in c["edges"]:
            if e["pre"] not in hop or e["post"] not in hop:
                out.append(f"edge {e['pre']}->{e['post']} references a missing node")
            elif hop[e["post"]] > hop[e["pre"]] + 1:
                out.append(f"edge {e['pre']}->{e['post']} jumps more than one hop")
        if any(h > c["maxHops"] for h in hop.values()):
            out.append("a node exceeds maxHops")
    pop = a.get("population")
    if pop:
        if len(pop["explainedVariance"]) != pop["components"]:
            out.append("explainedVariance length != components")
        if sum(pop["explainedVariance"]) > 1 + 1e-9:
            out.append("explainedVariance sums above 1")
        for cond in pop["conditions"]:
            if any(len(pt) != pop["components"] for pt in cond["trajectory"]):
                out.append(f"trajectory {cond['label']} point length != components")
    return out


def checks_problems(c):
    out = []
    ids = [k["id"] for k in c["checks"]]
    if len(set(ids)) != len(ids):
        out.append("check ids repeat")

    def count(items):
        return {"scored": len(items), **{v: sum(k["verdict"] == v for k in items) for v in ("pass", "fail", "unresolved")}}
    t = c["totals"]
    if {k: t[k] for k in ("scored", "pass", "fail", "unresolved")} != count(c["checks"]):
        out.append("totals do not match the checks")
    if t["independent"] != count([k for k in c["checks"] if k["independent"]]):
        out.append("independent totals do not match")
    src = (c.get("source") or {}).get("modelHash")
    for k in c["checks"]:
        if src and k.get("runRef") and k["runRef"]["modelHash"] != src:
            out.append(f"check {k['id']} runRef.modelHash differs from source.modelHash (use the model-only hash; the per-benchmark hash goes in registration)")
    return out


def bundle_problems(b):
    out = []
    roles = [f["role"] for f in b["files"]]
    for r in sorted(BUNDLE_REQUIRED - set(roles)):
        out.append(f"missing role {r}")
    for r in set(roles):
        if roles.count(r) > 1:
            out.append(f"role {r} listed twice")
    paths = [f["path"] for f in b["files"]]
    if len(set(paths)) != len(paths):
        out.append("paths repeat")
    for pth in paths:
        if not pth.startswith(b["name"] + "."):
            out.append(f"{pth} does not start with the bundle name")
    return out


def test_c5_examples_arithmetic():
    assert analysis_problems(example("c5-analysis.json")) == []
    assert checks_problems(example("c5-checks.json")) == []
    assert bundle_problems(example("c5-bundle.json")) == []
    assert analysis_problems(example("c5-analysis-trials.json")) == []


def test_stimulus_trials_arithmetic():
    loom = example("c1-job-request-loom.json")
    assert stimulus_problems(loom["stimulus"], loom["durationMs"]) == []
    assert stimulus_problems(example("c2-sim-sidecar.json")["simulation"]["stimulus"]) == []


@pytest.mark.parametrize("mutate,msg", [
    (lambda s: s["trials"][0].update(onMs=310), "trials[0] differs"),
    (lambda s: s["trials"][1].update(onMs=350), "overlaps"),
    (lambda s: s["trials"].reverse(), "overlaps"),
    (lambda s: s["trials"][2].update(onMs=1700, offMs=1690), "on >= off"),
    (lambda s: s["trials"][2].update(offMs=2400), "after durationMs"),
], ids=["first-trial", "overlap", "order", "on>=off", "past-duration"])
def test_bad_trials_caught(mutate, msg):
    loom = copy.deepcopy(example("c1-job-request-loom.json"))
    mutate(loom["stimulus"])
    assert any(msg in p for p in stimulus_problems(loom["stimulus"], loom["durationMs"]))


C5_BAD = [
    ("analysis", "c5-analysis.json", lambda d: d.update(schemaVersion="sim-analysis/2"), "analysis version"),
    ("analysis", "c5-analysis.json", lambda d: d.update(kind="RECORDED"), "analysis not SIMULATED"),
    ("analysis", "c5-analysis.json", lambda d: d["psth"].update(grouping="lobe"), "unknown grouping"),
    ("analysis", "c5-analysis.json", lambda d: d["latency"]["rule"].update(kind="half-max"), "unknown latency rule"),
    ("analysis", "c5-analysis.json", lambda d: d["cascade"]["edges"][0].update(sign=0), "edge sign 0"),
    ("analysis", "c5-analysis.json", lambda d: d["population"].update(components=0), "zero components"),
    ("analysis", "c5-analysis-trials.json", lambda d: d["trials"].update(nTrials=1), "one trial is not trial-aligned"),
    ("analysis", "c5-analysis-trials.json", lambda d: d["trials"].pop("preMs"), "trials without preMs"),
    ("checks", "c5-checks.json", lambda d: d["checks"][0].update(verdict="maybe"), "unknown verdict"),
    ("checks", "c5-checks.json", lambda d: d["checks"][0].pop("citation"), "check without citation"),
    ("checks", "c5-checks.json", lambda d: d["checks"][0]["citation"].update(url="http://x.org"), "citation url not https"),
    ("bundle", "c5-bundle.json", lambda d: d.update(name="run-1"), "bundle name off convention"),
    ("bundle", "c5-bundle.json", lambda d: d["files"][0].update(path="sub/x.edf"), "path with a folder"),
    ("bundle", "c5-bundle.json", lambda d: d["provenance"].update(dtMs=0.2), "dt FLYCNS never ran"),
    ("bundle", "c5-bundle.json", lambda d: d.update(kind="CLINICAL"), "bundle not SIMULATED"),
]


@pytest.mark.parametrize("definition,name,mutate,why", C5_BAD, ids=[b[-1] for b in C5_BAD])
def test_c5_bad_payload_rejected(definition, name, mutate, why):
    d = copy.deepcopy(example(name))
    mutate(d)
    assert list(validator(C5, definition).iter_errors(d)), f"accepted a payload with: {why}"


C5_ARITH_BAD = [
    ("c5-analysis.json", analysis_problems, lambda d: d["psth"]["groups"][0]["rateHz"].pop(), "bins"),
    ("c5-analysis.json", analysis_problems, lambda d: d["cascade"]["edges"].append({"pre": 10001, "post": 99, "synapses": 1, "sign": 1}), "missing node"),
    ("c5-analysis.json", analysis_problems, lambda d: d["cascade"]["nodes"][0].update(hop=1), "not a hop-0 node"),
    ("c5-analysis.json", analysis_problems, lambda d: d["cascade"]["nodes"][3].update(hop=2) or d["cascade"]["edges"].append({"pre": 10001, "post": 5813105172, "synapses": 3, "sign": 1}), "jumps more than one hop"),
    ("c5-analysis.json", analysis_problems, lambda d: d["population"]["explainedVariance"].append(0.1), "explainedVariance length"),
    ("c5-analysis.json", analysis_problems, lambda d: d["psth"].update(tStartMs=-5), "before t = 0"),
    ("c5-analysis-trials.json", analysis_problems, lambda d: d["trials"]["onsetsMs"].pop(), "onsetsMs length"),
    ("c5-analysis-trials.json", analysis_problems, lambda d: d["trials"]["onsetsMs"].reverse(), "not ascending"),
    ("c5-analysis-trials.json", analysis_problems, lambda d: d["trials"]["psth"].update(tStartMs=0), "!= -preMs"),
    ("c5-analysis-trials.json", analysis_problems, lambda d: d["trials"].update(postMs=250), "do not cover"),
    ("c5-analysis-trials.json", analysis_problems, lambda d: d["trials"]["latency"].update(stimulusOnMs=300), "onset 0"),
    ("c5-analysis-trials.json", analysis_problems, lambda d: d["trials"]["psth"]["groups"][1]["rateHz"].pop(), "trials psth group GF"),
    ("c5-checks.json", checks_problems, lambda d: d["totals"].update({"pass": 2}), "totals do not match"),
    ("c5-checks.json", checks_problems, lambda d: d["checks"][1].update(independent=True), "independent totals"),
    ("c5-checks.json", checks_problems, lambda d: d["checks"][0]["runRef"].update(modelHash="3a46de67" + "0" * 56), "differs from source.modelHash"),
    ("c5-bundle.json", bundle_problems, lambda d: d["files"].pop(2), "missing role spikes-bin"),
    ("c5-bundle.json", bundle_problems, lambda d: d["files"].append(dict(d["files"][0])), "listed twice"),
]


@pytest.mark.parametrize("name,check,mutate,msg", C5_ARITH_BAD, ids=[b[-1] for b in C5_ARITH_BAD])
def test_c5_bad_arithmetic_caught(name, check, mutate, msg):
    d = copy.deepcopy(example(name))
    mutate(d)
    assert any(msg in p for p in check(d)), check(d)
