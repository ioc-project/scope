#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""MCE finds the protocols' metrics through the ``metrics_computation_engine.plugins`` entry-point group.

The wheel bundles the ACCORD and CONCORD packages without their own metadata, so the group must be declared by Lite.
"""

import importlib
import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def _declared() -> dict[str, str]:
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]
    return project["entry-points"]["metrics_computation_engine.plugins"]


def test_every_declared_protocol_metric_resolves_to_a_class():
    for name, target in _declared().items():
        module, _, cls = target.partition(":")
        assert getattr(importlib.import_module(module), cls).__name__ == cls, name


def test_both_protocols_declare_their_metrics():
    declared = _declared()
    assert sum(name.startswith("Accord") for name in declared) == 21
    assert sum(name.startswith("Concord") for name in declared) == 25
