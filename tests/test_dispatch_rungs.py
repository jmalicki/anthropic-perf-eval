"""Dispatch rungs (scripts/research/dispatch_rungs.py): every program proved on every path.

No scheduler_rs build: the programs are built in Python and proved by cfg_dataflow.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scripts.research import dispatch_rungs as rungs  # noqa: E402
from verification.cfg_dataflow import verify  # noqa: E402
from verification.kernel_dataflow import Terms  # noqa: E402

# One group, unloaded: executed cycles and per-path issues (alu, valu, load, store, flow).
EXPECTED = {
    "native-chain": (9, (11, 4, 3, 8, 5)),
    "861-dispatch": (13, (27, 4, 3, 0, 5)),
    "861-dispatch-store": (13, (11, 4, 3, 16, 5)),
    "native-dispatch": (19, (63, 3, 9, 0, 5)),
    "select-vselect": (24, (3, 25, 3, 0, 21)),
    "select-mobius": (14, (39, 46, 3, 0, 0)),
    "native-gather": (11, (8, 5, 8, 0, 3)),
}


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_every_program_is_proved_against_the_one_spec(name):
    row = rungs.run(name, 1)
    assert row["status"] == "PROVED", row["findings"]
    cycles, issues = EXPECTED[name]
    assert (row["cycles_worst"], row["cycles_best"]) == (cycles, cycles)
    assert [tuple(i[e] for e in rungs.ENGINES) for i in row["issues_per_path"]] == [issues]
    # Only the Boolean-bit domains (listed as one premise); no aliasing assumption, no
    # unproven select condition.
    assert len(row["assumptions"]) == 1 and "declared finite domains" in row["assumptions"][0]


def test_loaded_variant_is_proved_and_binds_capacity():
    row = rungs.run("native-gather", 1, 480, 240, 80, 40)
    assert row["status"] == "PROVED"
    # 40 cycles of background plus the program; LOAD binds: (8 + 80) / 2 = 44.
    assert row["cycles_worst"] == 44


def _check(program, groups=1):
    terms = Terms()
    bits = {rungs.group_inputs(g)[b] + l: (0, 1) for g in range(groups) for b in ("b0", "b1", "b2") for l in range(8)}
    return verify(program.code, rungs.spec(terms, program, groups, 0, 0), live_ins=rungs.live_ins(groups),
                  scratch_constants=program.constants, domains=bits, terms=terms,
                  tables=program.tables or None, order="time")


def test_wrong_case_in_the_861_form_is_refuted_with_its_key():
    program = rungs.build_861_dispatch(1)
    family = program.stages[-3][0]  # first case of the last pair's family (its first bundle)
    case = program.code[family]
    xor = list(case["alu"][0])
    xor[3] += 3  # read another record's node
    program.code[family] = {**case, "alu": [tuple(xor), *case["alu"][1:]]}
    report = _check(program)
    assert report.status == "REFUTED"
    assert any(f.keys and f.keys[-1][1] == family for f in report.findings)


def test_missing_case_in_the_861_form_is_rejected_against_its_table():
    program = rungs.build_861_dispatch(1)
    first_family = program.stages[len(program.stages) - 9]  # first pair's first bundles
    hole = first_family[5]
    program.code[hole] = {}
    report = _check(program)
    assert report.status == "REFUTED"
    assert any(f.kind == "target-outside-table" or (f.keys and f.keys[0][1] == hole) for f in report.findings)


@pytest.mark.parametrize("layout", ["frozen7", "local8"])
def test_native_chain_on_both_layouts_stores_only_into_the_indices_region(layout):
    row = rungs.run("native-chain", 1, layout=layout)
    assert row["status"] == "PROVED" and row["cycles_worst"] == 9 and row["cycles_exact"]
    assert row["contract"]["regions_written"] == ["indices"]
    assert row["contract"]["allowed"] == {"frame-preserving": True, "graded": True}


@pytest.mark.deep  # 33 s in CI; the native chain is proved at one group on every PR (the tests above)
def test_native_chain_matches_the_861_form_where_load_binds():
    # Four groups, background with FLOW at half: the 861 form takes 43, the gather 56.
    row = rungs.run("native-chain", 4, 480, 240, 80, 20)
    assert row["status"] == "PROVED" and row["cycles_worst"] == 43



def test_native_chain_workspace_covers_exactly_its_store_addresses():
    program = rungs.build_native_chain(4)
    assert program.workspace == rungs.stored_words(program.code, program.constants)
    assert max(program.workspace) == rungs.MEM_OUT + 100
