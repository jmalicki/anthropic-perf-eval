"""Tests for verification.cfg_dataflow (all-path symbolic replay of kernels with jumps).

Needs no scheduler_rs build: every program here is hand-written or comes from the
control-dispatch switch provider.
"""

import copy
import os
import sys

import pytest
import z3

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from solver.control_dispatch import paths  # noqa: E402
from solver.control_dispatch.switch import materialize  # noqa: E402
from verification.cfg_dataflow import (  # noqa: E402
    ASSUMPTION_D,
    Spec,
    format_report,
    spec_from_program,
    spec_from_ssa,
    verify,
)
from verification.kernel_dataflow import Terms  # noqa: E402

# Switch ABI (solver/control_dispatch/switch.py): s1, s2 selector inputs, s3 = 1, s0 = 0,
# payloads s64..75, three distinct output addresses s8..10.
SWITCH_LIVE_INS = [1, 2, *range(8, 11), *range(64, 76)]
SWITCH_CONSTANTS = {3: 1}
S8, S9, S10 = (z3.BitVec(f"s{a}", 32) for a in (8, 9, 10))
SWITCH_PREMISES = [z3.Distinct(S8, S9, S10)]


def _code(alt):
    return [copy.deepcopy(dict(b)) for b in alt.instructions]


def _check_switch(kernel, *, tables=None, merge=True, premises=SWITCH_PREMISES):
    reference = _code(materialize("select"))
    return verify(
        kernel,
        lambda m: spec_from_program(m, reference, []),
        live_ins=SWITCH_LIVE_INS,
        scratch_constants=SWITCH_CONSTANTS,
        tables=tables,
        merge=merge,
        premises=premises,
    )


@pytest.mark.parametrize("merge", [True, False], ids=["merged", "per-path"])
def test_switch_dispatch_equals_select_on_every_key(merge):
    dispatch = materialize("dispatch")
    report = _check_switch(_code(dispatch), tables={4: dispatch.case_pcs}, merge=merge)
    assert report.ok, format_report(report)
    # One indirect jump with exactly the four case PCs; every path takes 8 cycles,
    # which is what the provider claims (Alternative.path_cycles).
    assert [(f.pc, f.targets) for f in report.forks] == [(4, dispatch.case_pcs)]
    assert report.cycle_values == (8,) == tuple(set(dispatch.path_cycles))
    # The premise that the three output addresses differ discharges Assumption D.
    assert not any(a.startswith(ASSUMPTION_D) for a in report.assumptions)
    if not merge:
        assert sorted(report.path_cycles) == [(((4, pc),), 8) for pc in dispatch.case_pcs]


def test_switch_without_distinct_addresses_states_assumption_d():
    report = _check_switch(_code(materialize("dispatch")), premises=())
    assert report.ok
    assert any(a.startswith(ASSUMPTION_D) for a in report.assumptions)


def test_switch_relocated_dispatch_is_proved():
    dispatch = materialize("dispatch", base_pc=0)
    # Relocation changes absolute targets only; prove the relocated copy at base 0 too
    # and check the declared table is what the jump reaches.
    report = _check_switch(_code(dispatch), tables={4: dispatch.case_pcs})
    assert report.ok and report.forks[0].targets == dispatch.case_pcs


@pytest.mark.parametrize("merge", [True, False], ids=["merged", "per-path"])
def test_broken_case_body_is_refuted_with_key_and_cycle(merge):
    dispatch = materialize("dispatch")
    code = _code(dispatch)
    # Case for key 2 (pc 7) copies payload 3 of output 0 instead of payload 2.
    case = dispatch.case_pcs[2]
    alu = code[case]["alu"]
    assert alu[0] == ("+", 50, 66, 0)
    code[case]["alu"] = [("+", 50, 67, 0), *alu[1:]]
    report = _check_switch(code, tables={4: dispatch.case_pcs}, merge=merge)
    assert report.status == "REFUTED", format_report(report)
    bad = [f for f in report.findings if f.kind == "wrong-effect"]
    assert len(bad) == 1
    finding = bad[0]
    assert finding.keys == ((4, case),)
    # Bundles 0..4 are cycles 0..4; the case body is cycle 5 (pc 7).
    assert (finding.cycle, finding.pc) == (5, case)
    # The witness input really selects key 2 (selector0 bit 1, selector1 bit 0).
    assert (finding.witness["s1"] & 1, finding.witness["s2"] & 1) == (1, 0)
    assert "mem[" in finding.message


