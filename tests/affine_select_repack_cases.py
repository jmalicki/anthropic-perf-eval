"""Exercise paired-layout affine recipes and the exact FLOW-only model."""

from itertools import combinations, permutations, product

from scripts.research.affine_select_repack import affine_terms, arithmetic_options, flow_calendar
from verification.memory_alias import AliasTerms


def test_affine_select_uses_the_exact_lane_specific_delta():
    terms = AliasTerms()
    scratch = [terms.const(0)] * 1536
    for lane in range(8):
        bit = terms.binop("&", terms.mem(terms.const(24 + lane)), terms.const(1))
        base = terms.mem(terms.const(40 + lane))
        delta = terms.const(2 * lane + 2)
        scratch[8 + lane] = bit
        scratch[16 + lane] = terms.binop("+", base, delta)
        scratch[24 + lane] = base
        scratch[32 + lane] = delta
    operands = ["vselect", 48, 8, 16, 24]
    assert ("multiply_add", 48, 8, 32, 24) in arithmetic_options(terms, affine_terms(terms), scratch, operands)
    scratch[32] = terms.const(7)
    assert ("multiply_add", 48, 8, 32, 24) not in arithmetic_options(terms, affine_terms(terms), scratch, operands)
    scratch[8] = terms.mem(terms.const(90))
    assert not arithmetic_options(terms, affine_terms(terms), scratch, operands)


def test_flow_calendar_matches_exhaustive_unit_placements_with_fixed_neighbors():
    flows = {0, 1, 2}
    horizon = 3
    anchors = list(range(horizon))
    domains = [(lo, hi) for lo in anchors for hi in anchors if lo <= hi]
    links = list(combinations(sorted(flows), 2))
    for windows in product(domains, repeat=len(flows)):
        for active in product((False, True), repeat=len(links)):
            starts = [1] * len(flows) + anchors
            preds: list[dict[int, int]] = [{} for _ in starts]
            for j, (lo, hi) in enumerate(windows):
                preds[j][len(flows) + lo] = 0
                preds[len(flows) + hi][j] = 0
            for (src, dst), use in zip(links, active, strict=True):
                if use:
                    preds[dst][src] = 0
            placed = flow_calendar(preds, starts, flows, horizon)
            feasible = any(
                all(ticks[src] + lag <= ticks[dst] for dst, parents in enumerate(preds) for src, lag in parents.items())
                for values in permutations(anchors)
                for ticks in [(*values, *anchors)]
            )
            assert (placed is not None) == feasible


def test_paid_scratch_bank_preserves_reads_including_next_writer_bundle():
    from scripts.research.affine_select_repack import new_operation
    from scripts.research.discover_affine_startup import free_vector_until

    ops = [
        new_operation(0, 0, "alu", ["+", 32, 0, 1]),
        new_operation(1, 1, "alu", ["+", 0, 20, 21]),
        new_operation(2, 3, "alu", ["+", 3, 3, 5]),
        new_operation(3, 4, "alu", ["+", 16, 22, 23]),
    ]
    free = free_vector_until(ops, [0, 1, 3, 4], 0, 5)
    assert free[0] == -1  # unrelated live word 3 is read as it is overwritten
    assert free[10] == 4  # fresh bank is valid through a read at its next write
    assert free[32] == -1  # cannot add a simultaneous write


def test_solver_keeps_both_original_flow_and_optional_shared_setup():
    from collections import Counter, defaultdict
    from ortools.sat.python import cp_model
    from scripts.research.affine_select_repack import new_operation
    from scripts.research.discover_affine_startup import Facts, build_model

    # Four deadline-constrained FLOW jobs compete for two ticks. The two Boolean
    # selects can buy one shared, heterogeneous delta and keep their result clocks.
    ops = [
        new_operation(0, 0, "load", ["const", 100, 3]),
        new_operation(1, 1, "load", ["const", 101, 5]),
        new_operation(2, 2, "flow", ["vselect", 120, 144, 160, 176]),
        new_operation(3, 3, "flow", ["vselect", 128, 144, 160, 176]),
        new_operation(4, 2, "flow", ["add_imm", 102, 110, 1]),
        new_operation(5, 3, "flow", ["add_imm", 103, 110, 2]),
        new_operation(6, 3, "alu", ["+", 104, 105, 106]),
    ]
    times = [op.cycle for op in ops]
    usage = defaultdict(Counter)
    for op in ops:
        usage[op.cycle][op.engine] += 1
    values = [None] * 1536
    values[33:35] = [7, 2]
    delta = (5, 9) * 4
    facts = Facts({2: set(), 3: set()}, {2: delta, 3: delta}, {1: values}, 2)
    constrained = {(1, i): 1 for i in (2, 3, 4, 5)}
    model, groups, offers = build_model(ops, times, constrained, facts, usage)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 1
    assert solver.solve(model) == cp_model.OPTIMAL
    assert sum(solver.value(v[0]) for v in groups.values() if v is not None) == 1
    assert sum(solver.value(p) for row in offers.values() for p, _ in row) == 2
    model, groups, offers = build_model(ops, times, {}, facts, usage)
    assert solver.solve(model) == cp_model.OPTIMAL
    assert all(not solver.value(p) for row in offers.values() for p, _ in row)


def test_slack_tie_break_retains_package_cost_and_chooses_longest_bank():
    from collections import Counter, defaultdict
    from ortools.sat.python import cp_model
    from scripts.research.affine_select_repack import new_operation
    from scripts.research.discover_affine_startup import Facts, build_model, free_vector_until

    ops = [
        new_operation(0, 0, "load", ["const", 100, 7]),
        new_operation(1, 1, "alu", ["+", 105, 98, 99]),
        new_operation(2, 2, "flow", ["vselect", 120, 144, 160, 176]),
        new_operation(3, 2, "flow", ["add_imm", 102, 110, 1]),
        new_operation(4, 3, "alu", ["+", 104, 105, 106]),
        new_operation(5, 3, "valu", ["vbroadcast", 0, 99]),
    ]
    times = [op.cycle for op in ops]
    usage = defaultdict(Counter)
    for op in ops:
        usage[op.cycle][op.engine] += 1
    constants = [None] * 1536
    constants[32:34] = [2, 7]
    facts = Facts({2: set()}, {2: (5,) * 8}, {0: constants, 1: constants}, 1)
    edges = {(1, 2): 1, (1, 3): 1, (2, 4): 1, (3, 4): 1}
    model, groups, _ = build_model(ops, times, edges, facts, usage, prefer_slack=True)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 1
    assert solver.solve(model) == cp_model.OPTIMAL
    active = [(key, g) for key, g in groups.items() if g is not None and solver.value(g[0])]
    assert len(active) == 1
    (tick, _), group = active[0]
    assert tick == 0
    expiry = free_vector_until(ops, times, tick, 4)
    assert expiry[0] == 3
    assert expiry[solver.value(group[1])] == max(expiry)
