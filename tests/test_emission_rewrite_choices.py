from scripts import emission_rewrite_choices as rw


def test_solver_calibrates_then_measures_combinations(monkeypatch):
    original = dict(
        reassociate_gather_xor=True, index_early_terms="final", select_xor_pushdown="first-pass", greedy_justify=10
    )

    def measure(rows, options):
        if options["index_early_terms"] == "first-gather":
            return None
        return {
            "cycles": (
                100
                - 3 * (not options["reassociate_gather_xor"])
                - 2 * (options["select_xor_pushdown"] == "all")
                + (options["index_early_terms"] == "none")
            ),
            "score_kind": "sampled_max_not_proven_worst",
            "samples": [{"seed": 123, "cycles": 95}],
        }

    monkeypatch.setattr(rw, "_measure", measure)
    options, trace = rw.search([], original, budget=7)
    assert trace["builds"] == 7 and trace["best_cycles"] == 95
    assert options == original | {"values_only": True, "reassociate_gather_xor": False, "select_xor_pushdown": "all"}
    proposals = trace["proposals"]
    assert len({tuple(p["modes"].values()) for p in proposals}) == 6
    assert all(p["origin"] == "cp_sat_calibration" for p in proposals[:5])
    assert all(sum(v != original[k] for k, v in p["modes"].items()) == 1 for p in proposals[:5])
    assert any(p["simulator_cycles"] is None for p in proposals[:5])
    assert proposals[-1]["predicted_delta"] == -5
    assert trace["best_origin"] == proposals[-1]["origin"] == "cp_sat_combination"
    assert trace["best_score"]["score_kind"] == "sampled_max_not_proven_worst"
    assert trace["best_score"]["samples"][0]["seed"] == 123


def test_retains_seed_on_ties_and_honors_budget(monkeypatch):
    original = {name: choices[0] for name, choices in rw.MODES.items()}
    monkeypatch.setattr(rw, "_measure", lambda rows, options: {"cycles": 90, "score_kind": "exact_linear"})
    options, trace = rw.search([], original, budget=2)
    assert options == original | {"values_only": True}
    assert trace["builds"] == 2 and trace["best_origin"] == "seed"
    assert trace["best_cycles"] == trace["seed_cycles"] == 90


def test_restart_carries_only_recorded_rewrite_choices():
    import pytest

    options = {"select_xor_pushdown": "none", "greedy_justify": 0}
    assert rw.seed_rewrites({"build_options": options}) == {"select_xor_pushdown": "none"}
    assert rw.seed_rewrites([["gather"]]) == {}
    with pytest.raises(ValueError, match="reassociate_gather_xor"):
        rw.seed_rewrites({"build_options": {"reassociate_gather_xor": 1}})