def test_missing_case_is_rejected_against_the_declared_table():
    dispatch = materialize("dispatch")
    code = _code(dispatch)
    missing = dispatch.case_pcs[3]
    code[missing] = {}  # the slot for key 3 is padding
    declared = dispatch.case_pcs[:3]
    report = _check_switch(code, tables={4: declared})
    assert report.status == "REFUTED"
    outside = [f for f in report.findings if f.kind == "target-outside-table"]
    assert len(outside) == 1
    assert outside[0].keys == ((4, missing),)
    assert (outside[0].pc, outside[0].cycle) == (4, 4)
    assert (outside[0].witness["s1"] & 1, outside[0].witness["s2"] & 1) == (1, 1)


def test_missing_case_without_table_is_caught_by_effects():
    # Without a declared table the jump slides through the empty bundle into the
    # exit, which stores stale scratch: refuted on that key's path.
    dispatch = materialize("dispatch")
    code = _code(dispatch)
    code[dispatch.case_pcs[3]] = {}
    report = _check_switch(code)
    bad = [f for f in report.findings if f.kind == "wrong-effect"]
    assert bad and all(f.keys == ((4, dispatch.case_pcs[3]),) for f in bad)


def test_target_outside_code_table_is_rejected():
    dispatch = materialize("dispatch")
    code = _code(dispatch)
    # Off-by-one table base: key 3 now jumps to the exit bundle.
    code[3] = {"flow": [("add_imm", 15, 14, dispatch.case_pcs[0] + 1)]}
    report = _check_switch(code, tables={4: dispatch.case_pcs})
    outside = [f for f in report.findings if f.kind == "target-outside-table"]
    assert [f.keys[-1][1] for f in outside] == [dispatch.case_pcs[-1] + 1]


def _correlated():
    code, cases = paths.correlated_example()
    code = [copy.deepcopy(b) for b in code]
    reference = [{"alu": [("+", 100, 100, 3)]} for _ in range(5)]
    return code, cases, reference


def test_worst_case_is_exact_for_correlated_branches():
    # Two branches on the same bit: the paths take 7 cycles each, but independent
    # stage maxima would say 10 (solver/control_dispatch/paths.py).
    code, cases, reference = _correlated()
    summary = paths.summarize([c.key for c in cases], cases)
    report = verify(code, lambda m: spec_from_program(m, reference, [100]), live_ins=[1, 3, 100])
    assert report.ok, format_report(report)
    assert report.cycles_max == summary["worst_case"] == 7
    assert report.cycles_exact  # 7 is reached by an input: exact, not an upper bound
    assert summary["independent_stage_maxima"] == 10
    report = verify(code, lambda m: spec_from_program(m, reference, [100]), live_ins=[1, 3, 100], merge=False)
    assert report.ok and sorted(c for _, c in report.path_cycles) == [7, 7]


