# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Pins and locality constraints for the research embedding spike.

Weights are not bundled. `PINNED_REVISION` is the Hugging Face commit of the
`v0.1` tag on `facebook/universal-brain-tiny` (resolved 2026-12-10). The model
card puts clinical decisions out of scope; this service does not make them.
"""

import os

# Loopback only. There is no flag to bind a public interface.
HOST = "127.0.0.1"
PORT = 8766

MODEL_SIZE = "tiny"
MODEL_ID = "facebook/universal-brain-tiny"
# Commit the Hub tag v0.1 pointed at. `main` has since moved; do not follow it.
PINNED_REVISION = "666e42d5bd724131ad33e6d50315abd2fe0b6d8b"
PINNED_REVISION_TAG = "v0.1"
WEIGHTS_LICENSE = "CC-BY-NC-4.0"
WEIGHTS_LICENSE_URL = "https://creativecommons.org/licenses/by-nc/4.0/"
MODEL_CODE_LICENSE = "MIT"
MODEL_CODE_URL = "https://github.com/facebookresearch/universal-brain"

ML_PIPELINE_VERSION = "react-eeg-ml-0.1.0"

# The encoder's own EEG preprocessor (neuralset preset eeg_200hz).
WINDOW_SEC = 8.0
SAMPLE_RATE_HZ = 200.0
BANDPASS_HZ = (0.1, 75.0)
NOTCH_HZ = (50.0, 60.0)
PATCH_SEC = 0.5

# MNE 1.13 renamed standard_1005 → colin27_1005. Both are the 10-05 system
# (a superset of 10-10 and 10-20). Prefer the current name; fall back for older MNE.
MONTAGE_CANDIDATES = ("colin27_1005", "standard_1005")
COORD_FRAME = "MNI305"

# A feasibility cap so a mistaken path cannot pull a multi-gigabyte file into RAM.
MAX_EDF_BYTES = 512 * 1024 * 1024


def active_revision() -> str:
    """The Hub revision this process will load. The pin wins unless overridden."""
    override = os.environ.get("REACT_EEG_ML_REVISION", "").strip()
    return override or PINNED_REVISION


def health_dict(*, loaded: bool, error: str | None = None, revision: str | None = None) -> dict:
    rev = revision or active_revision()
    return {
        "ok": bool(loaded) and not error,
        "loaded": bool(loaded),
        "error": error,
        "researchOnly": True,
        "notDiagnostic": True,
        "diagnosticUse": "out-of-scope",
        "host": HOST,
        "port": PORT,
        "model": MODEL_SIZE,
        "modelId": MODEL_ID,
        "revision": rev,
        "revisionTag": PINNED_REVISION_TAG if rev == PINNED_REVISION else None,
        "weightsLicense": WEIGHTS_LICENSE,
        "weightsLicenseUrl": WEIGHTS_LICENSE_URL,
        "weightsBundled": False,
        "modelCodeLicense": MODEL_CODE_LICENSE,
        "modelCodeUrl": MODEL_CODE_URL,
        "mlPipelineVersion": ML_PIPELINE_VERSION,
        "device": "cpu",
        "dataLocality": "local-only",
        "montage": MONTAGE_CANDIDATES[0],
        "coordFrame": COORD_FRAME,
        "windowSec": WINDOW_SEC,
        "sampleRateHz": SAMPLE_RATE_HZ,
        "bandpassHz": list(BANDPASS_HZ),
        "notchHz": list(NOTCH_HZ),
    }
