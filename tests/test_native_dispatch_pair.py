import pytest
import z3
import problem
from upstream.tests import frozen_problem
from scripts.research.native_dispatch_pair import (
    materialize,
    materialize_from_bits,
    fragment_for_candidate,
)


@pytest.mark.parametrize("module", [problem, frozen_problem])
@pytest.mark.parametrize("base", [0, 7])
def test_all_pair_keys_on_real_machine(module, base):
    code = materialize(base)
    records = [101 + 7 * i for i in range(24)]
    for key in range(64):
        a, b = divmod(key, 8)
        selectors = [a, b] * 4
        m = module.Machine(
            [], [{}] * base + list(code), module.DebugInfo(scratch_map={})
        )
        s = m.cores[0].scratch
        s[1:9] = selectors
        s[9] = 7
        s[32:56] = records
        m.enable_debug = False
        m.enable_pause = False
        m.run()
        assert s[64:88] == [records[3 * x + j] for x in selectors for j in range(3)]
        assert m.cycle == 11


def test_pair_semantics_all_word_payloads_and_unequal_lane_keys():
    records = z3.BitVecs(" ".join(f"record{i}" for i in range(24)), 32)
    a, b = z3.BitVecs("lane_a lane_b", 32)
    for key in range(64):
        x, y = divmod(key, 8)
        solver = z3.Solver()
        solver.add((a & 7) == x, (b & 7) == y)
        for lane, idx in ((a, x), (b, y)):
            for field in range(3):
                expected = records[field]
                for k in range(1, 8):
                    expected = z3.If((lane & 7) == k, records[3 * k + field], expected)
                solver.push()
                solver.add(expected != records[3 * idx + field])
                assert solver.check() == z3.unsat
                solver.pop()


def test_relocation_guard():
    with pytest.raises(ValueError):
        materialize(True)
    with pytest.raises(ValueError):
        materialize(2**32 - 263)


@pytest.mark.parametrize("module", [problem, frozen_problem])
def test_each_pair_can_choose_independently(module):
    code = materialize()
    records = [300 + i for i in range(24)]
    for pair in range(4):
        for key in range(64):
            a, b = divmod(key, 8)
            selectors = [7, 0, 2, 5, 4, 1, 6, 3]
            selectors[2 * pair : 2 * pair + 2] = [a, b]
            m = module.Machine([], list(code), module.DebugInfo(scratch_map={}))
            s = m.cores[0].scratch
            s[1:9] = selectors
            s[9] = 7
            s[32:56] = records
            m.enable_pause = False
            m.enable_debug = False
            m.run()
            assert s[64:88] == [
                records[3 * (x & 7) + j] for x in selectors for j in range(3)
            ]


@pytest.mark.parametrize("module", [problem, frozen_problem])
def test_key_formation_from_three_bit_vectors(module):
    records = [900 + i for i in range(24)]
    for seed in range(64):
        selectors = [(seed + 3 * i) % 8 for i in range(8)]
        code = materialize_from_bits(5)
        m = module.Machine([], [{}] * 5 + list(code), module.DebugInfo(scratch_map={}))
        s = m.cores[0].scratch
        s[32:56] = records
        s[128:136] = [(x >> 2) & 1 for x in selectors]
        s[136:144] = [(x >> 1) & 1 for x in selectors]
        s[144:152] = [x & 1 for x in selectors]
        m.enable_pause = False
        m.enable_debug = False
        m.run()
        assert s[64:88] == [records[3 * x + j] for x in selectors for j in range(3)]
        assert m.cycle == 15


def test_real_895_ssa_candidate_binds_all_outputs_when_fixture_available():
    import os
    from pathlib import Path
    from scripts.research.native_dispatch_bound import analyze

    directory = os.environ.get("NATIVE_DISPATCH_FIXTURE_DIR")
    if not directory:
        pytest.skip("set NATIVE_DISPATCH_FIXTURE_DIR to the rebuilt 895 fixture")
    ssa = Path(directory) / "graded.ssa.json"
    kernel = Path(directory) / "graded.kernel.json"
    if not ssa.exists() or not kernel.exists():
        pytest.skip("external rebuilt 895 fixture unavailable")
    candidate = analyze(ssa, kernel)["candidates"][0]
    region = fragment_for_candidate(candidate)
    assert region["bit_inputs"] == (24390, 24806, 25350)
    assert len(region["field_outputs"]) == 8 and all(
        len(row) == 3 for row in region["field_outputs"]
    )
    assert region["record_offsets"] == (245, 242, 239, 236, 233, 230, 227, 224)
    assert not region["native_emitter_integrated"] and len(region["obligations"]) == 5
    records = [1000 + i for i in range(24)]
    ascending = [
        word for k in reversed(range(8)) for word in records[3 * k : 3 * k + 3]
    ]
    for module in (problem, frozen_problem):
        m = module.Machine(
            [], list(region["instructions"]), module.DebugInfo(scratch_map={})
        )
        s = m.cores[0].scratch
        s[32:56] = ascending
        s[128:136] = [k >> 2 for k in range(8)]
        s[136:144] = [(k >> 1) & 1 for k in range(8)]
        s[144:152] = [k & 1 for k in range(8)]
        m.enable_pause = False
        m.enable_debug = False
        m.run()
        assert s[64:88] == records and m.cycle == 15
    with pytest.raises(ValueError):
        fragment_for_candidate(candidate | {"record_offsets": [0] * 8})
