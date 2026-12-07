"""Fixed-tape CP-SAT regressions for the Python OR-Tools child process."""

import pytest

from scripts import kernel_lift, reschedule_kernel


@pytest.mark.parametrize(
    ("status", "wall", "expected"),
    [
        ("FEASIBLE", 10.001, "wall-clock backstop"),
        ("FEASIBLE", 9.999, "dtime"),
        ("OPTIMAL", 10.001, "proof"),
    ],
)
def test_reschedule_uses_raw_wall_and_deterministic_time(monkeypatch, status, wall, expected):
    from types import SimpleNamespace

    from ortools.sat.python import cp_model

    solver = SimpleNamespace(
        parameters=SimpleNamespace(),
        Solve=lambda _model: getattr(cp_model, status),
        StatusName=lambda _status: status,
        ObjectiveValue=lambda: 1.0,
        BestObjectiveBound=lambda: 1.0,
        Value=lambda _var: 0,
        ResponseProto=lambda: SimpleNamespace(wall_time=wall, deterministic_time=1.1, num_branches=0),
    )
    monkeypatch.setattr(cp_model, "CpSolver", lambda: solver)
    graph = kernel_lift.lift([{"load": [["const", 0, 1]]}])
    _, _, info = reschedule_kernel.cpsat(graph, [0], 1.0, 10.0, workers=1, log=False)
    assert info["stop"] == expected
    assert info["hit_wall_clock"] == (expected == "wall-clock backstop")
    assert info["deterministic_time"] == 1.1


def _graph(instructions, edges=None):
    from verification.memory_alias import KOp

    ops = [KOp(i, i, engine, slot, [], []) for i, (engine, slot) in enumerate(instructions)]
    return kernel_lift.Graph(ops, edges or {}, 0, set(), {})


@pytest.mark.parametrize(
    ("fixed", "optional", "scalars", "allow_shift", "cycles", "engine"),
    [
        (0, 14, 0, False, 3, "valu"),
        (0, 14, 0, True, 2, "arithmetic lanes"),
        (0, 15, 0, True, 3, "vector issues"),
        (0, 14, 9, True, 3, "arithmetic lanes"),
        (13, 1, 0, True, 3, "valu"),
    ],
)
@pytest.mark.parametrize("project_shift", [False, True])
def test_sparse_floor_preserves_optional_encoding_optimum(
    fixed, optional, scalars, allow_shift, cycles, engine, project_shift
):
    graph = _graph(
        [("valu", ["multiply_add", 0, 8, 16, 24])] * fixed
        + [("valu", ["+", 0, 8, 16])] * optional
        + [("alu", ["+", 0, 1, 2])] * scalars
    )
    for floor in (False, True):
        schedule, shifted, info = reschedule_kernel.cpsat(
            graph,
            list(range(graph.n)),
            1.0,
            60.0,
            workers=1,
            valu_shift=allow_shift,
            log=False,
            use_capacity_floor=floor,
            project_valu_shift=project_shift,
        )
        assert info["status"] == "OPTIMAL"
        assert info["objective"] == info["bound"] == cycles
        if cycles == 2:
            assert len(shifted) == 2
        for bundle in reschedule_kernel.emit(graph, schedule, shifted):
            assert all(len(slots) <= kernel_lift.CAP[engine] for engine, slots in bundle.items())
        witness = info["capacity_floor"]
        if floor:
            assert witness["bound"] == cycles and witness["engine"] == engine
        else:
            assert witness is None


@pytest.mark.parametrize("side", ["head", "tail"])
def test_sparse_floor_counts_all_members_of_a_zero_lag_component(side):
    latency = 10**9
    edges = {(0, 1): 0, (1, 0): 0}
    edges.update({((5, i) if side == "head" else (i, 5)): latency for i in range(5)})
    graph = _graph([("load", ["const", 0, 1])] * 5 + [("flow", ["add_imm", 0, 0, 1])], edges)
    c = kernel_lift.condense(graph)
    assert c.group[0] == c.group[1]
    witness = reschedule_kernel.capacity_window_floor(
        graph, kernel_lift.asap(graph, c), kernel_lift.heights(graph, c), set()
    )
    assert witness == {
        "bound": latency + 3,
        "side": side,
        "threshold": latency,
        "engine": "load",
        "work": 5,
        "capacity": 2,
    }