def test_uneven_paths_report_every_length():
    # if s1: three adds, else one add and a jump; then a shared bundle.
    code = [
        {"flow": [("cond_jump", 1, 3)]},  # 0
        {"alu": [("+", 5, 5, 3)]},  # 1: false arm
        {"flow": [("jump", 6)]},  # 2
        {"alu": [("+", 5, 5, 3)]},  # 3: true arm
        {"alu": [("+", 5, 5, 3)]},  # 4
        {"alu": [("+", 5, 5, 3)], "flow": [("jump", 6)]},  # 5
        {"alu": [("+", 6, 5, 0)]},  # 6: join
    ]
    terms = Terms()
    s1, s3, s5 = (terms._intern(("in", a)) for a in (1, 3, 5))
    false_arm = terms.binop("+", s5, s3)
    true_arm = terms.binop("+", terms.binop("+", false_arm, s3), s3)
    taken = terms.binop("<", terms.const(0), s1)
    want = terms.select(taken, true_arm, false_arm)
    report = verify(code, Spec({6: want}, {}), live_ins=[1, 3, 5], terms=terms)
    assert report.ok, format_report(report)
    assert report.cycle_values == (4, 5)  # false: 0,1,2,6; true: 0,3,4,5,6


def test_cond_jump_rel_and_halt():
    code = [
        {"flow": [("cond_jump_rel", 1, 1)]},  # 0: if s1 skip pc 1
        {"alu": [("+", 7, 7, 3)], "flow": [("halt",)]},  # 1: s7 += 1 and stop
        {"alu": [("-", 7, 7, 3)]},  # 2
    ]
    terms = Terms()
    s1, s3, s7 = (terms._intern(("in", a)) for a in (1, 3, 7))
    want = terms.select(terms.binop("<", terms.const(0), s1), terms.binop("-", s7, s3), terms.binop("+", s7, s3))
    report = verify(code, Spec({7: want}, {}), live_ins=[1, 3, 7], terms=terms)
    assert report.ok, format_report(report)
    assert report.cycle_values == (2,)


def test_infeasible_branch_is_pruned():
    # s9 = s1 & 1 is 0 or 1, so cond_jump on (s9 < 2) == 0 can never be taken.
    code = [
        {"alu": [("&", 9, 1, 3)]},
        {"alu": [("<", 10, 9, 4)]},
        {"alu": [("==", 11, 10, 0)]},
        {"flow": [("cond_jump", 11, 6)]},
        {"alu": [("+", 12, 1, 0)]},
        {"flow": [("halt",)]},
        {"alu": [("*", 12, 1, 1)]},  # unreachable: would be wrong
    ]
    terms = Terms()
    report = verify(
        code, Spec({12: terms._intern(("in", 1))}, {}), live_ins=[1], terms=terms, scratch_constants={3: 1, 4: 2}
    )
    assert report.ok, format_report(report)
    assert report.cycle_values == (6,)


def test_indirect_target_enumeration_needs_no_metadata():
    # Target = 10 + (s1 & 3): four cases, each storing its key into mem[s2]; the spec
    # stores s1 & 3. No table declared: Z3 enumerates the targets itself.
    code = [{"alu": [("&", 20, 1, 4)]}, {"flow": [("add_imm", 21, 20, 10)]}, {"flow": [("jump_indirect", 21)]}]
    code += [{}] * (10 - len(code))
    for key in range(4):
        code.append({"load": [("const", 22, key)], "flow": [("jump", 14)]})
    code.append({"store": [("store", 2, 22)]})
    terms = Terms()
    s1, s2 = (terms._intern(("in", a)) for a in (1, 2))
    want = terms.binop("&", s1, terms.const(3))
    report = verify(code, Spec({}, {s2: want}), live_ins=[1, 2], scratch_constants={4: 3}, terms=terms)
    assert report.ok, format_report(report)
    assert report.forks[0].targets == (10, 11, 12, 13)
    assert report.cycle_values == (5,)  # padding bundles are not executed or counted


