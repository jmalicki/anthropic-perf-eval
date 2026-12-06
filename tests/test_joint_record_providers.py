"""A small oracle for layout capability and downstream scheduling jointly."""

import json
import multiprocessing
from itertools import combinations

import pytest

from problem import SLOT_LIMITS
from solver.count_bounds import providers


CHAINS = {
    "packed": ("alu", "alu", "alu", "alu"),
    "anchored-mirrored": ("store", "alu", "alu", "alu", "alu"),
    "anchor-left": ("store", "flow", "flow"),
    "anchor-right": ("store", "flow", "flow"),
}


def make_problem(regions):
    demanded, choices, baseline, sites = [], [], [], []
    for number in range(regions):
        name = f"region-{number}"
        packed = providers.Port(name, "packed-record")
        anchored = providers.Port(name, "anchored-record")
        anchor = providers.Port(name, "address-per-item")
        result = providers.Port(name, "output-value")
        demanded.append(result)
        choices.extend(
            (
                providers.Provider(f"{name}:packed-layout", (), (packed,), providers.Work(alu=1)),
                providers.Provider(f"{name}:anchor-layout", (), (anchored, anchor), providers.Work(store=1)),
            )
        )
        alts = {}
        for variant, engines in CHAINS.items():
            inputs = (
                (packed,)
                if variant == "packed"
                else (anchored,)
                if variant == "anchored-mirrored"
                else (anchored, anchor)
            )
            consumer = providers.Work(alu=engines[1:].count("alu"), flow=engines[1:].count("flow"))
            choices.append(providers.Provider(f"{name}:{variant}", inputs, (result,), consumer))
            body = [
                dict(id=f"p{i}", engine=engine, preds=[f"p{i - 1}"] if i else [], words=1)
                for i, engine in enumerate(engines)
            ]
            alts[variant] = {"ops": body, "out": body[-1]["id"]}
        baseline.extend((f"{name}:packed-layout", f"{name}:packed"))
        sites.append(dict(id=name, cohort_key="record", alts=alts, readers=[], baseline="packed"))
    return providers.Problem((), tuple(demanded), tuple(choices), tuple(baseline)), {
        "resources": {k: SLOT_LIMITS[k] for k in ("alu", "valu", "load", "store", "flow")},
        "horizon": 12,
        "scratch_words": 16,
        "sites": sites,
    }


def solve_tiny(problem, instance):
    from solver.count_bounds import oracle, stage2  # ortools: child process (spawn Pool in the test)

    count = providers.solve(problem)
    exact = oracle.exhaustive(instance, max_assignments=16)
    joint, ties, _ = stage2.optimal_choice_set(instance)
    proto = stage2.build(instance).model.Proto()
    sizes = (len(proto.variables), len(proto.constraints), sum(ct.has_interval() for ct in proto.constraints))
    return count, exact, joint, ties, sizes


@pytest.mark.parametrize(("regions", "optimal_cycles"), [(1, 3), (2, 4)])
def test_count_and_joint_schedule_against_independent_oracle(regions, optimal_cycles):
    problem, instance = make_problem(regions)
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        count, exact, joint, ties, sizes = pool.apply(solve_tiny, (problem, instance))
    assert count["status"] == "OPTIMAL" and count["ties_complete"]
    assert all(sizes)
    assert exact["n_assignments"] == 4**regions
    assert joint == exact["optimum"] == optimal_cycles
    assert {tuple(sorted(row.items())) for row in ties} == set(exact["schedules"])
    # The record layout is selected jointly with each consumer. Pinning either
    # alternative without its required capability is never a valid cover.
    for assignment in exact["values"]:
        cover = tuple(
            provider
            for site, variant in assignment
            for provider in (
                f"{site}:packed-layout" if variant == "packed" else f"{site}:anchor-layout",
                f"{site}:{variant}",
            )
        )
        providers.validate_cover(problem, cover)
    with pytest.raises(ValueError, match="selected provider has no demand"):
        providers.validate_cover(problem, ("region-0:packed-layout", "region-0:anchor-left", *problem.baseline[2:]))

    def score_cover(cover):
        enc = sorted(tuple(name.split(":", 1)) for name in cover if not name.endswith("-layout"))
        return exact["values"][tuple(enc)]

    assert min(map(score_cover, count["covers"])) == 4
    if regions == 1:
        assert joint < min(map(score_cover, count["covers"]))
        assert {row["region-0"] for row in ties} == {"anchor-left", "anchor-right"}


