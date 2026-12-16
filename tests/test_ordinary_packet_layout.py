"""Native packet bands retain the original and expose guarded carries."""

import json

import pytest

from kernel_build_args import args_to_build_kwargs, build_kernel_with_args


@pytest.fixture
def options():
    return {
        "index_form": "mirrored",
        "select_bit_source": "path",
        "merge_hash_stages": True,
        "cached_select": "bits-flow",
        "execution_contract": "graded",
        "memory_contract": "frame-preserving",
        "use_greedy": True,
    }


def test_native_band_discovery_uses_shape_and_lease(options):
    import scheduler_rs

    base = args_to_build_kwargs(None, use_git_sha=False, **options)
    shape = ("forest_height", "n_nodes", "batch_size", "rounds", "values_only", "memory_contract")
    layouts = json.loads(scheduler_rs.ordinary_packet_layouts(*(base[k] for k in shape)))
    assert any(
        layout["packet_levels"] == 3
        and layout["shallow_packet_groups"] == [32, 32]
        and layout["packet_address_flow_bias"]
        and [r for r, count in enumerate(layout["packet_address_reuse_prefix"]) if count] == [5, 8]
        for layout in layouts
    )
    assert json.loads(scheduler_rs.ordinary_packet_layouts(10, 2047, 256, 16, False, base["memory_contract"])) == []
    assert json.loads(scheduler_rs.ordinary_packet_layouts(4, 31, 16, 5, True, base["memory_contract"])) == []


def test_indices_output_forces_the_original(options, tmp_path):
    shape = dict(forest_height=4, batch_size=32, rounds=5, values_only=False)
    original, _ = build_kernel_with_args(
        **options, **shape, verbose=False, use_git_sha=False, output_json=str(tmp_path / "original.json")
    )
    selected_path = tmp_path / "selected.json"
    selected, _ = build_kernel_with_args(
        **options, **shape, verbose=False, use_git_sha=False, auto_packet_band=True, output_json=str(selected_path)
    )
    receipt = json.loads(selected_path.read_text())["run_options"]["auto_packet_band"]
    assert receipt["selected"] == "original"
    assert receipt["legal_layouts"] == 0
    assert original == selected


