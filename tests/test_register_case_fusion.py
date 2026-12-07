import pytest

from scripts.research.dispatch_rungs import CAPS, access
from solver.control_dispatch.fusion import fuse_register_cases


def body(slot, jump):
    return {"alu": [slot], "flow": [jump]}


def fuse(left, right):
    return fuse_register_cases(left, right, next_jump=("jump", 20), capacity=CAPS, scratch_access=access)


@pytest.mark.parametrize("slot", [("+", 5, 4, 0), ("+", 4, 6, 0), ("//", 5, 6, 7)])
def test_refuses_dependency_duplicate_write_or_possible_fault(slot):
    left = [body(("+", 4, 1, 2), ("jump_indirect", 3))]
    with pytest.raises(ValueError):
        fuse(left, [body(slot, ("jump", 16))])


def test_preserves_old_value_read_when_right_redefines_it():
    left = [body(("+", 4, 1, k), ("jump_indirect", 3)) for k in (5, 6)]
    right = [body(("^", 1, 7, k), ("jump", 16)) for k in (8, 9)]
    cases = fuse(left, right)
    assert len(cases) == 4
    assert all(
        cases[2 * i + j] == {"alu": a["alu"] + b["alu"], "flow": [("jump", 20)]}
        for i, a in enumerate(left)
        for j, b in enumerate(right)
    )


def test_lookup_proof_checks_copy_zero(monkeypatch):
    from scripts.research import wide_finite_lookup as wide

    program = wide.build_wide(1, layout="frozen7", case_origin=128)
    program.constants[0] = 1
    monkeypatch.setattr(wide, "build_wide", lambda *args, **kwargs: program)
    with pytest.raises(ValueError, match="prefix failed"):
        wide.verify_wide(1, layout="frozen7", case_origin=128)