def test_floor_above_a_bad_hint_horizon_is_solver_infeasible():
    graph = _graph([("flow", ["add_imm", 0, 0, 1])] * 2)
    schedule, _, info = reschedule_kernel.cpsat(graph, [0, 0], 1.0, 60.0, workers=1, log=False)
    assert schedule is None
    assert info["status"] == "INFEASIBLE"
    assert info["capacity_floor"]["bound"] == 2


def test_projected_shifts_respect_engine_eligibility_and_coissue():
    instructions = (
        [("valu", ["multiply_add", 0, 8, 16, 24])] * 6
        + [("valu", ["^", 32, 40, 48])]
        + [("alu", ["+", 56, 57, 58])] * 4
    )
    # Force the entire component into the same cycle, including the one
    # vector issue which can run on the scalar engine.
    edges = {(i, (i + 1) % len(instructions)): 0 for i in range(len(instructions))}
    graph = _graph(instructions, edges)
    schedule, shifted, info = reschedule_kernel.cpsat(
        graph, [0] * graph.n, 1, 60, workers=1, valu_shift=True, log=False, project_valu_shift=True
    )
    assert info["status"] == "OPTIMAL"
    assert schedule == [0] * graph.n
    assert shifted == {6}
    (bundle,) = reschedule_kernel.emit(graph, schedule, shifted)
    assert len(bundle["valu"]) == 6
    assert len(bundle["alu"]) == 12
    assert bundle["alu"][:8] == [["^", 32 + i, 40 + i, 48 + i] for i in range(8)]


@pytest.mark.parametrize(("fixed", "eligible", "scalar"), [(7, 1, 0), (0, 1, 13), (6, 1, 5)])
def test_each_projected_capacity_can_exclude_a_coissue(fixed, eligible, scalar):
    instructions = (
        [("valu", ["vbroadcast", 0, 32])] * fixed
        + [("valu", ["^", 0, 8, 16])] * eligible
        + [("alu", ["+", 3, 1, 2])] * scalar
    )
    edges = {(i, (i + 1) % len(instructions)): 0 for i in range(len(instructions))}
    graph = _graph(instructions, edges)
    for projected in (False, True):
        _, _, info = reschedule_kernel.cpsat(
            graph,
            [0] * graph.n,
            1,
            60,
            workers=1,
            valu_shift=True,
            log=False,
            use_capacity_floor=False,
            project_valu_shift=projected,
        )
        assert info["status"] == "INFEASIBLE"


def _physical_octet():
    return [("alu", ["^", lane, 16 + lane, 24 + lane]) for lane in range(8)]


def _octet_graph(extra, edges=None):
    from verification.memory_alias import KOp

    instructions = _physical_octet() + extra
    ops = [KOp(j, 0 if j < 8 else 1, engine, slot, [], []) for j, (engine, slot) in enumerate(instructions)]
    return kernel_lift.Graph(ops, edges or {}, 0, set(), {})


def test_optional_revectorization_makes_thirteen_scalars_fit_one_tick():
    graph = _octet_graph([("alu", ["+", j + 50, 70, 71]) for j in range(5)])
    hint = [op.cycle for op in graph.ops]
    baseline, _, old = reschedule_kernel.cpsat(
        graph,
        hint,
        1,
        30,
        workers=1,
        log=False,
        target_horizon=1,
        project_valu_shift=True,
    )
    assert baseline is None and old["status"] == "INFEASIBLE"
    times, shifted, result = reschedule_kernel.cpsat(
        graph,
        hint,
        1,
        30,
        workers=1,
        log=False,
        target_horizon=1,
        revectorize_alu=True,
    )
    assert result["status"] == "OPTIMAL"
    assert result["revectorized"] == (tuple(range(8)),)
    [bundle] = reschedule_kernel.emit(graph, times, shifted, result["revectorized"])
    assert bundle["valu"] == [["^", 0, 16, 24]]
    assert bundle["alu"] == [op.slot for op in graph.ops[8:]]


