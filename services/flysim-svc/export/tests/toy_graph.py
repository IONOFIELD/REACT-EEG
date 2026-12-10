# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""A hand-built 10-neuron graph for unit tests of the export path.

This is a test harness for the *arithmetic* of the exporter, built in code at test time. It is not a
signal fixture, it is not committed as data, and none of it reaches REACT's test/ or public/ trees.
Body IDs are deliberately outside any real MaleCNS range (9_000_000_001+) and one exceeds 2^32.
"""
import numpy as np
import pandas as pd

BIG = 2**32 + 7          # checks that bodyIds above uint32 survive every step

BODY_IDS = [9_000_000_001, 9_000_000_002, 9_000_000_003, 9_000_000_004, 9_000_000_005,
            9_000_000_006, 9_000_000_007, 9_000_000_008, 9_000_000_009, BIG]

NEURONS = pd.DataFrame(dict(
    bodyId=BODY_IDS,
    type=["S1", "S1", "I1", "I2", "I3", "I3", "D1", "D1", "M1", "X1"],
    superclass=["sensory", "sensory", "central", "central", "central", "central",
                "descending_neuron", "descending_neuron", "motor", "central"],
    somaSide=["L", "R", "L", "R", "L", "R", "L", "R", "M", None],
))

# Synapse counts per neuron per ROI, both sides. Unit 9 (index 8, the motor neuron) has no row:
# it stands for a recorded cell neuPrint gave no roiInfo for.
ROI_SYNAPSES = pd.DataFrame([
    # bodyId,          roi,        pre,  post
    (9_000_000_001, "AMMC(L)",     30,    0),     # sensory: output only, all in one ROI
    (9_000_000_002, "AMMC(R)",     30,    0),
    (9_000_000_003, "AMMC(L)",     10,   20),
    (9_000_000_003, "GNG",         30,    5),     # pre split 1:3 between AMMC(L) and GNG
    (9_000_000_004, "GNG",         40,   40),
    (9_000_000_005, "GNG",         20,   10),
    (9_000_000_005, "SAD",         20,   30),     # pre split 1:1
    (9_000_000_006, "SAD",         25,   25),
    (9_000_000_007, "GNG",          5,   60),
    (9_000_000_008, "GNG",          5,   60),
    (BIG,           "SAD",         12,    3),
], columns=["bodyId", "roi", "pre", "post"])

EDGES = pd.DataFrame([
    # pre index -> post index, weight, transmitter (for the psp stub and for readers of the test)
    (0, 2, 12, "acetylcholine"), (1, 2, 9, "acetylcholine"), (2, 3, 15, "acetylcholine"),
    (3, 4, 7, "gaba"), (3, 6, 20, "acetylcholine"), (4, 5, 6, "glutamate"), (5, 7, 11, "acetylcholine"),
    (6, 8, 25, "acetylcholine"), (7, 8, 25, "acetylcholine"), (9, 4, 5, "acetylcholine"),
], columns=["pre", "post", "weight", "nt"])


def toy_spikes():
    """A short cascade: sensory cells fire at 200 ms, then one hop per ~3 ms."""
    t = np.array([0.200, 0.2005, 0.203, 0.206, 0.209, 0.212, 0.209, 0.215, 0.218, 0.250])
    u = np.array([0,     1,      2,     3,     4,     5,     6,     7,     8,     9])
    order = np.argsort(t, kind="stable")
    return u[order], t[order]