def test_rejected_greedy_trial_leaves_other_arms_and_no_error_export(options, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "selected.json"
    _, stats = build_kernel_with_args(
        **options,
        forest_height=6,
        batch_size=104,
        rounds=7,
        auto_packet_band=True,
        scratch_budget_override=630,
        greedy_priority="wavefront",
        greedy_barriers="none",
        greedy_groups_in_flight=32,
        greedy_stagger_cycles=9,
        greedy_load_priority="final-last",
        pressure_inflation_threshold=0.95,
        greedy_split_shift=True,
        verbose=False,
        use_git_sha=False,
        output_json=str(out),
    )
    receipt = json.loads(out.read_text())["run_options"]["auto_packet_band"]
    assert receipt["trials"][0]["name"] == "original"
    assert receipt["trials"][0]["budget_exceeded"]
    assert receipt["selected"].startswith("sibling=True")
    assert stats["cycles"] == 221
    assert not (tmp_path / "scheduler_output_error.json").exists()


def test_unplaceable_packet_window_keeps_original(options, monkeypatch):
    import scheduler_rs

    from solver.ordinary_packet_layout import choose

    base = args_to_build_kwargs(None, use_git_sha=False, forest_height=6, batch_size=32, rounds=7, **options)
    original = scheduler_rs.build_tick_tock_kernel_ssa
    rejected = []

    def build(**kwargs):
        assert kwargs["speculative_build"] is True
        assert kwargs["export_error_json"] is False
        if kwargs["packet_groups"] or kwargs["shallow_packet_groups"]:
            rejected.append(kwargs["packet_groups"])
            raise scheduler_rs.ScratchAllocationFailed("no contiguous packet window")
        return original(**kwargs)

    monkeypatch.setattr(scheduler_rs, "build_tick_tock_kernel_ssa", build)
    selected, receipt = choose(base)
    assert rejected
    assert receipt["selected"] == "original"
    assert sum(t.get("allocation_failed", False) for t in receipt["trials"]) == len(rejected)
    assert selected["packet_groups"] == base["packet_groups"]


@pytest.mark.parametrize(
    "policy", ["auto_packet_band", "auto_xor_masks", "auto_cached_pair_high", "auto_joint_packet_portfolio"]
)
def test_automatic_layout_rejects_external_bound(options, policy):
    with pytest.raises(ValueError, match="makespan certificate from another emission"):
        args_to_build_kwargs(
            None,
            use_git_sha=False,
            **{policy: True},
            cpsat_makespan_lower_bound={"value": 1087, "certificate_sha256": "abc", "ssa_sha256": "def"},
            **options,
        )


def test_xor_mask_selector_keeps_an_already_raw_input(options, tmp_path):
    settings = dict(options, forest_height=3, batch_size=16, rounds=2, raw_root_groups=2)
    original, _ = build_kernel_with_args(**settings, verbose=False, use_git_sha=False)
    path = tmp_path / "selected.json"
    chosen, _ = build_kernel_with_args(
        **settings, auto_xor_masks=True, verbose=False, use_git_sha=False, output_json=str(path)
    )
    receipt = json.loads(path.read_text())["run_options"]["auto_xor_masks"]
    assert receipt["selected"] == "original"
    assert receipt["trials"][1]["transform_sites"]["cancel-xor-masks"] == 0
    assert chosen == original


def test_address_cover_without_a_live_bias_keeps_original(options):
    import scheduler_rs

    from solver.ordinary_packet_layout import choose_address_cover

    base = args_to_build_kwargs(None, use_git_sha=False, forest_height=4, batch_size=32, rounds=5, **options)
    selected, receipt = choose_address_cover(base)
    assert receipt["selected"] == "original"
    assert receipt["trials"][0]["cycles"] == receipt["trials"][1]["cycles"]
    assert receipt["trials"][1]["transform_sites"].get("packet-address-mixed", 0) == 0
    original, _ = scheduler_rs.build_tick_tock_kernel_ssa(**base)
    emitted, _ = scheduler_rs.build_tick_tock_kernel_ssa(**selected)
    assert emitted == original


def test_cached_high_retains_original_on_tie(options, tmp_path):
    settings = dict(options, forest_height=5, batch_size=32, rounds=5)
    control, _ = build_kernel_with_args(**settings, verbose=False, use_git_sha=False)
    path = tmp_path / "selected.json"
    chosen, _ = build_kernel_with_args(
        **settings, auto_cached_pair_high=True, verbose=False, use_git_sha=False, output_json=str(path)
    )
    saved = json.loads(path.read_text())["run_options"]
    receipt = saved["auto_cached_pair_high"]
    original, alternate = receipt["trials"]
    assert original["name"] == saved["cached_pair_high"] == receipt["selected"] == "sum"
    assert alternate["name"] == "broadcast"
    assert alternate["arithmetic_lanes"] < original["arithmetic_lanes"]
    assert alternate["cycles"] == original["cycles"]
    assert chosen == control


def test_cached_high_keeps_original_when_alternate_is_unplaceable(options, monkeypatch):
    import scheduler_rs

    from solver.ordinary_packet_layout import choose_cached_pair_high

    base = args_to_build_kwargs(None, use_git_sha=False, forest_height=5, batch_size=32, rounds=5, **options)
    native = scheduler_rs.build_tick_tock_kernel_ssa

    def build(**kwargs):
        assert kwargs["speculative_build"] is True
        assert kwargs["export_error_json"] is False
        if kwargs["cached_pair_high"] == "broadcast":
            raise scheduler_rs.ScratchAllocationFailed("no contiguous value window")
        return native(**kwargs)

    monkeypatch.setattr(scheduler_rs, "build_tick_tock_kernel_ssa", build)
    selected, receipt = choose_cached_pair_high(base)
    assert receipt["selected"] == selected["cached_pair_high"] == base["cached_pair_high"]
    assert receipt["trials"][1]["allocation_failed"]


def test_cached_high_can_select_broadcast_on_an_independent_shape(options, tmp_path):
    settings = dict(
        options,
        forest_height=6,
        batch_size=96,
        rounds=9,
        greedy_priority="wavefront",
        greedy_barriers="none",
        enable_valu_shift=False,
    )
    path = tmp_path / "selected.json"
    _, stats = build_kernel_with_args(
        **settings, auto_cached_pair_high=True, verbose=False, use_git_sha=False, output_json=str(path)
    )
    saved = json.loads(path.read_text())["run_options"]
    receipt = saved["auto_cached_pair_high"]
    original, alternate = receipt["trials"]
    assert original["cycles"] == 290
    assert saved["cached_pair_high"] == receipt["selected"] == "broadcast"
    assert alternate["cycles"] == stats["cycles"] == 289
    assert alternate["peak_live_words"] < original["peak_live_words"]


def test_cached_high_auto_requires_stable_address_form_keys(options):
    with pytest.raises(ValueError, match="round/group address-form keys"):
        args_to_build_kwargs(**options, auto_cached_pair_high=True, address_forms={"v9": "b"})
    named = {"r3.g0": "b"}
    kwargs = args_to_build_kwargs(**options, auto_cached_pair_high=True, address_forms=named)
    assert kwargs["address_forms"] == named


def test_cached_high_physical_score_uses_occupied_bundles(monkeypatch):
    import generate_ssa_kernel as compiler

    issue = {"alu": [["+", 4, 0, 0]]}
    original = [issue] * 10
    alternate = [*([issue] * 6), {}, {}, {}]

    def retime(tape, _):
        if tape is original:
            return [issue] * 8, {"before": 10, "after": 8}
        return tape, None

    monkeypatch.setattr(compiler, "retime_physical_scratch", retime)
    assert compiler.cached_pair_high_physical_score(original, None) == 8
    assert compiler.cached_pair_high_physical_score(alternate, None) == 6


def test_joint_packets_can_choose_adjacent_records_without_a_three_level_band(options, tmp_path):
    settings = dict(
        options,
        forest_height=6,
        batch_size=104,
        rounds=7,
        greedy_priority="wavefront",
        greedy_barriers="none",
        greedy_groups_in_flight=32,
        greedy_stagger_cycles=9,
        greedy_load_priority="final-last",
        pressure_inflation_threshold=0.95,
        greedy_split_shift=True,
    )
    original, original_stats = build_kernel_with_args(
        **settings, auto_packet_band=True, auto_cached_pair_high=True, verbose=False, use_git_sha=False
    )
    path = tmp_path / "joint.json"
    selected, stats = build_kernel_with_args(
        **settings, auto_joint_packet_portfolio=True, verbose=False, use_git_sha=False, output_json=str(path)
    )
    metadata = json.loads(path.read_text())["run_options"]
    assert metadata["auto_joint_packet_portfolio"]["selected"] == "ordinary"
    chain = metadata["auto_packet_record_chain"]
    assert chain["selected"] == "3/5/root-first"
    assert chain["fallback_cycles"] == original_stats["cycles"]
    assert stats["cycles"] < original_stats["cycles"]
    assert selected != original
    assert [(record["depth"], record["lease_values"]) for record in metadata["packet_records"]] == [
        (3, False),
        (5, True),
    ]
    # Fewer cycles is not enough: the selected kernel must compute the reference result on
    # both simulators (every word outside the indices region preserved) and equal its SSA
    # program symbolically.
    from tests.test_packet_records import _replay
    from verification.kernel_dataflow import check, format_report

    _replay(selected, settings)
    report = check(selected, json.loads(path.read_text()))
    assert report.ok, format_report(report)


def test_joint_packets_derive_its_own_address_choices(options):
    with pytest.raises(ValueError, match="independent discovery"):
        args_to_build_kwargs(**options, auto_joint_packet_portfolio=True, address_forms={"r3.g0": "b"})


def test_record_chain_producer_requires_fresh_ordinary_emission(options):
    from solver.joint_packet_portfolio import choose_record_chain

    native = args_to_build_kwargs(**options, transform=["pure-cse"], use_git_sha=False)
    with pytest.raises(ValueError, match="ordinary emission"):
        choose_record_chain(native, native)


@pytest.mark.parametrize(
    ("kind", "rnd", "opcode", "corrupt"),
    [
        ("tree_access:gather", 4, "-", "swap-address"),
        ("tree_access:gather", 4, "-", "wrong-bias"),
        ("node_xor", 4, "^", "duplicate-state"),
        ("node_xor", 4, "^", "duplicate-payload"),
        ("index_step", 3, "&", "wrong-bit-input"),
        ("index_step", 3, "multiply_add", "wrong-parent"),
        ("tree_access:gather", 4, "^", "wrong-mask"),
        ("tree_access:gather", 4, "^", "swap-loaded-lanes"),
    ],
)
def test_record_chain_requires_actual_coordinate_and_payload(options, tmp_path, kind, rnd, opcode, corrupt):
    from solver.joint_packet_portfolio import place, record_chain_layouts

    native = args_to_build_kwargs(**options, use_git_sha=False, forest_height=6, batch_size=64, rounds=7)
    _, source, _ = place(native, tmp_path, emit_only=True)
    assert list(record_chain_layouts(native, source))
    op = next(
        op
        for op in source["ssa_ops"]
        if (region := op.get("region"))
        and region["kind"] == kind
        and region["round"] == rnd
        and region.get("group") == 0
        and op["opcode"] == opcode
    )
    # Keep shape, region labels and dependency metadata unchanged.
    args = op["srcs"]
    if corrupt == "swap-address":
        args[0], args[1] = args[1], args[0]
    elif corrupt in {"wrong-bias", "duplicate-payload", "wrong-bit-input", "wrong-parent"}:
        args[0] = args[1]
    elif corrupt == "duplicate-state":
        args[1] = args[0]
    elif corrupt == "wrong-mask":
        args[1] = args[0]
    else:
        lanes = source["vector_group_lanes"][str(args[0]["VReg"]["id"])]
        lanes[0], lanes[1] = lanes[1], lanes[0]
    assert not list(record_chain_layouts(native, source))


def test_joint_packets_keeps_valid_ordinary_when_the_calibration_does_not_allocate(monkeypatch):
    import scheduler_rs
    import solver.joint_packet_portfolio as portfolio

    options = {
        "packet_levels": 3,
        "packet_address_reuse_prefix": [1],
        "shallow_packet_groups": [1],
        "cached_pair_high": "sum",
        "transform": [],
        "run_options_json": "{}",
    }
    fallback = options | {"cached_pair_high": "broadcast"}

    def place(config, folder):
        if config["cached_pair_high"] == "sum":
            raise scheduler_rs.ScratchAllocationFailed("no contiguous packet window")
        return {"instrs": []}, {}, {"cycles": 9}

    monkeypatch.setattr(portfolio, "place", place)
    selected, report = portfolio.choose_joint(options, fallback)
    assert selected["cached_pair_high"] == fallback["cached_pair_high"]
    assert report["selected"] == "ordinary"
    assert report["ordinary"] == 9
    assert "no contiguous packet window" in report["refused"][0]["reason"]


@pytest.mark.parametrize(
    "policy", ["auto_packet_band", "auto_xor_masks", "auto_cached_pair_high", "auto_joint_packet_portfolio"]
)
def test_only_final_layout_receives_window_contract(options, policy, tmp_path, monkeypatch):
    import scheduler_rs

    original = scheduler_rs.build_tick_tock_kernel_ssa
    trials = []

    def build(**kwargs):
        metadata = json.loads(kwargs["run_options_json"])
        if kwargs.get("speculative_build"):
            assert not kwargs["use_cpsat"]
            assert kwargs.get("window_contract_json") is None
            assert not metadata.get("window_contract")
            trials.append(bool(kwargs.get("emit_only")))
            return original(**kwargs)
        assert kwargs["use_cpsat"]
        assert json.loads(kwargs["window_contract_json"]) == metadata["window_contract"]
        return metadata["window_contract"]

    monkeypatch.setattr(scheduler_rs, "build_tick_tock_kernel_ssa", build)
    report = tmp_path / "windows.json"
    settings = dict(options, use_greedy=False, forest_height=6, batch_size=32, rounds=7)
    spec = build_kernel_with_args(
        **settings,
        **{policy: True},
        verbose=False,
        use_git_sha=False,
        window_contract=True,
        window_contract_report=str(report),
        window_contract_tail=7,
    )
    assert spec["output"] == str(report)
    assert spec["contract"]["tail_window"] == 7
    assert False in trials
    if policy == "auto_joint_packet_portfolio":
        assert True in trials
    assert not report.exists()


def test_only_final_joint_layout_tags_alternatives(options, monkeypatch):
    import scheduler_rs

    original = scheduler_rs.build_tick_tock_kernel_ssa
    trials = []

    def build(**kwargs):
        policy = kwargs["greedy_alt_policy"]
        assert json.loads(kwargs["run_options_json"])["greedy_alt_policy"] == policy
        if kwargs.get("speculative_build"):
            assert not kwargs["use_cpsat"] and policy == "off"
            trials.append(bool(kwargs.get("emit_only")))
            return original(**kwargs)
        assert kwargs["use_cpsat"] and policy == "tag"
        return policy

    monkeypatch.setattr(scheduler_rs, "build_tick_tock_kernel_ssa", build)
    settings = dict(options, use_greedy=False, forest_height=6, batch_size=32, rounds=7)
    assert (
        build_kernel_with_args(
            **settings, auto_joint_packet_portfolio=True, greedy_alt_policy="tag", verbose=False, use_git_sha=False
        )
        == "tag"
    )
    assert set(trials) == {False, True}


def test_deferred_bank_portfolio_cannot_share_a_window_report(options):
    settings = dict(
        options,
        use_greedy=False,
        transform=["packet-grandchild-bank"],
        packet_grandchild_cpsat_choice=True,
        window_contract=True,
        use_git_sha=False,
    )
    with pytest.raises(ValueError, match="--window-contract.*--packet-grandchild-cpsat-choice"):
        args_to_build_kwargs(**settings)
    assert args_to_build_kwargs(**settings, packet_grandchild_cpsat_seed_bounded=True)["window_contract_json"]