def test_alu_octet_keeps_independent_scalar_issue_times_when_unselected():
    from verification.memory_alias import KOp

    code = _physical_octet() + [("flow", ["add_imm", 50, 60, 0]), ("flow", ["add_imm", 51, 61, 0])]
    ops = [KOp(i, 1 if i < 8 else (0 if i == 8 else 2), engine, slot, [], []) for i, (engine, slot) in enumerate(code)]
    graph = kernel_lift.Graph(ops, {(8, 7): 1, (0, 9): 1}, 0, set(), {})
    times, shifted, result = reschedule_kernel.cpsat(
        graph,
        [op.cycle for op in graph.ops],
        1,
        30,
        workers=1,
        log=False,
        target_horizon=2,
        revectorize_alu=True,
    )
    assert result["status"] == "OPTIMAL"
    assert result["octet_candidates"] == 1
    assert result["revectorized"] == ()
    assert times[0] == 0 and times[7] == 1
    assert not shifted
    assert not kernel_lift.check_schedule(graph, times)
    with pytest.raises(ValueError, match="same tick"):
        reschedule_kernel.emit(graph, times, shifted, [tuple(range(8))])


def test_recover_original_vector_shift_after_a_scalar_octet_fuses():
    from verification.packet_layout_frame import compare

    fixed = [("valu", ["vbroadcast", 8 * j + 100, 210]) for j in range(5)]
    eligible = [("valu", ["^", 180, 190, 200])]
    graph = _octet_graph(fixed + eligible + [("alu", ["+", j + 40, 60, 61]) for j in range(4)])
    fused = (tuple(range(8)),)
    schedule = [0] * len(graph.ops)
    shifted = reschedule_kernel._recover_shifted(graph, schedule, {13}, fused)
    assert shifted == {13}
    [actual] = reschedule_kernel.emit(graph, schedule, shifted, fused)
    assert len(actual["valu"]) == 6 and len(actual["alu"]) == 12
    original = {"alu": [slot for engine, slot in _physical_octet()]}
    store = {"store": [["vstore", 75, 0]]}
    assert compare([original, store], [{"valu": [actual["valu"][0]]}, store]) == "PROVED"


def test_overlapping_octets_cannot_both_replace_the_same_scalar_lanes():
    from verification.memory_alias import KOp

    slots = [("alu", ["^", lane, 16 + lane, 32 + lane]) for lane in range(9)]
    slots.extend(("alu", ["+", 80 + lane, 100, 101]) for lane in range(11))
    graph = kernel_lift.Graph(
        [KOp(j, 0 if j < 9 else 1, engine, slot, [], []) for j, (engine, slot) in enumerate(slots)],
        {},
        0,
        set(),
        {},
    )
    times, _, result = reschedule_kernel.cpsat(
        graph,
        [op.cycle for op in graph.ops],
        1,
        30,
        workers=1,
        log=False,
        target_horizon=1,
        revectorize_alu=True,
    )
    assert times is not None
    assert result["octet_candidates"] == 2
    assert len(result["revectorized"]) == 1
    [bundle] = reschedule_kernel.emit(graph, times, revectorized=result["revectorized"])
    assert len(bundle["alu"]) == 12 and len(bundle["valu"]) == 1
    with pytest.raises(ValueError, match="overlapping"):
        reschedule_kernel.emit(graph, times, revectorized=[tuple(range(8)), tuple(range(1, 9))])


def test_revectorization_cli_emits_a_legal_one_tick_kernel(tmp_path, monkeypatch):
    import json
    import sys

    from verification.packet_layout_frame import compare

    source, output = tmp_path / "source.json", tmp_path / "packed.json"
    original = [
        {"alu": [slot for _, slot in _physical_octet()]},
        {"alu": [["+", 50 + j, 70, 71] for j in range(5)]},
    ]
    source.write_text(json.dumps({"forest_height": 3, "batch_size": 8, "rounds": 2, "instrs": original}))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "reschedule_kernel",
            str(source),
            "--hint",
            "original",
            "--target-horizon",
            "1",
            "--revectorize-alu",
            "--cpsat-deterministic-time",
            "1",
            "--workers",
            "1",
            "--seeds",
            "0",
            "--quiet",
            "--save-kernel",
            str(output),
        ],
    )
    assert reschedule_kernel.main() == 0
    actual = json.loads(output.read_text())["instrs"]
    assert len(actual) == 1
    assert actual[0]["valu"] == [["^", 0, 16, 24]]
    assert len(actual[0]["alu"]) == 5
    assert compare(original, actual) == "PROVED"


