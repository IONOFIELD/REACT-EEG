# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Channel mapping without the model. Geometry checks run when MNE is installed."""

from __future__ import annotations

import unittest
from pathlib import Path

from react_eeg_ml.channels import (
    BIPOLAR_MESSAGE,
    classify_labels,
    prepare_recording,
    split_label,
)
from react_eeg_ml.constants import HOST, PINNED_REVISION, WEIGHTS_LICENSE, health_dict

# 10-05-style names, deliberately without the legacy T3/T4/T5/T6 spellings, so
# those labels have to alias onto T7/T8/P7/P8.
SCALP = """
Fp1 Fpz Fp2 AF7 AF3 AFz AF4 AF8 F7 F5 F3 F1 Fz F2 F4 F6 F8
FT9 FT7 FC5 FC3 FC1 FCz FC2 FC4 FC6 FT8 FT10 T9 T7 C5 C3 C1 Cz C2 C4 C6 T8 T10
TP7 CP5 CP3 CP1 CPz CP2 CP4 CP6 TP8 P7 P5 P3 P1 Pz P2 P4 P6 P8
PO7 PO3 POz PO4 PO8 O1 Oz O2 Iz
""".split()
MONTAGE = set(SCALP + ["A1", "A2", "M1", "M2"])

# Header of public/seed-edfs/MAT-S00-rest.edf (eegmat), read from the EDF label fields.
MAT_REST = [
    "EEG Fp1", "EEG Fp2", "EEG F3", "EEG F4", "EEG F7", "EEG F8",
    "EEG T3", "EEG T4", "EEG C3", "EEG C4", "EEG T5", "EEG T6",
    "EEG P3", "EEG P4", "EEG O1", "EEG O2", "EEG Fz", "EEG Cz", "EEG Pz",
    "EEG A2-A1", "ECG ECG", "EDF Annotations",
]

CHB = [
    "FP1-F7", "F7-T7", "T7-P7", "P7-O1", "FP1-F3", "F3-C3", "C3-P3", "P3-O1",
    "FP2-F4", "F4-C4", "C4-P4", "P4-O2", "FP2-F8", "F8-T8", "T8-P8", "P8-O2",
    "FZ-CZ", "CZ-PZ",
]

ROOT = Path(__file__).resolve().parents[2]
MAT_PATH = ROOT / "public" / "seed-edfs" / "MAT-S00-rest.edf"


class SplitAndClassifyTest(unittest.TestCase):
    def test_split_matches_the_js_label_rules(self):
        self.assertEqual(split_label("EEG Fp1-Ref"), ("EEG", "Fp1", "Ref"))
        self.assertEqual(split_label("Fc3."), (None, "Fc3", None))
        self.assertEqual(split_label("C5.."), (None, "C5", None))
        self.assertEqual(split_label("FP1-F7"), (None, "FP1", "F7"))
        self.assertEqual(split_label("EEG Fpz-Cz"), ("EEG", "Fpz", "Cz"))
        self.assertEqual(split_label("EEG A2-A1"), ("EEG", "A2", "A1"))

    def test_referential_suffix_is_the_electrode_not_a_derivation(self):
        result = classify_labels(["EEG Fp1-Ref", "Fp1-A1", "EEG FP1-LE", "Fcz."], MONTAGE)
        self.assertIsNone(result.rejected)
        # One Fp1 is kept; the other two spellings of the same site are duplicates.
        self.assertEqual([d.canonical for d in result.kept], ["Fp1", "FCz"])
        self.assertEqual([d.action for d in result.decisions], ["keep", "drop", "drop", "keep"])
        self.assertEqual(result.decisions[1].kind, "duplicate")
        self.assertEqual(result.decisions[0].kind, "referential")

    def test_mat_rest_keeps_19_scalp_channels_and_drops_the_ear_derivation(self):
        result = classify_labels(MAT_REST, MONTAGE)
        self.assertIsNone(result.rejected, result.message)
        kept = [d.canonical for d in result.kept]
        self.assertEqual(kept, [
            "Fp1", "Fp2", "F3", "F4", "F7", "F8", "T7", "T8", "C3", "C4",
            "P7", "P8", "P3", "P4", "O1", "O2", "Fz", "Cz", "Pz",
        ])
        by_label = {d.label: d for d in result.decisions}
        self.assertEqual(by_label["EEG T3"].alias_from, "T3")
        self.assertIn("legacy 10-20", by_label["EEG T3"].reason)
        self.assertEqual(by_label["EEG A2-A1"].kind, "reference-derivation")
        self.assertEqual(by_label["EEG A2-A1"].action, "drop")
        self.assertEqual(by_label["ECG ECG"].kind, "non-eeg")
        self.assertEqual(by_label["EDF Annotations"].kind, "annotation")

    def test_legacy_name_is_kept_when_the_montage_spells_it(self):
        result = classify_labels(["T3"], MONTAGE | {"T3"})
        self.assertEqual(result.kept[0].canonical, "T3")
        self.assertIsNone(result.kept[0].alias_from)

    def test_bipolar_recording_is_refused(self):
        result = classify_labels(CHB, MONTAGE)
        self.assertEqual(result.rejected, "bipolar")
        self.assertEqual(result.message, BIPOLAR_MESSAGE)
        self.assertEqual(result.kept, [])
        self.assertTrue(all(d.kind == "derived" for d in result.decisions))

    def test_sleep_edf_style_derivations_are_refused(self):
        labels = ["EEG Fpz-Cz", "EEG Pz-Oz", "EOG horizontal", "EMG submental"]
        result = classify_labels(labels, MONTAGE)
        self.assertEqual(result.rejected, "bipolar")
        self.assertEqual(result.decisions[2].kind, "non-eeg")

    def test_no_scalp_channels(self):
        result = classify_labels(["ECG ECG", "EDF Annotations", "EEG A2-A1"], MONTAGE)
        self.assertEqual(result.rejected, "no-eeg")

    def test_dotted_10_10_names(self):
        result = classify_labels(["Fc5.", "C5..", "Cz..", "EDF Annotations"], MONTAGE)
        self.assertIsNone(result.rejected)
        self.assertEqual([d.canonical for d in result.kept], ["FC5", "C5", "Cz"])


