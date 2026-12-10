# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Optional, research-only local embeddings for REACT-EEG.

Universal Brain Model weights are CC BY-NC 4.0 and are not shipped with this
package. The service binds to 127.0.0.1 and reads EDF files from local paths.
"""

from react_eeg_ml.constants import ML_PIPELINE_VERSION

__version__ = ML_PIPELINE_VERSION
