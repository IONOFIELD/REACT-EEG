# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Map EDF channel labels onto the standard 10-05 montage in MNI305.

Universal Brain Model reads one 3D position per channel (MNI305, metres). A
bipolar label such as ``FP1-F7`` is a difference of two electrodes and has no
single position, so a recording that contains only those derivations is
refused. Non-EEG channels are dropped. Positions are the head-frame locations
MNE stores for its 10-05 montage (``colin27_1005``, formerly ``standard_1005``),
transformed with ``fsaverage-trans.fif`` —
the same head-to-MNI305 step NeuralSet uses when ``coord_frame="mni"``.

EDF headers in this project do not carry digitized electrode coordinates, so
the standard montage is the source of position, not the file.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from react_eeg_ml.constants import MAX_EDF_BYTES, MONTAGE_CANDIDATES

# Suffixes that mean "this channel is <electrode> against a common reference",
# not "this channel is electrode A minus electrode B". Cz is intentionally
# absent: "Fpz-Cz" is a real derivation (Sleep-EDF). Matches src/eeg-structure.js.
REFERENCE_SUFFIXES = frozenset({
    "REF", "REFERENCE", "LE", "RE", "A1", "A2", "A12", "A1A2", "M1", "M2", "LM",
    "AVG", "AV", "AVE", "AVERAGE", "CAR",
})

# Ear / mastoid sites. They are not scalp electrodes. "A2-A1" is a derivation
# of two of them; "Fp1-A1" is the scalp electrode Fp1 referenced to A1.
REFERENCE_ONLY = frozenset({"A1", "A2", "M1", "M2"})

# Legacy 10-20 names for sites the 10-05 montage spells in 10-10 form.
LEGACY_TO_MODERN = {"T3": "T7", "T4": "T8", "T5": "P7", "T6": "P8"}

_TYPE_PREFIX = re.compile(r"^(EEG|ECG|EKG|EOG|EMG)\s+", re.IGNORECASE)
_ANNOTATION = re.compile(
    r"(EDF\s*ANNOT|ANNOTATION|\bSTATUS\b|\bSTI\d*\b|\bSTIM\b)",
    re.IGNORECASE,
)
_NON_EEG_WORD = re.compile(
    r"\b(ECG|EKG|EOG|EMG|RESP|PULSE|PLETH|SPO2|SAO2|OXIM)\b",
    re.IGNORECASE,
)

BIPOLAR_MESSAGE = (
    "This recording is bipolar or derived-only: its EEG labels are differences "
    "such as FP1-F7, not single electrodes. Universal Brain Model places each "
    "scalp channel at one MNI305 coordinate and cannot embed a pre-montaged "
    "derivation. Export a referential EDF (one electrode per channel, for "
    "example Fp1 or EEG Fp1-Ref) and try again."
)

NO_EEG_MESSAGE = (
    "No referential scalp EEG channels could be mapped onto the standard "
    "10-05/10-20 montage. Non-EEG channels (ECG, EOG, annotations) and "
    "unrecognised labels were dropped."
)


