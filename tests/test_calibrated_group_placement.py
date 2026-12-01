"""A fixed-count proposal combines measured edits and obeys the move budget."""
from collections import Counter
import multiprocessing

from scripts.calibrated_group_placement import propose


def test_placement_optimizes_effects_jointly_and_preserves_counts():
    rows = [["bits", "bits", "gather", "gather"]]
    costs = {0: [{"bits": 0, "gather": -4}, {"bits": 0},
                 {"gather": 0, "bits": -2}, {"gather": 0, "bits": 1}]}
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        candidates = pool.apply(propose, (rows, costs, [2, 4], 4))

    assert len(candidates) == 2
    assert [delta for _, delta in candidates] == [-6, -3]
    for proposal, _ in candidates:
        assert Counter(proposal[0]) == Counter(rows[0])
        assert proposal[0][1] == "bits"
        assert sum(a != b for a, b in zip(rows[0], proposal[0])) == 2


def test_placement_replays_legacy_seed_and_records_selected_contract(monkeypatch):
    import kernel_build_args
    from scripts import calibrated_group_placement as placement
    from scripts.emission_structure import Context, baseline_rows
    from solver.emission_plan import plan_document

    plan = plan_document(baseline_rows(Context()), 10,
                         build_options={"values_only": False, "packet_groups": 3})
    builds = []

    def build(**opts):
        builds.append(opts)
        pause = {"flow": [("pause",)]}
        return [pause, {}, pause], {"budget_exceeded": False, "cycles": 1}

    monkeypatch.setattr(kernel_build_args, "build_kernel_with_args", build)
    for kwargs, expected in (({}, True), ({"values_only": False}, False), ({"build_options": {}}, True)):
        winner, trace = placement.search(plan, (), 0, 0, **kwargs)
        assert builds[-1]["values_only"] is winner["build_options"]["values_only"] is expected
        assert builds[-1]["packet_groups"] == winner["packet_groups"] == winner["build_options"]["packet_groups"] == 3
        assert trace["seed_cycles"] == trace["best_cycles"]
