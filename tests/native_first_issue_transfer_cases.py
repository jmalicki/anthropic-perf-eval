"""Check source-structural first issue discovery without solving a model."""

from pathlib import Path

import pytest


def test_first_issue_discovery_rejects_ambiguous_core(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    for folder in ("packages/cpsat_lab", "docs/research/native-proof-strength"):
        monkeypatch.syspath_prepend(str(root / folder))

    from ortools.sat import cp_model_pb2

    from first_issue_transfer import ALU, VALU, initial_core_group

    source = cp_model_pb2.CpModelProto()
    source.variables.add(domain=[0, 1])
    source.variables.add(domain=[0, 1])
    tasks = [(ALU, i + 2, 0) for i in range(8)] + [(VALU, 10, ~0), (ALU, 11, 1)]
    symbols = {"issues": {(i, 0): None for i in range(len(tasks))}}
    bit, charges, optional = initial_core_group(source, tasks, symbols)
    assert bit == 0 and charges[0] == charges[~0] == 8 and optional == 1

    tasks.append((VALU, 12, None))
    symbols["issues"][(len(tasks) - 1, 0)] = None
    with pytest.raises(ValueError, match="one complementary"):
        initial_core_group(source, tasks, symbols)