class RecordingRejected(Exception):
    """The file cannot be embedded. ``code`` is a stable machine string."""

    def __init__(self, code: str, message: str, *, channels: list | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.channels = channels or []

    def to_dict(self) -> dict:
        return {"error": self.code, "message": self.message, "channels": self.channels}


@dataclass
class ChannelDecision:
    index: int
    label: str
    action: str  # "keep" or "drop"
    reason: str
    kind: str
    canonical: str | None = None
    alias_from: str | None = None
    mni305: list[float] | None = None
    header_label: str | None = None

    def to_dict(self) -> dict:
        out = {
            "index": self.index,
            "label": self.label,
            "action": self.action,
            "kind": self.kind,
            "reason": self.reason,
            "canonical": self.canonical,
            "mni305": self.mni305,
        }
        if self.alias_from:
            out["aliasFrom"] = self.alias_from
        if self.header_label and self.header_label != self.label:
            out["headerLabel"] = self.header_label
        return out


@dataclass
class Classification:
    decisions: list[ChannelDecision] = field(default_factory=list)
    rejected: str | None = None
    message: str | None = None

    @property
    def kept(self) -> list[ChannelDecision]:
        return [d for d in self.decisions if d.action == "keep"]

    def channel_dicts(self) -> list[dict]:
        return [d.to_dict() for d in self.decisions]


def split_label(label: str) -> tuple[str | None, str, str | None]:
    """Return ``(type_prefix, base, ref)``.

    ``"EEG Fp1-Ref"`` → ``("EEG", "Fp1", "Ref")``. ``"Fc3."`` → ``(None, "Fc3", None)``.
    ``"FP1-F7"`` → ``(None, "FP1", "F7")``.
    """
    raw = str(label or "").strip()
    prefix = None
    body = raw
    match = _TYPE_PREFIX.match(raw)
    if match:
        prefix = match.group(1).upper()
        body = raw[match.end():]
    body = body.strip().rstrip(".").strip()
    dash = body.find("-")
    if dash <= 0:
        return prefix, body.replace(".", "").strip(), None
    base = body[:dash].replace(".", "").strip()
    ref = body[dash + 1:].replace(".", "").strip() or None
    return prefix, base, ref


def _by_upper(montage_names: set[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for name in montage_names:
        out.setdefault(name.upper(), name)
    return out


def resolve_electrode(token: str, by_upper: dict[str, str]) -> tuple[str | None, str | None]:
    """Montage spelling for ``token``, plus the legacy name it was aliased from."""
    if not token:
        return None, None
    key = token.upper()
    if key in by_upper:
        return by_upper[key], None
    modern = LEGACY_TO_MODERN.get(key)
    if modern and modern.upper() in by_upper:
        return by_upper[modern.upper()], token
    return None, None


def _site_class(token: str, by_upper: dict[str, str]) -> tuple[str | None, str | None, str | None]:
    """``("scalp"|"reference", montage_name, alias_from)`` or all None."""
    name, alias = resolve_electrode(token, by_upper)
    upper = (name or token or "").upper()
    if upper in REFERENCE_ONLY or (token or "").upper() in REFERENCE_ONLY:
        return "reference", name, alias
    if name:
        return "scalp", name, alias
    return None, None, None


def classify_labels(labels: list[str], montage_names: set[str]) -> Classification:
    """Decide keep/drop for each label. Does not read a file and does not import MNE.

    ``montage_names`` is the exact channel-name set of the standard montage
    (``standard_1005``). Tests pass a stand-in set; ``prepare_raw`` passes the
    real one.
    """
    by_upper = _by_upper(montage_names)
    decisions: list[ChannelDecision] = []
    for index, label in enumerate(labels):
        decisions.append(_classify_one(index, str(label or ""), by_upper))

    seen: set[str] = set()
    for decision in decisions:
        if decision.action != "keep" or not decision.canonical:
            continue
        if decision.canonical in seen:
            decision.action = "drop"
            decision.kind = "duplicate"
            decision.reason = f"duplicate of {decision.canonical}; kept the earlier channel"
            decision.mni305 = None
        else:
            seen.add(decision.canonical)

    n_scalp = sum(1 for d in decisions if d.action == "keep")
    n_derived = sum(1 for d in decisions if d.kind == "derived")
    rejected = None
    message = None
    if n_scalp == 0 and n_derived > 0:
        rejected, message = "bipolar", BIPOLAR_MESSAGE
    elif n_scalp == 0:
        rejected, message = "no-eeg", NO_EEG_MESSAGE
    return Classification(decisions=decisions, rejected=rejected, message=message)


def _classify_one(index: int, label: str, by_upper: dict[str, str]) -> ChannelDecision:
    prefix, base, ref = split_label(label)
    if _ANNOTATION.search(label):
        return ChannelDecision(index, label, "drop", "annotation or status channel", "annotation")
    if prefix in {"ECG", "EKG", "EOG", "EMG"} or _NON_EEG_WORD.search(label):
        return ChannelDecision(index, label, "drop", "non-EEG channel", "non-eeg")

    if ref and ref.upper() not in REFERENCE_SUFFIXES:
        base_site, base_name, _ = _site_class(base, by_upper)
        ref_site, ref_name, _ = _site_class(ref, by_upper)
        if base_site and ref_site:
            pair = f"{base_name or base}-{ref_name or ref}"
            return ChannelDecision(
                index, label, "drop",
                f"bipolar/derived pair {pair}; a single MNI305 position does not apply",
                "derived",
            )
        return ChannelDecision(
            index, label, "drop",
            f"unrecognised derivation {label!r}; not a single standard electrode",
            "unknown",
        )

    site, name, alias = _site_class(base, by_upper)
    if site == "reference":
        shown = f"{base}-{ref}" if ref else base
        if ref and ref.upper() in REFERENCE_ONLY:
            reason = f"bipolar reference derivation {shown}; not a single scalp electrode"
            kind = "reference-derivation"
        else:
            reason = f"mastoid/reference electrode {shown}; not a scalp site"
            kind = "reference"
        return ChannelDecision(index, label, "drop", reason, kind, canonical=name, alias_from=alias)
    if site == "scalp" and name:
        if alias:
            reason = (
                f"legacy 10-20 name {alias} mapped to {name} on the standard "
                "10-05 montage (same site)"
            )
        elif ref:
            reason = f"referential scalp electrode {name} (reference {ref})"
        else:
            reason = "referential scalp electrode"
        return ChannelDecision(
            index, label, "keep", reason, "referential", canonical=name, alias_from=alias,
        )
    return ChannelDecision(
        index, label, "drop",
        f"{base or label!r} is not a standard 10-05/10-20 electrode",
        "unknown",
    )


def fsaverage_head_to_mni() -> np.ndarray:
    """4×4 metres transform from MNE's head frame to fsaverage surface RAS (MNI305)."""
    import mne
    path = Path(mne.__file__).parent / "data" / "fsaverage" / "fsaverage-trans.fif"
    if not path.is_file():
        raise RuntimeError(f"MNE is missing {path}, so head coordinates cannot be placed in MNI305")
    return np.array(mne.read_trans(path)["trans"], dtype=np.float64)


def load_standard_montage():
    """The 10-05 montage and the name MNE actually accepted.

    ``standard_1005`` is the historical name. MNE 1.13 deprecates it in favour
    of ``colin27_1005`` (same electrode system, current spelling).
    """
    import mne
    errors = []
    for name in MONTAGE_CANDIDATES:
        try:
            return mne.channels.make_standard_montage(name), name
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    raise RuntimeError(
        "Could not load a standard 10-05 montage (" + "; ".join(errors) + ")"
    )


def montage_names() -> set[str]:
    montage, _name = load_standard_montage()
    return set(montage.get_positions()["ch_pos"])


def attach_mni305(raw, decisions: list[ChannelDecision]) -> list[ChannelDecision]:
    """Rename kept channels to montage names, set ``standard_1005``, record MNI305.

    ``raw`` is modified in place and must already contain only the kept channels,
    in the same order as the kept decisions.
    """
    import mne
    kept = [d for d in decisions if d.action == "keep"]
    if len(raw.ch_names) != len(kept):
        raise RuntimeError(
            f"internal: raw has {len(raw.ch_names)} channels, classification kept {len(kept)}"
        )
    rename = {}
    for src, decision in zip(raw.ch_names, kept):
        if src != decision.canonical:
            rename[src] = decision.canonical
    if rename:
        # Two source names cannot collapse to one canonical name; classify drops duplicates.
        raw.rename_channels(rename)
    raw.set_channel_types({name: "eeg" for name in raw.ch_names}, verbose="ERROR")
    montage, montage_name = load_standard_montage()
    raw.set_montage(montage, match_case=False, on_missing="raise", verbose="ERROR")
    locs = np.array([ch["loc"][:3] for ch in raw.info["chs"]], dtype=np.float64)
    unknown = np.all(locs == 0, axis=1)
    if unknown.any():
        missing = [raw.ch_names[i] for i in np.flatnonzero(unknown)]
        raise RecordingRejected(
            "no-position",
            "The standard montage has no head-frame position for: " + ", ".join(missing),
            channels=[d.to_dict() for d in decisions],
        )
    mni = mne.transforms.apply_trans(fsaverage_head_to_mni(), locs)
    for decision, xyz in zip(kept, mni):
        decision.mni305 = [float(v) for v in xyz]
    return montage_name


def read_edf_header_labels(path: Path) -> list[str]:
    """Signal labels from the EDF header, including channels MNE will not decode as signals."""
    with Path(path).open("rb") as handle:
        head = handle.read(256)
        if len(head) < 256:
            return []
        try:
            n_signals = int(head[252:256].decode("ascii", "replace").strip() or "0")
        except ValueError:
            return []
        blob = handle.read(n_signals * 16)
    return [
        blob[i * 16:(i + 1) * 16].decode("latin1", "replace").strip()
        for i in range(n_signals)
        if len(blob) >= (i + 1) * 16
    ]


def _append_reader_dropped(classification: Classification, source_labels: list[str], names: set[str]) -> None:
    """Report header labels the EDF reader did not return as signal channels.

    MNE moves ``EDF Annotations`` into ``raw.annotations``. Those labels still
    belong in the mapping report. A label that names an electrode we already
    kept under a different spelling is not reported twice.
    """
    have = Counter(d.label for d in classification.decisions)
    by_upper = _by_upper(names)
    for label, count in Counter(str(x) for x in source_labels).items():
        extra = count - have.get(label, 0)
        if extra <= 0:
            continue
        probe = _classify_one(0, label, by_upper)
        if probe.action == "keep" and any(
            d.action == "keep" and d.canonical == probe.canonical for d in classification.decisions
        ):
            continue
        for _ in range(extra):
            if probe.action == "keep":
                decision = ChannelDecision(
                    len(classification.decisions), label, "drop",
                    f"{label!r} is listed but is not a decoded signal channel",
                    "unread",
                )
            else:
                decision = ChannelDecision(
                    len(classification.decisions), label, "drop",
                    probe.reason + " (not a decoded signal channel)",
                    probe.kind, canonical=probe.canonical, alias_from=probe.alias_from,
                )
            classification.decisions.append(decision)


def _read_raw(path: Path):
    import mne
    # preload so the model's preprocessor can filter without re-reading, and so
    # a later in-memory pick does not depend on the EDF staying open.
    return mne.io.read_raw_edf(path, preload=True, verbose="ERROR")


def resolve_channel_labels(raw_names: list[str], provided: list[str] | None) -> list[str]:
    """Labels aligned 1:1 with ``raw_names``.

    MNE drops an ``EDF Annotations`` channel into ``raw.annotations``, so a label
    list copied from the header can be one longer than ``raw.ch_names``. Match
    the leftover entries by name and ignore annotation labels that the reader
    did not keep as signals.
    """
    if provided is None:
        return list(raw_names)
    provided = [str(x) for x in provided]
    if len(provided) == len(raw_names):
        return provided
    if len(provided) < len(raw_names):
        raise RecordingRejected(
            "label-count",
            f"channelLabels has {len(provided)} entries but the EDF reader has "
            f"{len(raw_names)} signal channels.",
        )
    used: set[int] = set()
    resolved: list[str] = []
    raw_cf = [name.casefold() for name in raw_names]
    prov_cf = [label.casefold() for label in provided]
    for index, name in enumerate(raw_names):
        match = None
        for j, label in enumerate(provided):
            if j in used:
                continue
            if label == name or prov_cf[j] == raw_cf[index]:
                match = j
                break
        if match is None:
            raise RecordingRejected(
                "label-count",
                f"channelLabels has {len(provided)} entries but the EDF reader has "
                f"{len(raw_names)} signal channels, and {name!r} could not be aligned.",
            )
        used.add(match)
        resolved.append(provided[match])
    return resolved


@dataclass
class PreparedRecording:
    raw: object
    classification: Classification
    duration_sec: float
    sample_rate_hz: float
    source_path: str
    montage_name: str

    def channel_dicts(self) -> list[dict]:
        return self.classification.channel_dicts()


def prepare_recording(path: str | Path, channel_labels: list[str] | None = None) -> PreparedRecording:
    """Read a local EDF, refuse bipolar-only files, and attach MNI305 positions."""
    path = Path(path).expanduser()
    if path.suffix.lower() != ".edf":
        raise RecordingRejected("bad-path", f"expected a local .edf file, got {path.name!r}")
    if not path.is_file():
        raise RecordingRejected("bad-path", f"EDF not found: {path}")
    size = path.stat().st_size
    if size > MAX_EDF_BYTES:
        raise RecordingRejected(
            "too-large",
            f"{path.name} is {size / 1e6:.0f} MB; this spike reads files up to "
            f"{MAX_EDF_BYTES / 1e6:.0f} MB so a long recording is not loaded by accident.",
        )

    raw = _read_raw(path)
    names = montage_names()
    labels = resolve_channel_labels(list(raw.ch_names), channel_labels)
    classification = classify_labels(labels, names)
    for decision, header in zip(classification.decisions, raw.ch_names):
        decision.header_label = header
    listed = list(channel_labels) if channel_labels is not None else read_edf_header_labels(path)
    _append_reader_dropped(classification, listed, names)
    if classification.rejected:
        raise RecordingRejected(
            classification.rejected,
            classification.message or classification.rejected,
            channels=classification.channel_dicts(),
        )

    keep_idx = [d.index for d in classification.kept]
    picked = raw.copy()
    picked.pick(keep_idx)
    # Clear annotation bookkeeping so the model preprocessor sees only the EEG.
    import mne
    picked.set_annotations(mne.Annotations([], [], []))
    montage_name = attach_mni305(picked, classification.decisions)
    duration = float(picked.n_times / picked.info["sfreq"])
    return PreparedRecording(
        raw=picked,
        classification=classification,
        duration_sec=duration,
        sample_rate_hz=float(picked.info["sfreq"]),
        source_path=str(path.resolve()),
        montage_name=montage_name,
    )


def window_starts(duration_sec: float, window_sec: float) -> list[float]:
    """Non-overlapping window starts. A trailing fragment shorter than ``window_sec`` is omitted."""
    starts: list[float] = []
    t = 0.0
    # 1 ms of slack absorbs an EDF duration that lands a sample under an integer second.
    while t + window_sec <= duration_sec + 1e-3:
        starts.append(float(t))
        t += window_sec
    return starts