def test_revectorized_emission_preserves_a_supplied_longer_lag():
    graph = _octet_graph([("store", ["vstore", 50, 0])], {(j, 8): 2 for j in range(8)})
    actual = reschedule_kernel.emit(graph, [0] * 8 + [2], revectorized=[tuple(range(8))])
    assert actual == [{"valu": [["^", 0, 16, 24]]}, {"alu": []}, {"store": [["vstore", 50, 0]]}]


def test_scalar_choice_emission_preserves_a_supplied_longer_lag():
    fixed_vectors = [("valu", ["vbroadcast", 80 + 8 * j, 140]) for j in range(6)]
    store = ("store", ["vstore", 150, 0])
    graph = _octet_graph(fixed_vectors + [store], {(j, 14): 2 for j in range(14)})
    hint = [0] * 14 + [2]
    times, shifted, result = reschedule_kernel.cpsat(
        graph,
        hint,
        1,
        30,
        workers=1,
        log=False,
        target_horizon=3,
        revectorize_alu=True,
    )
    assert result["status"] == "OPTIMAL"
    assert result["octet_candidates"] == 1
    assert result["revectorized"] == () and not shifted
    assert times == hint
    assert reschedule_kernel.emit(graph, times, shifted, result["revectorized"]) == [
        {"alu": [slot for _, slot in _physical_octet()], "valu": [slot for _, slot in fixed_vectors]},
        {"alu": []},
        {"store": [store[1]]},
    ]


def test_verified_price_closes_target_before_building_cp_sat(monkeypatch):
    from ortools.sat.python import cp_model

    from scripts.research.retiming_price_certificate import Certificate, Price

    graph = _graph([("flow", ["add_imm", i + 2, 1, i]) for i in range(2)])
    certificate = Certificate(1, 1, 0, (Price("flow", 0, 1),))

    def unexpected_model():
        pytest.fail("the verified certificate should close the target before model construction")

    monkeypatch.setattr(cp_model, "CpModel", unexpected_model)
    schedule, _, result = reschedule_kernel.cpsat(
        graph,
        [0, 1],
        0.1,
        10,
        workers=1,
        log=False,
        use_capacity_floor=False,
        target_horizon=1,
        price_certificates=(certificate,),
    )
    assert schedule is None and result["status"] == "INFEASIBLE"
    assert result["bound"] == 2 and result["price_floor"]["deficit"] == 1
    assert result["proof_source"] == "resource_price" and result["deterministic_time"] == 0


@pytest.mark.parametrize("retry_without_hint", [False, True])
def test_open_price_keeps_same_cp_sat_search(monkeypatch, retry_without_hint: bool):
    from ortools.sat.python import cp_model

    from scripts.research.retiming_price_certificate import Certificate, Price

    if retry_without_hint:
        real_solve = cp_model.CpSolver.Solve

        def failing_hinted_solve(self, model):
            if model.proto.solution_hint.vars:
                raise IndexError("absl::btree_map::at")
            return real_solve(self, model)

        monkeypatch.setattr(cp_model.CpSolver, "Solve", failing_hinted_solve)

    graph = _graph([("flow", ["add_imm", i + 2, 1, i]) for i in range(2)])
    open_price = Certificate(2, 1, 1, (Price("flow", 0, 2),))
    old, _, control = reschedule_kernel.cpsat(
        graph, [0, 1], 0.1, 10, workers=1, log=False, use_capacity_floor=False, retry_without_hint=retry_without_hint
    )
    new, _, result = reschedule_kernel.cpsat(
        graph,
        [0, 1],
        0.1,
        10,
        workers=1,
        log=False,
        use_capacity_floor=False,
        price_certificates=(open_price,),
        retry_without_hint=retry_without_hint,
    )
    assert old == new
    if retry_without_hint:
        assert result["attempts"][0]["hinted"] is True and result["attempts"][1]["hinted"] is False
    assert result.pop("price_floor")["status"] == "inconclusive"
    assert {k: v for k, v in result.items() if k != "wall_seconds"} == {
        k: v for k, v in control.items() if k != "wall_seconds"
    }