def test_ssa_spec_for_a_whole_kernel():
    # SSA: v3 = mem[10] + 1; mem[20] = v3. Kernel: branch on the low bit of the load and
    # compute the same value two ways (add vs add_imm).
    def op(i, opcode, srcs, dest=None):
        return {"id": i, "opcode": opcode, "srcs": srcs, "dest": dest, "cycle": 0, "source_info": {}}

    vreg = lambda v: {"VReg": {"id": v}}  # noqa: E731
    sched = {
        "vector_group_lanes": {},
        "ssa_ops": [
            op(0, "const", [{"Imm": 10}], "v1"),
            op(1, "load", [vreg(1)], "v2"),
            op(2, "const", [{"Imm": 1}], "v4"),
            op(3, "+", [vreg(2), vreg(4)], "v3"),
            op(4, "const", [{"Imm": 20}], "v5"),
            op(5, "store", [vreg(5), vreg(3)]),
        ],
    }
    code = [
        {"load": [("const", 1, 10), ("const", 2, 1)]},
        {"load": [("load", 3, 1)], "flow": [("add_imm", 7, 0, 20)]},
        {"alu": [("&", 4, 3, 2)]},
        {"flow": [("cond_jump", 4, 6)]},
        {"alu": [("+", 5, 3, 2)]},
        {"flow": [("jump", 7)]},
        {"flow": [("add_imm", 5, 3, 1)]},
        {"store": [("store", 7, 5)]},
    ]
    terms = Terms()
    report = verify(code, spec_from_ssa(terms, sched), terms=terms)
    assert report.ok, format_report(report)
    assert report.cycle_values == (6, 7)  # odd: 0,1,2,3,6,7; even: 0,1,2,3,4,5,7
    code[6] = {"flow": [("add_imm", 5, 3, 2)]}  # odd inputs now add 2
    terms = Terms()
    report = verify(code, spec_from_ssa(terms, sched), terms=terms)
    assert report.status == "REFUTED"
    (finding,) = report.findings
    assert finding.keys == () and (finding.cycle, finding.pc) == (4, 6)


def _interleaved_chain():
    """Two 4-way stages whose case tables are interleaved like the public 861's.

    Stage 1 (key s1 & 3) has its cases at pcs 20..23 and each case jumps straight into
    stage 2's table at pcs 10..13 (key (s1 >> 2) & 3), which jumps to the exit at 30:
    stage 2's table is *below* stage 1's, and there is no rejoin between the stages.
    Result: mem[s6] = s5 + p[k1] + q[k2], payloads p = s40..43 and q = s50..53.
    """
    code = [{}] * 31
    code[0] = {"alu": [("&", 20, 1, 3), (">>", 21, 1, 4)]}
    code[1] = {"alu": [("&", 21, 21, 3)], "flow": [("add_imm", 22, 20, 20)]}
    code[2] = {"flow": [("add_imm", 23, 21, 10)]}
    code[3] = {"flow": [("jump_indirect", 22)]}
    for k in range(4):
        code[20 + k] = {"alu": [("+", 30, 5, 40 + k)], "flow": [("jump_indirect", 23)]}
        code[10 + k] = {"alu": [("+", 31, 30, 50 + k)], "flow": [("jump", 30)]}
    code[30] = {"store": [("store", 6, 31)]}
    terms = Terms()
    s = {a: terms._intern(("in", a)) for a in (1, 5, 6, *range(40, 44), *range(50, 54))}

    def pick(key, base):
        out = s[base + 3]
        for k in (2, 1, 0):
            out = terms.select(terms.binop("==", key, terms.const(k)), s[base + k], out)
        return out

    k1 = terms.binop("&", s[1], terms.const(3))
    k2 = terms.binop("&", terms.binop(">>", s[1], terms.const(2)), terms.const(3))
    want = terms.binop("+", terms.binop("+", s[5], pick(k1, 40)), pick(k2, 50))
    live = [1, 5, 6, *range(40, 44), *range(50, 54)]
    return code, terms, Spec({}, {s[6]: want}), live


