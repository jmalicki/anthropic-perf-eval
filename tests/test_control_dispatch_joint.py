import pytest
import problem
from upstream.tests import frozen_problem
from solver.control_dispatch import joint
from solver.count_bounds import providers as api


def count_floor(prob, cover):
    byid = {p.id: p for p in prob.providers}
    rows = [byid[x].work.resources() for x in cover]
    values = [prob.background.resources()[i] + sum(r[i] for r in rows) for i in range(4)]
    return max((x + y - 1) // y for x, y in zip(values, (60, 2, 2, 1)))


@pytest.mark.parametrize("background", [api.Work(), api.Work(alu=538), api.Work(flow=7)])
def test_joint_macro_and_exhaustive_covers_agree(background):
    prob = joint.problem(background)
    cs = list(joint.covers())
    for cover in cs:
        api.validate_cover(prob, cover)
    optimum = min(count_floor(prob, c) for c in cs)
    ties = {frozenset(c) for c in cs if count_floor(prob, c) == optimum}
    result = api.solve(prob, tie_limit=32)
    assert result["status"] == "OPTIMAL" and result["objective"] == optimum and result["ties_complete"]
    assert {frozenset(c) for c in result["covers"]} == ties


@pytest.mark.parametrize("module", [problem, frozen_problem])
def test_joint_real_lowering_all_covers_and_keys(module):
    results = {}
    for cover in joint.covers():
        elapsed = []
        for key in range(4):
            code = joint.materialize(cover, 7)
            m = module.Machine([0] * 32, [{}] * 7 + list(code), module.DebugInfo(scratch_map={}))
            s = m.cores[0].scratch
            s[1] = key >> 1
            s[2] = key & 1
            s[3] = 1
            s[8:11] = [20, 21, 22]
            s[16] = 23
            s[64:76] = range(12)
            s[80:84] = range(100, 104)
            m.enable_pause = False
            m.enable_debug = False
            m.run()
            assert m.mem[20:24] == [key, 4 + key, 8 + key, 100 + key]
            elapsed.append(m.cycle)
        assert len(set(elapsed)) == 1
        results[cover] = elapsed[0]
    best = min(results.values())
    assert best == 12
    assert any("user.0.dispatch.shared" in c and "user.1.select.shared" in c for c, v in results.items() if v == best)
    assert any("key.shared" in c for c, v in results.items() if v == best)


def test_macro_then_micro_matches_exhaustive_fixed_calendar_oracle():
    prob = joint.problem()
    macro = api.solve(prob, tie_limit=32)
    assert macro["status"] == "OPTIMAL" and macro["ties_complete"] and len(macro["covers"]) == 8
    times = {}
    for cover in joint.covers():
        observed = []
        for key in range(4):
            m = problem.Machine([0] * 32, list(joint.materialize(cover)), problem.DebugInfo(scratch_map={}))
            s = m.cores[0].scratch
            s[1] = key >> 1
            s[2] = key & 1
            s[3] = 1
            s[8:11] = [20, 21, 22]
            s[16] = 23
            s[64:76] = range(12)
            s[80:84] = range(100, 104)
            m.enable_pause = False
            m.enable_debug = False
            m.run()
            assert m.mem[20:24] == [key, 4 + key, 8 + key, 100 + key]
            derived = joint.static_path_cycles(cover, key)
            assert derived == m.cycle
            observed.append(derived)
        times[frozenset(cover)] = tuple(observed)
    # The macro's count winners are proposals, not a pruning rule. Include
    # every legal cover, including those with a larger count bound.
    micro = joint.micro_choose(times)
    brute = min(max(cost) for cost in times.values())
    ties = {c for c, cost in times.items() if max(cost) == brute}
    assert micro["status"] == "OPTIMAL" and micro["best"] == brute == 12
    assert set(micro["covers"]) == ties and len(ties) == 2
    assert micro["bools"] == 16 and micro["path_rows"] == 4
    assert any("user.0.dispatch.shared" in c and "user.1.select.shared" in c for c in ties)
    assert all("key.shared" in c for c in ties)


def test_joint_selected_payloads_are_equal_for_all_word_inputs():
    import z3

    x, y = z3.BitVecs("joint_x joint_y", 32)
    payload = z3.BitVecs(" ".join("joint_v" + str(i) for i in range(16)), 32)
    key = 2 * (x & 1) + (y & 1)
    for choice in range(4):
        solver = z3.Solver()
        solver.add(key == choice)
        for i in range(4):
            a, b, c, d = payload[4 * i : 4 * i + 4]
            tree = z3.If((x & 1) != 0, z3.If((y & 1) != 0, d, c), z3.If((y & 1) != 0, b, a))
            solver.push()
            solver.add(tree != payload[4 * i + choice])
            assert solver.check() == z3.unsat
            solver.pop()


def test_cutoff_retains_higher_count_jump_winner():
    # The independent observable scalar prefix is deliberately fixed before
    # this region. Its count is a real lower bound, not a timing estimate.
    background = api.Work(alu=714)
    prob = joint.problem(background)
    macro = api.solve(prob, tie_limit=32)
    assert macro["status"] == "OPTIMAL" and macro["objective"] == 12 and macro["ties_complete"]
    assert macro["higher_count_covers_unresolved"]
    all_covers = list(joint.covers())
    prefix = []
    for start in range(0, 714, 12):
        prefix.append({"alu": [("+", 814 + i, 100 + i, 3) for i in range(start, min(start + 12, 714))]})
    assert len(prefix) == 60
    times = {frozenset(c): tuple(60 + joint.static_path_cycles(c, k, 60) for k in range(4)) for c in all_covers}
    micro = joint.micro_choose(times)
    cutoff = micro["best"]
    assert micro["status"] == "OPTIMAL" and cutoff == 72 and len(micro["covers"]) == 2
    assert all(count_floor(prob, tuple(c)) == 13 for c in micro["covers"])
    assert all(count_floor(prob, tuple(c)) <= cutoff for c in micro["covers"])
    assert not set(micro["covers"]) & {frozenset(c) for c in macro["covers"]}
    assert min(max(times[frozenset(c)]) for c in macro["covers"]) == 75
    for module in (problem, frozen_problem):
        for cover in micro["covers"]:
            for key in range(4):
                code = prefix + list(joint.materialize(tuple(cover), 60))
                m = module.Machine([0] * 32, code, module.DebugInfo(scratch_map={}))
                s = m.cores[0].scratch
                s[1] = key >> 1
                s[2] = key & 1
                s[3] = 1
                s[8:11] = [20, 21, 22]
                s[16] = 23
                s[64:76] = range(12)
                s[80:84] = range(100, 104)
                inputs = [(0x1234 + i * 7) & 0xFFFFFFFF for i in range(714)]
                s[100:814] = inputs
                m.enable_pause = False
                m.enable_debug = False
                m.run()
                assert m.mem[20:24] == [key, 4 + key, 8 + key, 100 + key]
                assert s[814:1528] == [(x + 1) & 0xFFFFFFFF for x in inputs]
                assert m.cycle == cutoff
