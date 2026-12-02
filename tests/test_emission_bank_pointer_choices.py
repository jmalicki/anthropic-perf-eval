import json
import multiprocessing

from scripts.emission_bank_pointer_choices import (
    CALIBRATION,
    calibration_matches,
    calibration_tables,
    coverage_tables,
    measured_rank,
    propose,
)
from scripts.study_bank_pointer import BANK, Trial, trial_options
from solver.emission_plan import expand_plan


def test_cp_sat_selects_both_representations_from_separate_calibration_arms():
    rows = json.loads(CALIBRATION.read_text())
    # The test removes all joint measurements. A joint result needs to combine two
    # independently legal, shape-matched arms.
    rows = [row for row in rows if not (row["pointer_limit"] and row["bank_limit"])]
    tables = calibration_tables(rows, 8)
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        first = pool.apply(propose, (tables, [(0, 0, 0, -1, 0)]))
        second = pool.apply(propose, (tables, [first["point"]], True))
    assert first["point"] == (0, 0, 3, 9, 16)
    assert first["predicted_cycles"] == 934
    assert second["solver_status"] == "OPTIMAL"
    shape, bank, mode, start, quota = second["point"]
    assert 0 < bank <= shape <= 8
    assert mode > 0 and 0 <= start < 16 and quota > 0


def test_apply_choice_keeps_fixed_rewrites_and_clears_graph_scoped_mask():
    seed = {
        "packet_groups": 32,
        "packet_levels": 2,
        "transform": ["pure-cse", "pack-xor"],
        "pure_cse_classes": [0],
        "pure_cse_signature": "signed",
    }
    assert trial_options(seed, Trial(0))["pure_cse_signature"] == "signed"
    chosen = trial_options(seed, Trial(8, 7, "window-flow", 16, 9, True))
    assert chosen["transform"] == seed["transform"] + [BANK]
    assert chosen["packet_third_level_groups"] == 8
    assert chosen["packet_grandchild_bank_limit"] == 7
    assert chosen["deep_pointer_prefix"] == [0] * 9 + [16] + [0] * 6
    assert chosen["pure_cse_classes"] is chosen["pure_cse_signature"] is None
    off = trial_options(chosen, Trial(0))
    assert off["transform"] == seed["transform"]
    assert off["packet_levels"] == 2
    assert off["packet_grandchild_bank_limit"] is off["deep_pointer_prefix"] is None
    assert off["deep_pointer_mode"] == "off"
    signed_pointer = chosen | {"pure_cse_classes": [0], "pure_cse_signature": "pointer"}
    same_width_off = trial_options(signed_pointer, Trial(8, 7))
    assert same_width_off["pure_cse_signature"] is None


def test_calibration_reports_changed_fixed_settings_as_extrapolation():
    anchor = json.loads(CALIBRATION.with_name("stage1-packet-935-plan.json").read_text())
    rows = expand_plan(anchor, 16, 32, 10)
    assert calibration_matches(rows, anchor["build_options"])
    assert not calibration_matches(rows, anchor["build_options"] | {"greedy_stagger_cycles": 10})
    assert not calibration_matches(
        rows, anchor["build_options"] | {"packet_address_reuse_prefix": [0] * 5 + [1] + [0] * 10}
    )


def test_calibrated_coverage_can_propose_full_reference_geometry():
    seed_path = CALIBRATION.with_name("stage1-pointer-934-round9-plan.json")
    seed = json.loads(seed_path.read_text())
    rows = expand_plan(seed, 16, 32, 10)
    _, profiles, tables = coverage_tables(rows, seed["build_options"])
    assert any(profile["options"]["shallow_packet_groups"] == [8, 32] for profile in profiles)
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        first = pool.apply(propose, (tables, [], True, len(profiles)))
    profile, width, banks, mode, start, count = first["point"]
    assert (width, banks, mode, start, count) == (32, 32, 3, 8, 32)
    assert profiles[profile]["options"]["raw_root_groups"] == 32
    assert profiles[profile]["options"]["shallow_packet_groups"] == [32, 32]
    assert coverage_tables(rows, seed["build_options"] | {"greedy_stagger_cycles": 10}) is None


def test_measured_ties_keep_seed_and_then_prefer_less_scratch():
    seed = dict(cycles=935, peak=1513)
    assert measured_rank(seed, seed) < measured_rank(dict(cycles=935, peak=1490), seed)
    assert measured_rank(dict(cycles=934, peak=1536), seed) < measured_rank(seed, seed)
    assert measured_rank(dict(cycles=934, peak=1497), seed) < measured_rank(dict(cycles=934, peak=1522), seed)


def test_bank_pointer_search_preserves_seed_and_clears_address_forms_for_trial(monkeypatch):
    from scripts import emission_bank_pointer_choices as choices

    seen = []

    def measure(work, plan):
        options = plan["build_options"]
        seen.append(options.copy())
        return {"cycles": 100 if len(seen) == 1 else 101, "peak": 100, "applied": {}}

    class Pool:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def apply(self, fn, args):
            return {"point": (0, 0, 0, -1, 0), "solver_status": "OPTIMAL"}

    class Context:
        def Pool(self, *args):
            return Pool()

    monkeypatch.setattr(choices, "coverage_tables", lambda rows, options: None)
    monkeypatch.setattr(choices, "measure", measure)
    monkeypatch.setattr(choices.multiprocessing, "get_context", lambda _: Context())
    monkeypatch.setattr(choices, "calibration_matches", lambda rows, options: False)
    seed = {"packet_groups": 32, "packet_levels": 2, "address_forms": {"123": "b"}}
    winner, _ = choices.search([["gather"] * 32 for _ in range(16)], seed, 1)
    assert seen[0]["address_forms"] == {"123": "b"}
    assert len(seen) == 2 and seen[1]["address_forms"] is None
    assert winner == seed


def test_trial_options_discards_address_forms_when_graph_changes():
    seed = {"packet_groups": 32, "packet_levels": 2, "transform": [], "address_forms": {"123": "b"}}
    assert trial_options(seed, Trial(0))["address_forms"] == {"123": "b"}
    assert trial_options(seed, Trial(8))["address_forms"] is None