class PinsTest(unittest.TestCase):
    def test_service_is_loopback_and_weights_are_not_bundled(self):
        self.assertEqual(HOST, "127.0.0.1")
        self.assertEqual(len(PINNED_REVISION), 40)
        self.assertEqual(WEIGHTS_LICENSE, "CC-BY-NC-4.0")
        health = health_dict(loaded=False)
        self.assertFalse(health["weightsBundled"])
        self.assertTrue(health["researchOnly"])
        self.assertTrue(health["notDiagnostic"])
        self.assertEqual(health["host"], "127.0.0.1")
        self.assertEqual(health["revision"], PINNED_REVISION)


class RealEdfTest(unittest.TestCase):
    def test_mat_rest_mni305_geometry(self):
        try:
            import mne  # noqa: F401
        except ImportError:
            self.skipTest("mne is not installed")
        self.assertTrue(MAT_PATH.is_file(), MAT_PATH)
        prepared = prepare_recording(MAT_PATH, MAT_REST)
        kept = {d.canonical: d for d in prepared.classification.kept}
        self.assertEqual(len(kept), 19)
        # Current MNE spells the legacy temporal sites as T3/T4/T5/T6 inside the
        # 10-05 montage, so they are kept under those names. The alias onto
        # T7/T8/P7/P8 is covered above for a montage that only has the modern names.
        temporal = next(d for d in prepared.classification.decisions if d.label == "EEG T3")
        self.assertEqual(temporal.action, "keep")
        self.assertIn(temporal.canonical, {"T3", "T7"})
        self.assertNotIn("A2", [d.canonical for d in prepared.classification.kept])
        dropped = {d.label: d.kind for d in prepared.classification.decisions if d.action == "drop"}
        self.assertIn("EEG A2-A1", dropped)
        self.assertIn("ECG ECG", dropped)
        self.assertEqual(dropped.get("EDF Annotations"), "annotation")

        def xyz(name):
            return kept[name].mni305

        fp1, fp2, o1, cz = xyz("Fp1"), xyz("Fp2"), xyz("O1"), xyz("Cz")
        # MNI305 / fsaverage RAS: +X right, +Y anterior, +Z superior. Metres.
        self.assertLess(fp1[0], 0.0)
        self.assertGreater(fp2[0], 0.0)
        self.assertGreater(fp1[1], o1[1])
        self.assertGreater(cz[2], 0.0)
        for name, decision in kept.items():
            pos = decision.mni305
            norm = sum(v * v for v in pos) ** 0.5
            self.assertGreater(norm, 0.02, name)
            self.assertLess(norm, 0.15, name)


if __name__ == "__main__":
    unittest.main()
