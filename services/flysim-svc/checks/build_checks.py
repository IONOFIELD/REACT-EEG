# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Build services/flysim-svc/checks/checks.json from a FLYCNS checkout.

Reads generation-5 bench outputs the way benchmarks/summarize.py does: every
results/*/report.json, scored checks only (a null check value is reported, not
scored). Roles come from flycns/calibration.py. Pass rules come from the
registration file the report names. source.modelHash and every runRef.modelHash
are FLYCNS's registry.model_state of MODEL_FILES only (no benchmark script),
line endings normalised, at the pinned tree. check.registration holds that
benchmark's registration file and its script-inclusive hash.

The headline totals are FLYCNS's, from results/SUITE.md at bbc931c. If the
extracted verdicts do not add up to those totals, this script raises and
writes nothing.

    python build_checks.py --flycns /path/to/FLYCNS [--out checks.json]

FLYCNS commit: bbc931cd619675e76590851350930e749e256aa7 (generation 5).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import re
import subprocess
import sys
from pathlib import Path

PINNED_SHA = "bbc931cd619675e76590851350930e749e256aa7"
BLOB = f"https://github.com/IONOFIELD/FLYCNS/blob/{PINNED_SHA}"
MODEL_FILES = [
    "flycns/__init__.py", "flycns/anatomy.py", "flycns/bench.py", "flycns/calibration.py",
    "flycns/graph.py", "flycns/integrity.py", "flycns/model.py", "flycns/protocols.py", "flycns/stats.py",
    "data/loom_tuning_measured.json", "data/MANIFEST.json", "requirements.lock",
]
ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

# results/SUITE.md at the pinned commit: "29/53" and the by-role line.
# independent 5/19 (3 unresolved) leaves 11 fail. Overall unresolved is 6, so fail is 18.
EXPECTED_BY_ROLE = {
    "independent": {"scored": 19, "pass": 5, "fail": 11, "unresolved": 3},
    "control": {"scored": 14, "pass": 12, "fail": 0, "unresolved": 2},
    "robustness": {"scored": 4, "pass": 0, "fail": 4, "unresolved": 0},
    "structural": {"scored": 5, "pass": 3, "fail": 2, "unresolved": 0},
    "calibrated": {"scored": 7, "pass": 6, "fail": 0, "unresolved": 1},
    "construction": {"scored": 4, "pass": 3, "fail": 1, "unresolved": 0},
}

# Citation: a REFERENCES.md heading, or ("file", repo-relative path, text copied from FLYCNS).
# A benchmark default applies when a check has no override.
CITE_DEFAULT = {
    "a2_contact_em": "Tootoonian et al. 2012",
    "a2_contact_em_flip": "Tootoonian et al. 2012",
    "a2_registered": "Tootoonian et al. 2012",
    "a2_robustness": "Tootoonian et al. 2012",
    "auditory": "von Reyn et al. 2014",
    "dnp13_control": "pC1/pC1x in the male CNS",
    "feeding_by_modality": "Tastekin I, de Haan Vicente",
    "flight_loop": "Hürkey et al. 2023",
    "flight_snpp16": "Hürkey et al. 2023",
    "flight_snpp16_graded": "Hürkey et al. 2023",
    "flight_snpp16_robustness": "Hürkey et al. 2023",
    "gf_escape": "von Reyn et al. 2014",
    "gustatory_signed_map": "Tastekin I, de Haan Vicente",
    "null_dc_auditory": "Pézier et al. 2014",
    "null_dc_escape": "von Reyn et al. 2014",
    "null_dc_song": "pC1/pC1x in the male CNS",
    "null_strict": "von Reyn et al. 2014",
    "pc1_song": "pC1/pC1x in the male CNS",
    "sugar_laterality": "Shiu et al. 2024",
}
CITE_OVERRIDE = {
    ("a2_contact_em", "C1_em_facilitation"): (
        "file", "benchmarks/a2_contact.py",
        "Tootoonian et al. 2012 (J Neurosci 32:787-798, Fig. 2D) recorded sound summing with a "
        "subthreshold input to fire the giant fiber. benchmarks/a2_contact.py also requires sound "
        "alone to stay subthreshold, as Pezier et al. 2016 report qualitatively.",
        "Tootoonian et al. 2012",
    ),
    ("auditory", "A3_declared_pairs_carry_jo_drive"): "Pézier et al. 2014",
    ("auditory", "A4_null_silent"): "Pézier et al. 2014",
    ("auditory", "A5_cns_quiet"): (
        "file", "docs/CALIBRATION.md",
        "w_scale was chosen on whole-CNS rate under a blind sensory drive (fit/select_wscale.py). "
        "auditory A5_cns_quiet is calibrated: the rule picks the largest quiet value (docs/CALIBRATION.md).",
    ),
    ("feeding", "F2b_extra_SEZ_quiet"): (
        "file", "docs/CALIBRATION.md",
        "w_scale was chosen on whole-CNS rate under a blind sensory drive (fit/select_wscale.py). "
        "feeding F2b_extra_SEZ_quiet is calibrated: the rule picks the largest quiet value (docs/CALIBRATION.md).",
    ),
    ("feeding", "F2c_motor_rate_physiological"): (
        "file", "benchmarks/feeding.py",
        "F2c recruited motor neurons fire under 100 Hz on average (Azevedo et al. 2020; McKellar et al. 2020), "
        "benchmarks/feeding.py. REFERENCES.md gives no DOI for either paper.",
    ),
    ("flight_loop", "L1a_DVMn_2_to_12_hz"): (
        "file", "benchmarks/flight_loop.py",
        "L1a DVMn 1a-c fire 2-12 Hz (Harcombe and Wyman 1977; Koenig and Ikeda 1983), benchmarks/flight_loop.py. "
        "REFERENCES.md gives no DOI for either paper.",
    ),
    ("flight_loop", "L2_b1_0.5_to_1.2_spikes_per_wingbeat"): "Fayyazuddin A, Dickinson MH 1996",
    ("flight_loop", "L3_leg_mn_not_entrained"): (
        "file", "benchmarks/flight_loop.py",
        "L3 leg motor neurons are not entrained by the wingbeat (benchmarks/flight_loop.py). "
        "The benchmark header names no paper for this check.",
    ),
    ("flight_loop", "L4_steering_specific_vs_null"): (
        "file", "benchmarks/flight_loop.py",
        "L4 specificity versus a rewired null at the anchor load: real steering rate at least 5x the null "
        "(benchmarks/flight_loop.py). Control, not a published rate.",
    ),
    ("flight_loop", "L5_DLMn_cf_2_to_12_hz_with_DNg02"): "Namiki et al. 2022",
    ("gf_escape", "ttmn_one_to_one"): "Tanouye & Wyman 1980",
    ("gf_escape", "ttmn_lag_0.5_1.5ms"): "Tanouye & Wyman 1980",
    ("gf_escape", "cns_quiet"): (
        "file", "docs/CALIBRATION.md",
        "w_scale was chosen on whole-CNS rate under a blind sensory drive (fit/select_wscale.py). "
        "escape cns_quiet is calibrated: the rule picks the largest quiet value (docs/CALIBRATION.md).",
    ),
    ("gf_escape", "electrical_necessary"): "Allen et al. 2006",
    ("gf_escape", "null_silent"): (
        "file", "benchmarks/gf_escape.py",
        "Null GF hit rate below 0.1 (benchmarks/gf_escape.py). flycns/calibration.py: degree-preserving rewired null.",
    ),
    ("null_strict", "S2_pc1_null_silent_superclass"): "pC1/pC1x in the male CNS",
    ("sugar_laterality", "L1_sugar_contralateral_bias"): (
        "file", "benchmarks/sugar_laterality.py",
        "Shiu et al. 2024 (Nature 634:210-219) predicted that activating labellar sugar GRNs on one side "
        "drives the contralateral MN9 more strongly than the ipsilateral one. Tastekin, de Haan Vicente "
        "et al. 2026 (Cell 189:5527-5551, Fig. 2) identifies LB3b and LB3c as the sugar-sensing labellar types.",
        "Shiu et al. 2024",
    ),
}


class HeadlineDiscrepancy(RuntimeError):
    """Extracted verdicts do not match the totals FLYCNS published in SUITE.md."""


def json_number(value):
    """A JSON number. Whole-valued floats become ints so 4.0 is 4, not a display change of a fraction."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"not a number: {value!r}")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"non-finite model value: {value!r}")
        if value.is_integer() and abs(value) < 2**53:
            return int(value)
    return value


def number_token(value):
    value = json_number(value)
    if isinstance(value, int):
        return str(value)
    return json.dumps(value, allow_nan=False)


def load_role(flycns: Path):
    path = flycns / "flycns" / "calibration.py"
    spec = importlib.util.spec_from_file_location("flycns_calibration", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.role


def model_only_hash(flycns: Path):
    """registry.model_state without benchmark scripts. Same normalisation as flycns/registry.py."""
    files = {}
    for rel in MODEL_FILES:
        raw = (flycns / rel).read_bytes().replace(b"\r\n", b"\n")
        files[rel] = hashlib.sha256(raw).hexdigest()
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    return digest, files


def parse_references(text: str) -> dict[str, str]:
    entries = {}
    heading = None
    buf: list[str] = []

    def flush():
        nonlocal heading, buf
        # The first bold heading wins. A later cross-reference ("Tootoonian et al. 2012 (above)")
        # repeats the heading and would otherwise replace the bibliographic entry that carries the DOI.
        if heading and heading not in entries:
            entries[heading] = "\n".join(buf).strip()
        heading, buf = None, []

    for line in text.splitlines():
        match = re.match(r"- \*\*(.+?)\*\*", line)
        if match:
            flush()
            heading = match.group(1)
            buf = [line]
        elif line.startswith("#"):
            flush()
        elif heading is not None:
            buf.append(line)
    flush()
    return entries


def plain_citation(entry: str) -> tuple[str, str | None]:
    doi_match = re.search(r"doi:(10\.\S+)", entry)
    doi = doi_match.group(1).rstrip(".,)") if doi_match else None
    text = re.sub(r"\*+", "", entry).replace("`", "")
    text = re.sub(r"^-\s*", "", text.strip())
    text = re.sub(r"\s+", " ", text).strip()
    return text, doi


def lookup_entry(entries: dict[str, str], needle: str) -> str:
    hits = [key for key in entries if needle in key]
    if len(hits) != 1:
        raise RuntimeError(f"REFERENCES heading {needle!r} matched {hits}")
    return entries[hits[0]]


def citation_for(benchmark: str, check: str, entries: dict[str, str]) -> dict:
    spec = CITE_OVERRIDE.get((benchmark, check), CITE_DEFAULT.get(benchmark))
    if spec is None:
        raise RuntimeError(f"no citation mapping for {benchmark}.{check}")
    if isinstance(spec, tuple):
        if spec[0] != "file":
            raise RuntimeError(spec)
        _kind, rel, text = spec[:3]
        out = {"text": text, "url": f"{BLOB}/{rel}"}
        if len(spec) > 3 and spec[3]:
            _entry, doi = plain_citation(lookup_entry(entries, spec[3]))
            if doi:
                out["doi"] = doi
                out["url"] = "https://doi.org/" + doi
        return out
    text, doi = plain_citation(lookup_entry(entries, spec))
    out = {"text": text}
    if doi:
        out["doi"] = doi
        out["url"] = "https://doi.org/" + doi
    else:
        out["url"] = f"{BLOB}/REFERENCES.md"
    # flight_snpp16*.py cites Harcombe and Wyman 1977 together with Hürkey et al. 2023 for this band.
    # The Hürkey entry already includes FLYCNS's caveat that the 2 Hz floor is not in that paper.
    if benchmark.startswith("flight_snpp16"):
        out["text"] = (
            "Harcombe and Wyman 1977; Hürkey et al. 2023, as cited for the DVMn 2-12 Hz band "
            f"in benchmarks/{benchmark}.py. " + out["text"]
        )
    return out


def format_band(band, lower_exclusive=False):
    if not band or not any(bound is not None for bound in band):
        return None
    lo, hi = band[0], band[1]
    lo_s = number_token(lo) if lo is not None else None
    hi_s = number_token(hi) if hi is not None else None
    if lo is not None and hi is not None:
        if lower_exclusive:
            return f"({lo_s}, {hi_s}]"
        return f"{lo_s}-{hi_s}"
    if lo is not None:
        return f"{'>' if lower_exclusive else '>='} {lo_s}"
    return f"<= {hi_s}"


def published_value(spec: dict, uncertainty: dict):
    band = uncertainty.get("band")
    if isinstance(band, list) and any(bound is not None for bound in band):
        return format_band(band, bool(uncertainty.get("band_lower_exclusive")))
    if isinstance(spec.get("band"), list) and any(bound is not None for bound in spec["band"]):
        return format_band(spec["band"], bool(spec.get("band_lower_exclusive")))
    bands = spec.get("bands")
    if isinstance(bands, list) and bands:
        formatted = []
        for item in bands:
            text = format_band(item, bool(spec.get("band_lower_exclusive")))
            if text and text not in formatted:
                formatted.append(text)
        if formatted:
            return "; ".join(formatted)
    if "threshold" in spec and isinstance(spec["threshold"], (int, float)) and not isinstance(spec["threshold"], bool):
        token = number_token(spec["threshold"])
        rule = spec.get("rule") or ""
        if spec["threshold"] == 0 and re.search(r"above\s+0\b", rule):
            return f"> {token}"
        return json_number(spec["threshold"])
    method = uncertainty.get("method") or ""
    if method.startswith("null percentile"):
        return "exceeds every null draw"
    rule = spec.get("rule") or ""
    below = re.search(r"below ([0-9]+(?:\.[0-9]+)?)", rule)
    if below:
        return f"< {below.group(1)}"
    if "largest absolute cumulative signed influence" in rule:
        return "largest absolute cumulative signed influence"
    return None


# Checks whose note mentions a stimulus rate ("at 100 Hz") or a depolarisation used to
# predict a probability. The unit is the quantity the band scores, not that word.
UNIT_OVERRIDE = {
    ("a2_registered", "A2R2_beyond_summation"): "1",
    ("auditory", "A4_null_silent"): "",
    ("feeding_by_modality", "F4_bitter_below_sugar_at_100hz"): "spikes/cell/pulse",
    ("null_strict", "S1_escape_null_silent_superclass"): "1",
    ("pc1_song", "P3_14a_exceeds_15_16_on_pulse"): "spikes/cell/pulse",
}


def infer_unit(benchmark: str, check: str, note: str, method: str, spec: dict) -> str:
    if (benchmark, check) in UNIT_OVERRIDE:
        return UNIT_OVERRIDE[(benchmark, check)]
    rule = (spec or {}).get("rule") or ""
    blob = f"{check} {note} {rule} {method}".lower()
    if check == "S2_per_type_sign_agreement":
        return "types"
    if check == "electrical_necessary":
        return "spikes/cell"
    if check == "ttmn_one_to_one" or check == "L4_steering_specific_vs_null":
        return "1"
    if check in {"gf_latency_10_60ms", "ttmn_lag_0.5_1.5ms"}:
        return "ms"
    if "spikes/cell/pulse" in blob or "spikes per cell per pulse" in blob:
        return "spikes/cell/pulse"
    # Probability and hit rate before "depolarisation": A2R2's note names the sound-alone
    # potential it subtracts, but the scored quantity is a difference of response probabilities.
    if any(phrase in blob for phrase in ("p(gf", "probability", "fraction of", "hit rate", "hit on")):
        return "1"
    if benchmark == "null_dc_auditory" or "depolarisation" in blob or "depolarization" in blob:
        return "mV"
    if benchmark == "null_dc_song":
        return "spikes/cell/pulse"
    if benchmark == "null_dc_escape":
        return "1"
    if any(phrase in blob for phrase in (
        "per neuron per second", "population rate", " in hz", "rate in hz", "mean rate", "fires in hz",
    )):
        return "Hz"
    if benchmark.startswith("flight") and check != "L4_steering_specific_vs_null":
        return "Hz"
    if any(word in blob for word in ("ratio", "influence", "probability", "fraction of", "hit rate", "p(gf")):
        return "1"
    if check.startswith(("A2", "C1", "C2", "RA2")):
        return "1"
    if check == "L1_sugar_contralateral_bias":
        return "1"
    if "spikes per firing" in blob or "spikes per cell" in blob:
        return "spikes/cell"
    if re.search(r"\bspikes\b", blob):
        return "spikes"
    return ""


def _part_measurement(part: dict):
    method = part.get("method") or ""
    draws = part.get("draws")
    if method.startswith("per-draw") and isinstance(draws, list) and draws:
        return ", ".join(number_token(item) for item in draws)
    estimate = part.get("estimate")
    if isinstance(estimate, (int, float)) and not isinstance(estimate, bool):
        return number_token(estimate)
    return None


def model_value(uncertainty: dict):
    """The measurement FLYCNS records.

    A per-draw check's `estimate` is the share of draws inside the band. The draws themselves
    are the rates (or ratios) the band is about, so those are the model value. A conjunction
    whose every immediate part has a number is that list. Nested conjunctions (a part that is
    itself "all of N parts" with no number) stay null: there is no single model value.
    """
    method = uncertainty.get("method") or ""
    draws = uncertainty.get("draws")
    if method.startswith("per-draw") and isinstance(draws, list) and draws:
        return ", ".join(number_token(item) for item in draws)
    estimate = uncertainty.get("estimate")
    if isinstance(estimate, (int, float)) and not isinstance(estimate, bool):
        return json_number(estimate)
    parts = uncertainty.get("parts")
    if not isinstance(parts, list) or not parts:
        return None
    bits = []
    for part in parts:
        if not isinstance(part, dict):
            return None
        measured = _part_measurement(part)
        if measured is None:
            return None
        label = re.sub(r"\s+", " ", (part.get("note") or "part")).strip()
        if len(label) > 96:
            label = label[:93] + "..."
        bits.append(f"{label} = {measured}")
    return "; ".join(bits)


def verdict_of(value, uncertainty: dict) -> str:
    """Same rule as benchmarks/summarize.py: the uncertainty verdict when present, else the boolean."""
    if value is None:
        raise RuntimeError("reported checks are not scored")
    if uncertainty and uncertainty.get("verdict"):
        verdict = uncertainty["verdict"].lower()
    else:
        verdict = "pass" if value else "fail"
    if verdict not in {"pass", "fail", "unresolved"}:
        raise RuntimeError(f"verdict {verdict!r} is not pass, fail or unresolved")
    return verdict


def full_sha(flycns: Path, short: str) -> str:
    run = subprocess.run(
        ["git", "-C", str(flycns), "rev-parse", short],
        capture_output=True, text=True,
    )
    if run.returncode != 0:
        detail = (run.stderr or run.stdout or "").strip()
        raise RuntimeError(
            "FLYCNS checkout needs full history (git fetch --unshallow)"
            + (f": {detail}" if detail else "")
        )
    return run.stdout.strip()


def count_rows(rows):
    def count(items):
        return {
            "scored": len(items),
            "pass": sum(item["verdict"] == "pass" for item in items),
            "fail": sum(item["verdict"] == "fail" for item in items),
            "unresolved": sum(item["verdict"] == "unresolved" for item in items),
        }
    return count(rows), count([row for row in rows if row["role"] == "independent"])


def assert_headline(rows):
    by_role = {}
    for role in EXPECTED_BY_ROLE:
        subset = [row for row in rows if row["role"] == role]
        by_role[role] = {
            "scored": len(subset),
            "pass": sum(row["verdict"] == "pass" for row in subset),
            "fail": sum(row["verdict"] == "fail" for row in subset),
            "unresolved": sum(row["verdict"] == "unresolved" for row in subset),
        }
    extra = sorted({row["role"] for row in rows} - set(EXPECTED_BY_ROLE))
    problems = []
    if extra:
        problems.append(f"roles not in SUITE.md: {extra}")
    for role, expected in EXPECTED_BY_ROLE.items():
        if by_role[role] != expected:
            problems.append(f"{role}: extracted {by_role[role]}, SUITE.md says {expected}")
    if problems:
        lines = ["FLYCNS SUITE.md totals do not match the extracted checks. Nothing was written."]
        lines.extend(problems)
        lines.append("benchmark.check role verdict")
        for row in rows:
            lines.append(f"{row['benchmark']}.{row['check']} {row['role']} {row['verdict']}")
        raise HeadlineDiscrepancy("\n".join(lines))
    return by_role


def extract(flycns: Path) -> dict:
    flycns = flycns.resolve()
    head = full_sha(flycns, "HEAD")
    if head != PINNED_SHA:
        raise RuntimeError(f"{flycns} HEAD is {head}, want {PINNED_SHA}")
    role_of = load_role(flycns)
    model_hash, file_hashes = model_only_hash(flycns)
    references = parse_references((flycns / "REFERENCES.md").read_text(encoding="utf-8"))
    sha_cache = {}

    rows = []
    checks = []
    for report_path in sorted((flycns / "results").glob("*/report.json")):
        report = json.loads(report_path.read_text(encoding="utf-8"))
        benchmark = report.get("benchmark", report_path.parent.name)
        raw_checks = report.get("checks") or {}
        if not any(value is not None for value in raw_checks.values()):
            continue
        uncertainty = report.get("uncertainty") or {}
        provenance = report.get("provenance") or {}
        reg_stamp = report.get("registration") or {}
        reg_rel = reg_stamp.get("file") or f"results/{benchmark}/registration_v5.json"
        registration = json.loads((flycns / reg_rel).read_text(encoding="utf-8"))
        stored = registration.get("model") or {}
        for rel, digest in file_hashes.items():
            if stored.get("files", {}).get(rel) != digest:
                raise RuntimeError(
                    f"{reg_rel} model file {rel} does not match {PINNED_SHA}. "
                    "Refusing to treat this tree as the registered generation-5 model."
                )
        if reg_stamp.get("model_hash") and reg_stamp["model_hash"] != stored.get("hash"):
            raise RuntimeError(f"{benchmark}: report model_hash != {reg_rel}")
        criteria = registration.get("criteria") or {}
        spec_checks = criteria.get("checks") or {}
        seed = (registration.get("values") or {}).get("lif", {}).get("seed")
        if not isinstance(seed, int) or isinstance(seed, bool) or seed < 0:
            raise RuntimeError(f"{benchmark}: registration values.lif.seed is {seed!r}")
        short = provenance.get("git_commit") or ""
        if short not in sha_cache:
            sha_cache[short] = full_sha(flycns, short)
        # runRef.modelHash is the model-only hash (same as source.modelHash). The
        # registration hash includes this benchmark's scripts and differs per benchmark.
        reg_hash = stored.get("hash") or ""
        if not re.fullmatch(r"[0-9a-f]{64}", reg_hash):
            raise RuntimeError(f"{benchmark}: registration model hash is {reg_hash!r}")
        run_ref = {
            "bundle": f"results/{benchmark}",
            "flycnsSha": sha_cache[short],
            "modelHash": model_hash,
            "seed": seed,
        }
        registration_ref = {"file": reg_rel, "hash": reg_hash}
        question = (criteria.get("question") or criteria.get("hypothesis") or "").strip()
        for check, value in raw_checks.items():
            if value is None:
                continue
            spec = spec_checks.get(check)
            if not isinstance(spec, dict) or not str(spec.get("rule") or "").strip():
                raise RuntimeError(f"{benchmark}.{check}: registration has no pass rule")
            record = uncertainty.get(check) or {}
            verdict = verdict_of(value, record)
            role_name, _why = role_of(benchmark, check)
            note = re.sub(r"\s+", " ", (record.get("note") or "")).strip()
            description = note or re.sub(r"\s+", " ", question).strip()
            if not description:
                raise RuntimeError(f"{benchmark}.{check}: no description in the note or the registration question")
            published = published_value(spec, record)
            if published is None:
                raise RuntimeError(f"{benchmark}.{check}: no published value in the band, threshold or rule")
            unit = infer_unit(benchmark, check, note, record.get("method") or "", spec)
            if unit == "" and (benchmark, check) not in UNIT_OVERRIDE:
                raise RuntimeError(f"{benchmark}.{check}: unit not inferred from {note!r}")
            ident = f"{benchmark}.{check}"
            if not ID_RE.match(ident):
                raise RuntimeError(f"id {ident!r} does not match the C5 id pattern")
            rows.append({"benchmark": benchmark, "check": check, "role": role_name, "verdict": verdict})
            checks.append({
                "id": ident,
                "description": description,
                "independent": role_name == "independent",
                "modelValue": model_value(record),
                "publishedValue": published,
                "unit": unit,
                "tolerance": re.sub(r"\s+", " ", spec["rule"]).strip(),
                "verdict": verdict,
                "citation": citation_for(benchmark, check, references),
                "runRef": run_ref,
                "registration": registration_ref,
            })

    assert_headline(rows)
    overall, _independent = count_rows(rows)
    # independent block is the SUITE independent cell, already checked inside assert_headline
    totals = {**overall, "independent": dict(EXPECTED_BY_ROLE["independent"])}
    return {
        "schemaVersion": "sim-checks/1",
        "source": {"flycnsSha": PINNED_SHA, "generation": 5, "modelHash": model_hash},
        "producer": {"name": "flysim-svc/checks", "version": "0.1.0"},
        "checks": checks,
        "totals": totals,
    }


def dumps(document: dict) -> str:
    return json.dumps(document, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Extract FLYCNS generation-5 checks into checks.json")
    parser.add_argument("--flycns", type=Path, required=True, help="FLYCNS checkout at bbc931c")
    parser.add_argument("--out", type=Path, default=None, help="Destination (default: checks.json beside this script)")
    args = parser.parse_args(argv)
    out = args.out or Path(__file__).resolve().parent / "checks.json"
    try:
        document = extract(args.flycns)
    except HeadlineDiscrepancy as exc:
        print(str(exc), file=sys.stderr)
        return 2
    out.write_text(dumps(document), encoding="utf-8")
    totals = document["totals"]
    ind = totals["independent"]
    print(
        f"wrote {out} ({totals['scored']} scored, {totals['pass']} pass, "
        f"independent {ind['pass']}/{ind['scored']} with {ind['unresolved']} unresolved)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
