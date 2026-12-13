# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Put this service and the pinned FLYCNS checkout on the path before any test imports them.

``FLYCNS_DT_MS`` has to be set before ``flycns.model`` is imported. Tests that need a
different dt run in a subprocess.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

FLYCNS_ROOT = os.environ.get("FLYCNS_ROOT", "/tmp/FLYCNS")
os.environ.setdefault("FLYCNS_ROOT", FLYCNS_ROOT)
os.environ.setdefault("FLYCNS_DT_MS", "0.1")
os.environ.setdefault("FLYCNS_CODEGEN", "numpy")

SVC_ROOT = Path(__file__).resolve().parents[1]
for entry in (str(SVC_ROOT), FLYCNS_ROOT):
    if entry not in sys.path:
        sys.path.insert(0, entry)
