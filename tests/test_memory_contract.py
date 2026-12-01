"""Memory contract (solver/memory_contract.py, docs/EXECUTION_CONTRACT.md): parsing, legacy
records, the validator's enforcement on both header layouts, and the measured label.

The kernels are the archived native 897 witness (docs/research/897-witness, a values-only
16-round kernel) with a few bundles appended after its final pause, so no build is needed."""

import gzip
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import generate_ssa_kernel  # noqa: E402
from solver.memory_contract import (  # noqa: E402
    ContractViolation, MAY_OVERWRITE, MemoryContract, PRESERVED, run_and_check,
)

WITNESS = ROOT / "docs/research/897-witness/kernel.json.gz"
SHAPE = dict(forest_height=10, batch_size=256, rounds=16)
HEADER_WORD = 3  # forest_height in both layouts
A, V, SAVE = 1500, 1501, 1502  # scratch words free after the kernel's last bundle


def witness():
    data = json.loads(gzip.decompress(WITNESS.read_bytes()))
    return [{e: [tuple(op) for op in ops] for e, ops in b.items()} for b in data["instrs"]]


def writes_header(restore: bool):
    """The witness, then a store of 999 into header word 3; with restore, the entry value is
    saved first and stored back afterwards (a borrow)."""
    tail = [{"load": [("const", A, HEADER_WORD), ("const", V, 999)]}]
    if restore:
        tail.append({"load": [("load", SAVE, A)]})
    tail.append({"store": [("store", A, V)]})
    if restore:
        tail.append({"store": [("store", A, SAVE)]})
    return witness() + tail


def check(instrs, spec):
    return run_and_check(instrs, MemoryContract.parse(spec), **SHAPE, values_only=True)


# ---------------------------------------------------------------- contract values ----

def test_default_and_legacy_are_frame_preserving():
    default = MemoryContract.parse(None)
    assert default == MemoryContract.preset("frame-preserving") == MemoryContract.from_record({})
    assert default.name == "frame-preserving"
    assert default.preserved_regions() == ("header", "tree")
    assert default.layouts == ("frozen7", "local8")


def test_graded_allows_every_input_region_and_names_round_trip():
    graded = MemoryContract.parse("graded")
    assert graded.preserved_regions() == ()
    custom = MemoryContract.parse("frame-preserving,tree=may-overwrite,layouts=frozen7")
    assert custom.tree == MAY_OVERWRITE and custom.header == PRESERVED and custom.layouts == ("frozen7",)
    assert custom.name == "frame-preserving,tree=may-overwrite,layouts=frozen7"
    assert MemoryContract.parse(custom.to_json()) == custom
    assert MemoryContract.parse(custom.name) == custom


def test_values_are_always_writable_and_indices_are_an_output_under_full_output():
    strict = MemoryContract.parse("frame-preserving,indices=preserved")
    assert strict.may_write("values")
    assert not strict.may_write("indices") and strict.may_write("indices", values_only=False)
    with pytest.raises(ValueError):
        MemoryContract.parse("graded,values=preserved")
    with pytest.raises(ValueError):
        MemoryContract.parse("frame-preserving,stack=may-overwrite")


def test_require_write_names_the_region_and_the_contract():
    with pytest.raises(ContractViolation, match=r"header region.*'frame-preserving'"):
        MemoryContract.parse(None).require_write("header", what="a header spill")
    MemoryContract.parse("graded").require_write("header")


# ---------------------------------------------------------------- enforcement ----

def test_native_witness_is_frame_preserving_on_both_layouts():
    report = check(witness(), None)
    assert report["ok"], report["violations"]
    assert report["satisfies"] == ["frame-preserving", "graded"]
    assert {s["layout"] for s in report["samples"]} == {"frozen7", "local8"}
    for s in report["samples"]:
        assert s["effects"]["header"]["written"] == s["effects"]["tree"]["written"] == 0


def test_header_write_rejected_under_frame_preserving_accepted_and_labelled_under_graded():
    instrs = writes_header(restore=False)
    framed = check(instrs, "frame-preserving")
    assert not framed["ok"]
    assert all("header: 1 of" in v for v in framed["violations"]) and len(framed["violations"]) == 4
    graded = check(instrs, "graded")
    assert graded["ok"] and graded["satisfies"] == ["graded"]


def test_restore_on_every_path_passes_preserved():
    report = check(writes_header(restore=True), "frame-preserving")
    assert report["ok"], report["violations"]
    assert report["satisfies"] == ["frame-preserving", "graded"]
    header = report["samples"][0]["effects"]["header"]
    assert header["written"] == 1 and header["changed"] == 0


# ---------------------------------------------------------------- saved kernels ----

def save(tmp_path, instrs, contract=None):
    path = tmp_path / "kernel.json"
    generate_ssa_kernel.save_kernel_to_json(instrs, str(path), 10, 256, 16, 123, values_only=True,
                                            memory_contract=contract)
    return path


def test_default_saved_kernel_has_no_field_and_graded_records_it(tmp_path):
    assert "memory_contract" not in json.loads(save(tmp_path, witness()).read_text())
    recorded = json.loads(save(tmp_path, witness(), "graded").read_text())["memory_contract"]
    assert MemoryContract.parse(recorded) == MemoryContract.preset("graded")


def test_validate_only_enforces_the_recorded_contract(tmp_path):
    instrs = writes_header(restore=False)
    run = lambda path, **kw: generate_ssa_kernel.run_validate_only(str(path), 10, 256, 16, 123, **kw)  # noqa: E731
    legacy = save(tmp_path, instrs)  # no field: read as frame-preserving
    assert run(legacy) == 1
    assert run(legacy, memory_contract="graded") == 0  # an explicit flag overrides the file
    assert run(save(tmp_path, instrs, "graded")) == 0
    assert run(save(tmp_path, witness())) == 0


# ---------------------------------------------------------------- donor tapes ----

PUBLIC = ROOT / "artifacts/public-kernels"


@pytest.mark.parametrize("name", ["880", "864", "865", "861"])
def test_public_kernel_is_reported_with_the_regions_it_modifies(name):
    path = PUBLIC / f"{name}.kernel.json"
    if not path.exists():
        pytest.skip(f"{path} not cached (docs/research/public-kernels/README.md)")
    from scripts.memory_contract_report import report

    result = report(path, "frame-preserving", "frozen7")
    assert not result["ok"]
    assert result["satisfies"] == ["graded"]
    effects = result["samples"][0]["effects"]
    assert effects["header"]["changed"] > 0 and effects["tree"]["changed"] > 0