def test_time_order_merges_interleaved_dispatch_chain():
    reports = {}
    for order in ("pc", "time"):
        code, terms, spec, live = _interleaved_chain()
        reports[order] = verify(
            code,
            spec,
            live_ins=live,
            scratch_constants={3: 3, 4: 2},
            terms=terms,
            order=order,
            tables={3: range(20, 24), **{20 + k: range(10, 14) for k in range(4)}},
        )
        assert reports[order].ok, format_report(reports[order])
        assert reports[order].cycle_values == (7,)  # pcs 0-3, one case per stage, exit
    # PC order runs stage 2 before stage 1 has finished, so nothing merges between the
    # stages and the exit runs once per path (16); time order merges them first (4).
    assert reports["time"].bundles_executed < reports["pc"].bundles_executed


def test_split_target_conditions_need_no_z3():
    code, terms, spec, live = _interleaved_chain()
    report = verify(code, None, live_ins=live, scratch_constants={3: 3, 4: 2}, terms=terms, order="time")
    assert report.status == "EXPLORED"
    # Both stages split on the leaves s1 & 3 and (s1 >> 2) & 3 without Z3; the one query
    # is the witness that the (constant) cycle count is reached by some input.
    assert report.z3_queries == 1 and report.cycles_exact
    assert [f.targets for f in report.forks] == [(20, 21, 22, 23), *[(10, 11, 12, 13)] * 4]


PUBLIC_861 = os.environ.get("PUBLIC_861_TAPE") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "artifacts", "public-kernels", "861.kernel.json"
)


