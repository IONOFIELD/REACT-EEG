# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""WP3 asset builder: neuPrint roiInfo table, C3 manifest, somata.bin.

Outbound calls happen only when a caller runs ``build`` (neuPrint) or passes
``--fetch`` (skeletons, synapse coordinates, and any later GCS mesh pull).
The neuPrint token is read from the environment or the OS keychain and is
never written to disk.
"""

__version__ = "0.1.0"

DATASET = "male-cns:v1.0"
SCHEMA_VERSION = "assets/2"
BUILDER_NAME = "fly-assets"