def test_rejects_a_radius_proof_that_excludes_a_legal_move():
    from scripts.research.retiming_price_certificate import Certificate, Price

    graph = kernel_lift.lift([{"flow": [["add_imm", 2, 0, 0]]}, {}, {"flow": [["add_imm", 3, 0, 0]]}])
    price = Certificate(2, 0, 0, (Price("flow", 0, 2),))
    schedule, _, result = reschedule_kernel.cpsat(
        graph,
        [0, 2],
        0.1,
        10,
        workers=1,
        log=False,
        target_horizon=2,
        price_certificates=(price,),
    )
    assert schedule is not None and result["status"] == "OPTIMAL"
    assert result["price_floor"]["status"] == "incompatible radius"


@pytest.mark.parametrize("project", [False, True])
def test_fixed_valu_prices_cannot_remove_synchronous_shift_choices(project):
    from scripts.research.retiming_price_certificate import Certificate, Price

    graph = _graph([("valu", ["+", i * 8, 80, 88]) for i in range(7)])
    price = Certificate(1, 6, 0, (Price("valu", 0, 1),))
    schedule, shifted, result = reschedule_kernel.cpsat(
        graph,
        [0] * 6 + [1],
        0.1,
        10,
        workers=1,
        log=False,
        valu_shift=True,
        project_valu_shift=project,
        target_horizon=1,
        price_certificates=(price,),
    )
    assert schedule is not None and result["status"] == "OPTIMAL"
    assert len(shifted) == 1
    assert result["price_floor"]["status"] == "incompatible encoding"


def test_price_certificate_does_not_remove_optional_alu_fusion():
    from scripts.research.retiming_price_certificate import Certificate, Price

    graph = _octet_graph([("alu", ["+", 80 + i, 60, 61]) for i in range(5)])
    price = Certificate(1, 1, 0, (Price("alu", 0, 1),), project_valu_shift=True)
    schedule, _, result = reschedule_kernel.cpsat(
        graph,
        [0] * 8 + [1] * 5,
        0.1,
        10,
        workers=1,
        log=False,
        revectorize_alu=True,
        target_horizon=1,
        price_certificates=(price,),
    )
    assert schedule is not None and result["status"] == "OPTIMAL"
    assert result["price_floor"]["status"] == "inconclusive"
    assert result["price_floor"]["minimum_priced_work"] == 5


def test_same_price_is_checked_against_each_actual_dependence_graph():
    from scripts.research.retiming_price_certificate import Certificate, Price

    graph = _graph(
        [
            ("flow", ["add_imm", 0, 6, 0]),
            ("load", ["const", 1, 99]),
            ("flow", ["add_imm", 2, 6, 0]),
            ("load", ["const", 3, 100]),
            ("load", ["const", 4, 101]),
        ],
        {(0, 1): 0, (2, 3): 1, (2, 4): 1},
    )
    price = Certificate(2, 4, 1, (Price("flow", 0, 1), Price("load", 1, 2)))
    smaller = Certificate(1, 4, 0, (Price("flow", 0, 1),))
    with_edge, _, result = reschedule_kernel.cpsat(
        graph, [1, 2, 0, 1, 1], 0.1, 10, workers=1, log=False, target_horizon=2, price_certificates=(smaller, price)
    )
    assert with_edge is None and result["proof_source"] == "resource_price"
    assert [row["target"] for row in result["price_checks"]] == [2]
    assert result["capacity_floor"]["bound"] == 2
    removed = {(a, b): lag for (a, b), lag in graph.edges.items() if (a, b) != (0, 1)}
    weaker = kernel_lift.Graph(graph.ops, removed, 0, set(), {})
    no_edge, _, result = reschedule_kernel.cpsat(
        weaker, [1, 2, 0, 1, 1], 0.1, 10, workers=1, log=False, target_horizon=2, price_certificates=(price,)
    )
    assert result["price_floor"]["status"] == "inconclusive"
    assert result["status"] == "OPTIMAL" and no_edge == [1, 0, 0, 1, 1]