@pytest.mark.deep
@pytest.mark.parametrize(("depth", "batch", "oracle_cycles"), [(3, 136, 319), (4, 264, 691), (5, 520, 1478)])
def test_native_record_covers_through_materialization(tmp_path, depth, batch, oracle_cycles):
    from dataclasses import replace
    from scheduler_rs import ScratchBudgetExceeded
    from kernel_build_args import build_kernel_with_args
    from scripts.emission_record_choices import candidate, verify, verify_lookup_edges
    from scripts.emission_structure import Context
    from solver.count_bounds.record_layouts import choose, propose
    from solver.count_bounds.replay import ReplayFailure

    ctx = Context(rounds=depth + 4, forest_height=depth + 3, batch_size=batch)
    options = ctx.build_options() | {
        "use_greedy": True,
        "greedy_priority": "wavefront",
        "greedy_barriers": "none",
        "execution_contract": "graded",
        "merge_hash_stages": False,
    }
    if depth == 5:
        options.update(greedy_groups_in_flight=16, greedy_alu_priority="native-first")
    problem, recipes = propose(options, depth_filter=depth)[depth]
    selected = choose(problem)
    assert selected["status"] == "OPTIMAL" and selected["ties_complete"]

    names = tuple(p.id for p in problem.providers)
    scores, schedules = {}, {}
    for size in range(1, len(names) + 1):
        for cover in combinations(names, size):
            try:
                providers.validate_cover(problem, cover)
            except ValueError:
                continue
            trial, records = candidate(cover, recipes, None, options)
            name = next(key for key in cover if key in recipes)
            path = tmp_path / f"{name.replace('/', '-')}.json"
            try:
                instrs, stats = build_kernel_with_args(**trial, output_json=str(path), verbose=False)
            except ScratchBudgetExceeded:
                assert depth == 5 and name == "relative/parent-cursor"
                continue
            assert not stats["budget_exceeded"]
            scores[cover] = verify(path, None, records, instrs, ctx, trial)["cycles"]
            if name in ("anchored/mirrored", "anchored/anchor") or (depth == 3 and name == "native"):
                schedules[name] = json.loads(path.read_bytes()), records
            path.unlink()
    relative = "relative/parent-cursor"
    legacy = {k: v for k, v in scores.items() if relative not in k}
    assert len(legacy) == 4 and min(legacy.values()) == oracle_cycles
    assert [row for row in selected["covers"] if relative in row] == selected["covers"]
    if depth in (3, 4):
        assert min(scores[cover] for cover in selected["covers"]) == {3: 317, 4: 689}[depth]
    else:
        assert len(scores) == 4
        # Preserve the old four-arm ranking regression independently of the fifth cover.
        legal = set().union(*legacy)
        classic = replace(problem, providers=tuple(p for p in problem.providers if p.id in legal))
        classic = replace(
            classic, setups=tuple(s for s in classic.setups if any(s.id in p.setup for p in classic.providers))
        )
        assert min(legacy[cover] for cover in choose(classic)["covers"]) == 1486

    with pytest.raises(ReplayFailure, match="selected anchor field is absent"):
        verify_lookup_edges(schedules["anchored/mirrored"][0], schedules["anchored/anchor"][1])
    if depth == 3:
        from verification.ssa_equivalence import check_temporal_equivalence, format_result

        native, anchored = (schedules[name][0] for name in ("native", "anchored/anchor"))
        for proof in check_temporal_equivalence(native, anchored, values_only=True):
            assert proof.ok and proof.proved_words == batch, format_result(proof, "native", "anchored record")
