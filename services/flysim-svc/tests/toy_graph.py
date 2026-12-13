# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""A few neurons built in memory at test time. Not a signal fixture and not written under test/ or public/."""
from __future__ import annotations

import pandas as pd

BIG = 2**32 + 7


def toy_graph():
    """LC4 (stimulus type in LOOM_TUNING) -> INT -> DNp01, plus one cell whose id does not fit in uint32."""
    neurons = pd.DataFrame([
        {"bodyId": 9000000001, "type": "LC4", "superclass": "visual_projection", "somaSide": "L", "dominant_roi": "LOP(R)"},
        {"bodyId": 9000000002, "type": "LC4", "superclass": "visual_projection", "somaSide": "R", "dominant_roi": "LOP(L)"},
        {"bodyId": 9000000003, "type": "INT", "superclass": "central", "somaSide": "L", "dominant_roi": "GNG"},
        {"bodyId": 9000000004, "type": "INT", "superclass": "central", "somaSide": "R", "dominant_roi": "GNG"},
        {"bodyId": 9000000005, "type": "DNp01", "superclass": "descending_neuron", "somaSide": "L", "dominant_roi": "GNG"},
        {"bodyId": 9000000006, "type": "DNp01", "superclass": "descending_neuron", "somaSide": "R", "dominant_roi": "GNG"},
        {"bodyId": BIG, "type": "X1", "superclass": "central", "somaSide": "M", "dominant_roi": None},
    ])
    edges = []
    for pre in (9000000001, 9000000002):
        for post in (9000000003, 9000000004):
            edges.append({"pre": pre, "post": post, "weight": 400, "nt": "acetylcholine", "sign": 1})
    for pre in (9000000003, 9000000004):
        for post in (9000000005, 9000000006):
            edges.append({"pre": pre, "post": post, "weight": 400, "nt": "acetylcholine", "sign": 1})
    edges.append({"pre": BIG, "post": 9000000005, "weight": 5, "nt": "acetylcholine", "sign": 1})
    return neurons, pd.DataFrame(edges)


def auditory_neurons():
    return pd.DataFrame([
        {"bodyId": 1, "type": "JO-A1", "subclass": "auditory", "superclass": "cb_sensory", "somaSide": "L"},
        {"bodyId": 2, "type": "JO-B1_a", "subclass": "auditory", "superclass": "cb_sensory", "somaSide": "R"},
        {"bodyId": 3, "type": "JO-C_unclear", "subclass": "auditory", "superclass": "cb_sensory", "somaSide": "L"},
        {"bodyId": 4, "type": "LB3a", "subclass": "labellar bristle", "superclass": "cb_sensory", "somaSide": "L"},
        {"bodyId": 5, "type": "LC4", "subclass": None, "superclass": "visual_projection", "somaSide": "L"},
    ])