def test_joint_price_domains_can_prove_infeasibility(monkeypatch):
    from ortools.sat.python import cp_model

    from scripts.research.retiming_price_certificate import Certificate, Price

    graph = _graph(
        [("flow", ["add_imm", i + 2, 1, i]) for i in range(3)] + [("load", ["const", i + 5, i]) for i in range(2)],
        {(1, 3): 1, (4, 2): 1},
    )
    first = Certificate(2, 4, 1, (Price("flow", 0, 1),))
    last = Certificate(2, 4, 1, (Price("flow", 1, 2),))
    monkeypatch.setattr(cp_model, "CpModel", lambda: pytest.fail("contradictory proved clock domains"))
    schedule, _, result = reschedule_kernel.cpsat(
        graph,
        [1, 0, 2, 1, 0],
        0.1,
        10,
        workers=1,
        log=False,
        target_horizon=2,
        use_capacity_floor=False,
        price_certificates=(first, last),
        price_cutoff_budget=20,
    )
    assert schedule is None and result["status"] == "INFEASIBLE"
    assert result["proof_source"] == "resource_price_domains" and result["bound"] == 3
    assert [entry["status"] for entry in result["price_checks"]] == ["inconclusive", "inconclusive"]


def test_price_domains_require_a_certificate_covering_entire_active_horizon():
    from scripts.research.retiming_price_certificate import Certificate, Price

    graph = _graph([("flow", ["add_imm", i + 2, 1, i]) for i in range(2)] + [("load", ["const", 4, 11])], {(1, 2): 1})
    price = Certificate(2, 2, 1, (Price("flow", 0, 1),))
    for horizon in (2, 3):
        schedule, _, result = reschedule_kernel.cpsat(
            graph,
            [1, 0, 1],
            0.1,
            10,
            workers=1,
            log=False,
            use_hint=False,
            target_horizon=horizon,
            price_certificates=(price,),
            price_cutoff_budget=20,
        )
        assert schedule == [1, 0, 1] and result["status"] == "OPTIMAL"
        assert ("price_tightened_ops" in result) == (horizon == 2)
        if horizon == 2:
            assert result["price_floor"]["proved_cutoffs"][0]["operations"] == (0,)


def test_fixed_retry_changes_only_the_hint(monkeypatch):
    from ortools.sat.python import cp_model

    from scripts.research.fixed_instruction_control import solve_fixed

    original = [{"load": [["const", 1, 0]]}, {"alu": [["+", 2, 1, 1]]}]
    graph = kernel_lift.lift(original)
    real_solve = cp_model.CpSolver.Solve
    calls = []

    def solve(self, model):
        comparison = model.clone()
        comparison.clear_hints()
        calls.append((str(comparison.proto), str(self.parameters), list(model.proto.solution_hint.vars)))
        if len(calls) == 1:
            raise IndexError("absl::btree_map::at")
        return real_solve(self, model)

    monkeypatch.setattr(cp_model.CpSolver, "Solve", solve)
    result = solve_fixed(graph, [0, 1], original, 0.1, workers=1)
    assert len(calls) == 2
    assert calls[0][:2] == calls[1][:2]
    assert calls[0][2] and not calls[1][2]
    assert result["status"] == "OPTIMAL" and result["bound"] == 2
    warm, cold = result["attempts"]
    assert warm == {
        "status": "ERROR",
        "stop": "backend error",
        "error": "absl::btree_map::at",
        "hinted": True,
        "deterministic_time": None,
    }
    assert cold == {
        "status": "OPTIMAL",
        "stop": "proof",
        "hinted": False,
        "deterministic_time": result["deterministic_time"],
    }
    assert result["instruction_identity"] and result["graph_checked"]


@pytest.mark.parametrize("retry_started", [False, True])
def test_fixed_retry_does_not_swallow_other_index_errors(monkeypatch, retry_started):
    from ortools.sat.python import cp_model

    from scripts.research.fixed_instruction_control import solve_fixed

    calls = []

    def solve(self, model):
        calls.append(model)
        if retry_started and len(calls) == 1:
            raise IndexError("absl::btree_map::at")
        raise IndexError("unrelated bad index")

    monkeypatch.setattr(cp_model.CpSolver, "Solve", solve)
    original = [{"load": [["const", 1, 0]]}]
    with pytest.raises(IndexError, match="unrelated bad index"):
        solve_fixed(kernel_lift.lift(original), [0], original, 0.1, workers=1)
    assert len(calls) == (2 if retry_started else 1)


