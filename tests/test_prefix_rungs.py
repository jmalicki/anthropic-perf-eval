"""Pure-Python checks of the round-prefix helpers (no build, no OR-Tools)."""

from scripts.research import prefix_native as pn
from scripts.research import prefix_slice as ps


def test_truncated_recipe_fits_the_shape():
    opts = pn.truncated_recipe(groups=4, rounds=3)
    for key, value in opts.items():
        if key.endswith("_prefix"):
            assert len(value) == 3 and max(value) <= 4, key
    assert not any(k.startswith("packet_") for k in opts)  # below 8 rounds the packet band is never visited
    assert "affine-packet-address" not in opts["transform"]
    assert "shallow_packet_groups" not in opts  # no complete D3/D4 visit in 3 rounds


def test_truncated_plan_is_cut_from_the_expanded_plan():
    plan = pn.truncated_plan(groups=2, rounds=4)
    assert plan["rounds"] == 4 and plan["groups"] == 2
    assert len(plan["access"]) == 4 and all(len(row) == 2 for row in plan["access"])


def test_store_ops_capture_then_store():
    # Group 0 from one contiguous vector; group 1 from scattered words: per-lane captures.
    live = {i: 100 + i for i in range(8)} | {8 + i: 300 + 3 * i for i in range(8)}
    head, captures, stores = ps.store_ops(live, 2, 0xB55A4F09, set(range(0, 400)), {0: True, 1: False})
    assert [lane for lane, _ in captures[0]] == [None]
    assert [lane for lane, _ in captures[1]] == list(range(8))
    for g in (0, 1):
        assert list(stores[g][-1]) == ["store"] and stores[g][-1]["store"][0][0] == "vstore"
    assert any("vbroadcast" in str(b) for b in head)


def test_prefix_native_row_uses_the_selected_solver_settings(tmp_path, monkeypatch):
    from dataclasses import asdict

    from scripts import reduced_ladder

    def build(groups, rounds, variant, out, solver):
        assert (groups, rounds, variant) == (1, 3, "recipe891")
        assert solver.build_overrides()["disable_cpsat_constraints"] == "capacity_load"
        assert solver.build_overrides()["cpsat_symmetry_rows"] == "none"
        assert solver.build_overrides()["cpsat_time_limit"] == 300
        (out / "h10-b8-r3-recipe891.kernel.json").write_text('{"instrs": []}')
        return {"proved": True}

    monkeypatch.setattr(pn, "build", build)
    solver = reduced_ladder.NativeCpsat(10, symmetry_rows="none", disable="capacity_load", time_limit=300)
    row = reduced_ladder.prefix_native_row(1, 3, "recipe891", str(tmp_path), asdict(solver))
    assert row == {"proved": True, "instrs": []}
