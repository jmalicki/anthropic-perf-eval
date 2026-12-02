from scripts import emission_tree_prefixes as prefixes
from scripts.emission_packet_choice import seed_packet_options


def test_joint_search_can_win_when_both_single_axes_lose(monkeypatch):
    groups = 4
    rows = [["gather"] * groups for _ in range(16)]
    points = []

    def measure(rows, options, deep):
        raw = options["raw_root_groups"]
        left, right = options["shallow_packet_groups"] or [0, 0]
        points.append((deep, raw, left, right))
        if left == groups:
            return {"scratch_exceeded": True}
        score = 100 + raw + left + right - 6 * min(raw, max(left, right))
        return {
            "simulator_cycles": score,
            "scheduled_cycles": score - 2,
            "demand": dict.fromkeys(prefixes.CAPACITY, 20),
        }

    monkeypatch.setattr(prefixes, "measure", measure)
    best, trace = prefixes.search(rows, {"packet_groups": 2}, 16, ("root", "shallow"))
    assert trace["seed_cycles"] == trace["control_cycles"] == 100
    assert trace["best_cycles"] < 100
    assert best["raw_root_groups"] > 0 and any(best["shallow_packet_groups"])
    assert all(deep == 2 for deep, *_ in points)
    assert len(set(points)) == len(points) <= 17
    assert any(r.get("scratch_exceeded") for r in trace["proposals"])
    assert all(r.get("simulator_cycles", 100) >= 100 for r in trace["proposals"] if r["origin"] == "calibration")
    assert any(r["solver_status"] for r in trace["proposals"] if r.get("simulator_cycles", 100) < 100)


def test_prefix_replay_handles_old_seed_and_infeasible_matched_control(monkeypatch):
    seed = {
        "raw_root_groups": 2,
        "shallow_packet_groups": [1, 0],
        "build_options": {"packet_groups": 3, "raw_root_groups": 0, "shallow_packet_groups": []},
    }
    opts = seed_packet_options(seed)
    assert opts == {"packet_groups": 3, "raw_root_groups": 2, "shallow_packet_groups": [1, 0]}
    assert seed_packet_options({"build_options": opts}) == opts
    assert seed_packet_options({"access": []}) == {}
    rows = [["gather"] * 4 for _ in range(16)]

    def measure(rows, options, deep):
        if not options["raw_root_groups"]:
            return {"scratch_exceeded": True}
        return {"simulator_cycles": 80, "demand": dict.fromkeys(prefixes.CAPACITY, 20)}

    monkeypatch.setattr(prefixes, "measure", measure)
    winner, trace = prefixes.search(rows, opts, 0)
    assert winner == opts
    assert trace["best_cycles"] == 80 and trace["control_cycles"] is None
    assert [r["origin"] for r in trace["proposals"]] == ["seed", "control"]


def test_full_size_prefix_model_returns_a_ranked_feasible_point():
    # At 32 groups the scaled engine demand can exceed a hundred million.
    # Expanding a max equality over that interval used to hang in presolve.
    import multiprocessing

    seed = (23, 32, 4, 4)
    points = [
        (seed, 957),
        ((23, 0, 0, 0), 961),
        ((16, 32, 4, 4), 978),
        ((23, 16, 4, 4), 959),
        ((23, 32, 16, 4), 969),
        ((0, 1, 1, 1), 1039),
    ]
    history = [
        {
            "point": list(p),
            "simulator_cycles": cycles,
            "demand": {"load": 2 * cycles - 20, "flow": cycles - 10, "compute": 30 * cycles, "store": 60},
        }
        for p, cycles in points
    ]
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        pending = pool.apply_async(prefixes.propose, (seed, 32, history, list(range(4))))
        point, predicted, status = pending.get(timeout=20)
    assert status in ("OPTIMAL", "FEASIBLE") and predicted > 0
    assert len(point) == 4 and all(0 <= n <= 32 for n in point)
    assert list(point) not in [r["point"] for r in history]


def test_interaction_design_covers_unmeasured_level_pairs_before_repeating():
    import multiprocessing

    groups = 8
    seed = (4, 0, 0)
    history = []

    def add(point):
        history.append({"point": list(point), "simulator_cycles": 100, "demand": dict.fromkeys(prefixes.CAPACITY, 20)})

    add(seed)
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        # With two eligible axes, all four corners are covered exactly once,
        # independent of the seed's interior deep-prefix setting.
        for _ in range(4):
            point, _, _ = pool.apply(prefixes.propose, (seed, groups, history, [0, 1], "corners"))
            assert point[-1] == 0 and all(x in (0, groups) for x in point[:2])
            assert list(point) not in [r["point"] for r in history]
            add(point)
        assert pool.apply(prefixes.propose, (seed, groups, history, [0, 1], "corners")) is None
        point, _, _ = pool.apply(prefixes.propose, (seed, groups, history, [0, 1], "pairs"))
        assert set(point[:2]) & {2, 4, 6}