def test_independent_vector_lanes_can_cross_a_tick_boundary():
    from scripts.research.retiming_independent_lanes import measure

    tape = {
        "forest_height": 10,
        "batch_size": 256,
        "rounds": 16,
        "instrs": [
            {"load": [["const", 31, 42]]},
            {"valu": [["+", 64, 16, 24]]},
            {"store": [["store", 128, 64]]},
        ],
    }
    report, result = measure(tape, 0.1)
    assert report["synchronous"]["cycles"] == 3
    assert report["independent"]["cycles"] == 2
    assert report["independent"]["scalarized_vectors"] == 1
    assert report["independent"]["asynchronous_vectors"] == 1
    assert ["+", 64, 16, 24] in result["instrs"][0]["alu"]
    assert ["+", 71, 23, 31] in result["instrs"][1]["alu"]


def test_independent_vector_warm_calendar_fits_saturated_engines():
    from scripts.research.retiming_independent_lanes import measure

    tape = {
        "forest_height": 10,
        "batch_size": 256,
        "rounds": 16,
        "instrs": [
            {
                "valu": [["+", 64 + i * 8, 8, 16] for i in range(6)],
                "alu": [["+", 128 + i, 8, 16] for i in range(12)],
            },
        ],
    }
    report, _ = measure(tape, 0.1)
    assert report["independent"]["status"] == "OPTIMAL"
    assert report["independent"]["cycles"] == 1
    assert report["optional_vectors"] == 6
    assert report["independent"]["scalarized_vectors"] == 0


@pytest.mark.parametrize(("target", "status"), [(1, 1), (2, 0), (None, 0)])
def test_independent_cli_only_writes_tapes_meeting_target(monkeypatch, tmp_path, capsys, target, status):
    import json
    import sys

    from scripts.research.retiming_independent_lanes import main

    source = tmp_path / "source.json"
    output = tmp_path / "candidate.json"
    tape = {
        "forest_height": 10,
        "batch_size": 256,
        "rounds": 16,
        "instrs": [{"load": [["const", 1, 42]]}, {"store": [["store", 0, 1]]}],
    }
    source.write_text(json.dumps(tape))
    argv = ["retiming_independent_lanes", str(source), "--deterministic-time", "0.1", "--out", str(output)]
    if target is not None:
        argv.extend(["--target", str(target)])
    monkeypatch.setattr(sys, "argv", argv)

    assert main() == status
    report = json.loads(capsys.readouterr().out)
    assert report["best_verified_cycles"] == 2
    if target is not None:
        assert report["target"] == target
        assert report["target_met"] is (status == 0)
    assert report["output_written"] is (status == 0)
    assert output.exists() is (status == 0)
    if output.exists():
        emitted = json.loads(output.read_text())
        assert kernel_lift.simulator_cycles(emitted["instrs"]) == 2


def test_split_scalar_producers_offer_only_the_vector_readers_reaching_values():
    from scripts.research.constant_issue_repair import checked_ops
    from scripts.research.retiming_revectorization import alu_octets

    lanes = [slot for _, slot in _physical_octet()]
    reader = ["vstore", 64, 0]
    other = ["+", 3, 67, 68]

    def candidates(last_early, read_bundle):
        tape = [{"alu": lanes[:4]}, {"alu": lanes[4:]}]
        if last_early:
            tape.append({"alu": [other]})
        tape.append(read_bundle)
        return alu_octets(checked_ops({"instrs": tape}))

    assert candidates(False, {"alu": [other], "store": [reader]}) == (tuple(range(8)),)
    assert candidates(True, {"store": [reader]}) == ()
    assert candidates(False, {"store": [["store", 64, 0]]}) == ()


@pytest.mark.parametrize("opcode", ["//", "cdiv", "%", "-"])
def test_scalar_pack_respects_division_trap_across_store(opcode):
    from scripts.research.constant_issue_repair import checked_ops
    from scripts.research.retiming_revectorization import alu_octets

    # Early lanes have valid divisors. The first late lane reads initial zero.
    lanes = [[opcode, i, 16 + i, 32 + i] for i in range(8)]
    for split in (True, False):
        tape = [{"load": [["const", 80, 8], ["const", 81, 19]]}]
        tape += [{"load": [["const", i, 1], ["const", i + 1, 1]]} for i in (32, 34)]
        if split:
            tape += [{"alu": lanes[:4]}, {"store": [["store", 80, 81]]}, {"alu": lanes[4:]}]
        else:
            tape += [{"store": [["store", 80, 81]]}, {"alu": lanes}]
        tape.append({"store": [["vstore", 80, 0]]})
        assert bool(alu_octets(checked_ops({"instrs": tape}))) == (opcode == "-")