@pytest.mark.skipif(not os.path.exists(PUBLIC_861), reason="public 861 tape not present (docs/research/public-kernels)")
def test_public_861_every_path_is_861_cycles_with_64_way_stages():
    import hashlib
    import json

    from solver.finite_jump_domains import analyse, frozen_header

    with open(PUBLIC_861) as f:
        kernel = json.load(f)
    code = kernel["instrs"]
    digest = hashlib.sha256(json.dumps(code, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
    assert digest == "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"  # manifest program_sha256
    header = frozen_header(kernel)
    report = verify(code, None, header=header, order="time")
    assert report.status == "EXPLORED", format_report(report)
    assert report.cycle_values == (861,) and report.cycles_exact
    # One root jump and 15 x 64 case bundles that jump into the next stage; 16 stages.
    assert len(report.forks) == 1 + 15 * 64
    assert sorted({f.cycle_values for f in report.forks}) == [(772 + 2 * i,) for i in range(16)]
    assert all(len(f.targets) == 64 and f.padding == 0 for f in report.forks)
    targets = set().union(*(f.targets for f in report.forks))
    assert len(targets) == 16 * 64
    # Independent of solver.finite_jump_domains, and in agreement with it.
    domains = analyse(code, 1000, header)
    assert (domains["lower_cycles"], domains["upper_cycles"]) == (861, 861)
    assert targets == set().union(*(set(e["targets"]) for e in domains["indirect"]))


def test_value_sets_fold_like_the_machine():
    from verification.cfg_dataflow import _value_set

    big = frozenset((0, 2**31))
    assert _value_set(("<<", 0, 0), [frozenset((1,)), big]) == frozenset((1, 0))
    assert _value_set(("&", 0, 0), [None, frozenset((1,))]) == frozenset((0, 1))
    assert _value_set(("%", 0, 0), [None, frozenset((4,))]) == frozenset(range(4))
    assert _value_set(("+", 0, 0), [None, frozenset((1,))]) is None
    assert _value_set(("|", 0, 0), [frozenset((0xFFFFFFFE,)), None]) == frozenset((0xFFFFFFFE, 0xFFFFFFFF))
    assert _value_set((">>", 0, 0), [None, frozenset((30,))]) == frozenset(range(4))


def test_first_store_address_is_covered_by_assumption_d():
    # Review of #247: the first store into empty memory was not recorded, so Assumption D
    # was "discharged" over an incomplete key set. If s1 == s2 and s3 != s4 the machine
    # leaves mem[s1] = s4, so PROVED must state Assumption D (or not be PROVED).
    terms = Terms()
    s1, s2, s3, s4 = (terms._intern(("in", a)) for a in (1, 2, 3, 4))
    code = [{"store": [("store", 1, 3)]}, {"store": [("store", 2, 4)]}]
    report = verify(code, Spec({}, {s1: s3, s2: s4}), live_ins=[1, 2, 3, 4], terms=terms)
    assert report.status != "PROVED" or any(a.startswith(ASSUMPTION_D) for a in report.assumptions)
    # With the premise s1 != s2 it is discharged, and the premise is listed.
    terms = Terms()
    s1, s2, s3, s4 = (terms._intern(("in", a)) for a in (1, 2, 3, 4))
    report = verify(
        code,
        Spec({}, {s1: s3, s2: s4}),
        live_ins=[1, 2, 3, 4],
        terms=terms,
        premises=[z3.BitVec("s1", 32) != z3.BitVec("s2", 32)],
    )
    assert report.ok and not any(a.startswith(ASSUMPTION_D) for a in report.assumptions)
    assert any(a.startswith("premise: ") for a in report.assumptions)


def test_infeasible_split_path_does_not_raise_the_worst_case():
    # Target 10 + 2*(s1 & 1) + (s1 % 2): two spellings of one bit, so the split sees keys
    # 0..3 but only 0 and 3 are reachable. Keys 1 and 2 would run longer (9 and 8 cycles);
    # the worst case must be the reachable 7, and exact.
    code = [
        {"alu": [("&", 20, 1, 3), ("%", 21, 1, 4)]},  # 0
        {"alu": [("+", 22, 20, 20)]},  # 1
        {"alu": [("+", 22, 22, 21)]},  # 2
        {"alu": [("+", 23, 22, 5)]},  # 3
        {"flow": [("jump_indirect", 23)]},
    ]  # 4
    code += [{}] * 5
    code += [
        {"flow": [("jump", 20)]},  # 10: key 0
        {"alu": [("+", 30, 30, 3)]},  # 11: key 1 falls through 11, 12, 13
        {"alu": [("+", 30, 30, 3)]},  # 12: key 2
        {"flow": [("jump", 20)]},
    ]  # 13: key 3
    code += [{}] * 6 + [{"alu": [("+", 31, 30, 0)]}]  # 20
    report = verify(code, None, live_ins=[1, 30], scratch_constants={3: 1, 4: 2, 5: 10})
    assert report.status == "EXPLORED"
    assert report.forks[0].targets == (10, 11, 12, 13)  # the split over-approximates
    assert report.cycle_values == (7,) and report.cycles_exact  # pcs 0-4, 10 or 13, 20


def test_scratch_operands_out_of_range_are_rejected_and_pause_is_a_no_op():
    # Review of the stack: word 2000 is beyond the machine's 1,536 scratch words; the
    # machine faults, so the replay must not prove it.
    terms = Terms()
    code = [{"alu": [("+", 2000, 1, 2)]}, {"store": [("store", 3, 2000)]}]
    report = verify(code, Spec({}, {}), live_ins=[1, 2, 3], terms=terms)
    assert report.status == "UNKNOWN" and "scratch" in report.findings[0].message
    # pause has no operands and is a no-op under the graded harness.
    terms = Terms()
    s1 = terms._intern(("in", 1))
    code = [{"flow": [("pause",)]}, {"alu": [("+", 5, 1, 0)]}]
    report = verify(code, Spec({5: s1}, {}), live_ins=[1], terms=terms)
    assert report.ok and report.cycle_values == (2,)


@pytest.mark.skipif(not os.path.exists(PUBLIC_861), reason="public 861 tape not present (docs/research/public-kernels)")
def test_public_861_first_stage_equals_reference_routing_and_mutation_is_caught():
    import json

    from scripts.research.cfg_861_stage import ROOT_JUMP, frozen_header, prove_stage

    with open(PUBLIC_861) as f:
        kernel = json.load(f)
    code, header = kernel["instrs"], frozen_header(kernel)
    result = prove_stage(code, header)
    assert result["status"] == "PROVED", result["failures"]
    assert (result["cases"], result["next_stage_targets"], result["stage_cycles"]) == (64, 64, [3])
    assert result["assumption_d_pairs_in_stage"] == 0
    # One case XORs lane a with another record's node word: refuted.
    mutated = [dict(b) for b in code]
    first_case = 19342  # the first case of the root family (result["case_pcs"][0])
    assert result["case_pcs"][0] == first_case
    alu = [list(s) for s in mutated[first_case]["alu"]]
    node_words = (922, 1268, 1271, 1283, 1301, 1320, 1331, 1334)
    alu[10][3] = next(w for w in node_words if w != alu[10][3])
    mutated[first_case] = {**mutated[first_case], "alu": alu}
    assert mutated[ROOT_JUMP] == code[ROOT_JUMP]
    bad = prove_stage(mutated, header)
    assert bad["status"] == "REFUTED" and any(f.startswith("s[1135]") for f in bad["failures"])


@pytest.mark.parametrize("size", [4096, 5000])
def test_large_declared_domain_is_not_treated_as_a_finite_address(size):
    # Review of #274: with a domain larger than the value-set cap, store() kept a symbolic
    # key while alias tracking treated the address as finite: no Assumption D, false PROVED.
    # Kernel stores mem[s1] = s3 and then loads mem[2]; the reference loads first.
    kernel = [{"store": [("store", 1, 3)]}, {"load": [("load", 10, 4)]}]
    reference = [{"load": [("load", 10, 4)]}, {"store": [("store", 1, 3)]}]
    report = verify(
        kernel,
        lambda m: spec_from_program(m, reference, [10]),
        live_ins=[1, 3],
        scratch_constants={4: 2},
        domains={1: range(size)},
    )
    # s1 may be 2, so the kernel's load can see s3: never PROVED without Assumption D.
    assert report.status != "PROVED" or any(a.startswith(ASSUMPTION_D) for a in report.assumptions)
    if size <= 4096:
        assert report.status == "REFUTED"  # exact memory model: the aliasing path is found


def test_report_json_states_whether_cycles_are_exact():
    from verification.cfg_dataflow import report_json

    code, cases, reference = _correlated()
    report = verify(code, lambda m: spec_from_program(m, reference, [100]), live_ins=[1, 3, 100])
    assert report_json(report)["cycles"]["exact"] is True


def test_unobserved_workspace_allows_only_unspecified_writes():
    terms = Terms()
    code = [{"store": [("store", 1, 2)]}]
    address, value = 31, 17
    constants = {1: address, 2: value}
    workspace = frozenset({address})
    assert verify(code, Spec({}, {}, unobserved=workspace), terms=terms, scratch_constants=constants).status == "PROVED"
    assert verify(code, Spec({}, {}), terms=terms, scratch_constants=constants).status == "REFUTED"
    wrong_value = {terms.const(address): terms.const(value + 1)}
    report = verify(code, Spec({}, wrong_value, unobserved=workspace), terms=terms, scratch_constants=constants)
    assert report.status == "REFUTED"


def test_fma_select_equivalence_requires_boolean_predicate():
    arithmetic = [{"valu": [["-", 40, 16, 24]]}, {"valu": [["multiply_add", 32, 8, 40, 24]]}]
    reference = [{"flow": [["vselect", 32, 8, 16, 24]]}]

    def check_under(premises):
        return verify(
            arithmetic, lambda m: spec_from_program(m, reference, [32]), live_ins=range(8, 32), premises=premises
        )

    assert check_under([]).status == "REFUTED"
    # The CFG prover can discharge the equality when the caller really has
    # a Boolean input contract, even though the live-in term is arbitrary.
    assert check_under([z3.ULE(z3.BitVec("s8", 32), 1)]).status == "PROVED"
