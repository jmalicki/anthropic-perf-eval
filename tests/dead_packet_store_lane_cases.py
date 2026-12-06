import pytest

from scripts.research.dead_packet_store_lanes import lower


def fixture(values_only=True):
    return {
        "forest_height": 3,
        "batch_size": 8,
        "rounds": 1,
        "values_only": values_only,
        "instrs": [
            {"load": [["const", 1, 5], ["const", 7, 37]]},
            {"load": [["load", 2, 1]], "alu": [["+", 20, 7, 7]]},
            {"store": [["vstore", 2, 16]]},
        ],
    }


def test_removes_only_disposable_index_lane():
    tape = fixture() | {"physical_postpass": {"result_instruction_sha256": "old"}}
    result, report = lower(tape)
    assert report["retired"] == 1
    assert [r["changed"] for r in report["proof"]] == [1, 1]
    assert "alu" not in result["instrs"][1]
    assert "alu" in tape["instrs"][1]
    assert "physical_postpass" not in result


def test_preserves_observable_index_output_and_address_reads():
    tape = fixture(False)
    assert lower(tape)[0] == tape
    tape = fixture()
    tape["instrs"][2]["load"] = [["load", 3, 20]]
    tape["instrs"][0]["load"][1][-1] = 2
    assert lower(tape)[0] == tape


def test_rejects_wrong_shape():
    with pytest.raises(ValueError, match="n_nodes=.*conflicts with benchmark header"):
        lower(fixture() | {"n_nodes": 999})


def test_symbolic_guard_rejects_observable_value_even_if_proposed():
    from copy import deepcopy

    from scripts.research.constant_issue_repair import checked_ops
    from scripts.research.dead_packet_store_lanes import verify

    tape = fixture()
    tape["instrs"][0]["load"][0][-1] = 6
    candidate = deepcopy(tape)
    del candidate["instrs"][1]["alu"]
    with pytest.raises(ValueError, match="protected output"):
        verify(tape, checked_ops(tape), checked_ops(candidate))


def test_preserves_original_occupied_ticks():
    tape = fixture()
    update = tape["instrs"][1].pop("alu")
    tape["instrs"].insert(2, {"alu": update})
    assert lower(tape)[0] == tape


@pytest.mark.parametrize("opcode", ["//", "cdiv", "%"])
def test_disposable_store_can_feed_trapping_arithmetic(opcode):
    tape = fixture()
    tape["instrs"][1]["load"].append(["const", 8, 10])
    tape["instrs"][2]["flow"] = [["add_imm", 3, 2, 4]]
    tape["instrs"].extend(
        [
            {"load": [["load", 4, 3], ["load", 5, 8]]},
            {"alu": [[opcode, 6, 5, 4]]},
        ]
    )
    with pytest.raises(ValueError, match="potentially trapping"):
        lower(tape)


def overwritten_lane(with_observer=False):
    # Scratch 21 reaches the sixth value only through the first VSTORE.
    # A scalar store restores that word, while scratch 17 remains observable.
    instrs = [
        {"load": [["const", 1, 6], ["const", 7, 19]]},
        {"load": [["load", 2, 1]], "alu": [["+", 25, 7, 7], ["+", 17, 7, 7]]},
        {"flow": [["add_imm", 21, 25, 1]], "load": [["const", 48, 3]]},
        {"flow": [["add_imm", 3, 2, 5]], "store": [["vstore", 2, 16]]},
        {"store": [["store", 3, 48]]},
    ]
    if with_observer:
        # A load in the restoring bundle observes the old vector-store word.
        instrs[-1]["load"] = [["load", 8, 3]]
        instrs.append({"store": [["store", 2, 8]]})
    return {"forest_height": 3, "batch_size": 8, "rounds": 1, "values_only": False, "instrs": instrs}


def test_transitive_retirement_preserves_live_sibling():
    tape = overwritten_lane()
    assert lower(tape)[0] == tape
    result, report = lower(tape, transitive=True)
    assert report["retired"] == 2
    assert result["instrs"][1]["alu"] == [["+", 17, 7, 7]]
    assert "flow" not in result["instrs"][2]
    assert result["instrs"][3]["store"] == tape["instrs"][3]["store"]
    assert [proof["changed"] for proof in report["proof"]] == [0, 0]


def test_same_bundle_load_observes_payload_before_restore():
    tape = overwritten_lane(with_observer=True)
    result, report = lower(tape, transitive=True)
    assert report["retired"] == 0
    assert result == tape


@pytest.mark.parametrize("overwrite_all", [False, True])
def test_an_observed_lane_keeps_the_whole_vector(overwrite_all):
    tape = overwritten_lane()
    tape["instrs"][1].pop("alu")
    tape["instrs"][2] = {
        "valu": [["vbroadcast", 16, 7]],
        "flow": [["add_imm", 3, 2, 5]],
        "load": [["const", 48, 3]],
    }
    tape["instrs"][3].pop("flow")
    if overwrite_all:
        tape["instrs"][-1] = {"store": [["vstore", 2, 48]]}
    result, _ = lower(tape, transitive=True)
    assert ("valu" not in result["instrs"][2]) == overwrite_all


def test_generator_postpass_retires_verified_producers():
    from types import SimpleNamespace

    from generate_ssa_kernel import physical_instruction_sha256, retire_dead_store_producers

    body = overwritten_lane()["instrs"]
    pause = {"flow": [["pause"]]}
    instrs = [pause, *body, pause]
    args = SimpleNamespace(forest_height=3, batch_size=8, rounds=1)
    retired, report = retire_dead_store_producers(instrs, args)
    assert report["retired"] == 2
    assert report["parent_instruction_sha256"] == physical_instruction_sha256(instrs)
    assert report["result_instruction_sha256"] == physical_instruction_sha256(retired)
    assert retired[0] == retired[-1] == pause
    assert len(retired) == len(instrs)


def transient_value_then_load():
    from scripts.research.prefix_slice import _image

    tape = {"forest_height": 3, "batch_size": 8, "rounds": 1, "values_only": False}
    sampled_images = [_image(tape, seed)[0] for seed in (123, 9241)]
    threshold = max(mem[mem[4]] for mem in sampled_images)
    tape["instrs"] = [
        {"load": [["const", 1, 4], ["const", 2, 6]]},
        {"load": [["load", 3, 1], ["load", 4, 2]]},
        {"load": [["load", 5, 3], ["const", 20, 19]]},
        {"load": [["const", 6, threshold]], "store": [["store", 4, 20]]},
        {"load": [["const", 8, 1000]], "alu": [["<", 7, 6, 5]]},
        {"alu": [["*", 10, 7, 8]]},
        {"load": [["load", 11, 10]]},
        {"store": [["store", 4, 12]]},
    ]
    return tape, sampled_images[0], threshold


def test_potential_load_fault_observes_committed_transient_value():
    from copy import deepcopy

    from scripts.research.constant_issue_repair import checked_ops
    from scripts.research.dead_packet_store_lanes import verify
    from upstream.tests import frozen_problem

    tape, image, threshold = transient_value_then_load()
    broken = deepcopy(tape)
    broken["instrs"][2]["load"].pop()
    image[image[4]] = threshold + 1
    for program, expected in [(tape, 19), (broken, 0)]:
        machine = frozen_problem.Machine(image.copy(), program["instrs"], frozen_problem.DebugInfo({}))
        with pytest.raises(IndexError):
            machine.run()
        assert machine.mem[image[6]] == expected

    with pytest.raises(ValueError, match="committed memory before a potentially trapping load"):
        verify(tape, checked_ops(tape), checked_ops(broken))
    result, report = lower(tape, transitive=True)
    assert result == tape
    assert [layout["possible_trap_bundles"] for layout in report["proof"]] == [1, 1]


def test_proven_bounded_load_allows_retirement_of_the_transient_value():
    tape, _, _ = transient_value_then_load()
    tape["instrs"][4]["load"][0][-1] = 1
    result, report = lower(tape, transitive=True)
    assert result["instrs"][2]["load"] == [["load", 5, 3]]
    assert [layout["possible_trap_bundles"] for layout in report["proof"]] == [0, 0]


def test_vector_load_bound_includes_the_full_width():
    from copy import deepcopy

    from scripts.research.constant_issue_repair import checked_ops
    from scripts.research.dead_packet_store_lanes import verify

    tape, _, _ = transient_value_then_load()
    tape["instrs"][5] = {"flow": [["add_imm", 10, 4, 7]]}
    broken = deepcopy(tape)
    broken["instrs"][2]["load"].pop()
    verify(tape, checked_ops(tape), checked_ops(broken))
    for program in (tape, broken):
        program["instrs"][6]["load"][0][0] = "vload"
    with pytest.raises(ValueError, match="committed memory before a potentially trapping load"):
        verify(tape, checked_ops(tape), checked_ops(broken))
    with pytest.raises(ValueError, match="sampled memory access out of bounds"):
        lower(tape, transitive=True)


@pytest.mark.parametrize("field", ["live_ins", "live_outs"])
def test_retirement_refuses_subprogram_scratch_boundaries(field):
    tape = overwritten_lane() | {"subprogram": {field: {"v25_s": 25}}}
    with pytest.raises(ValueError, match="subprogram scratch boundaries"):
        lower(tape, transitive=True)


@pytest.mark.parametrize(
    "metadata",
    [
        {"run_options": {"forest_height": 4}},
        {"memory_contract": {"preconditions": {"header-matches-shape": {"n_nodes": 31}}}},
        {"run_options": {"memory_contract": {"preconditions": {"header-matches-shape": {"n_nodes": 31}}}}},
    ],
)
def test_retirement_checks_all_benchmark_shape_declarations(metadata):
    with pytest.raises(ValueError, match="conflicts with benchmark header"):
        lower(overwritten_lane() | metadata, transitive=True)


def test_retirement_cli_preserves_unsupported_subprogram(tmp_path, capsys, monkeypatch):
    import json
    import sys

    from scripts.research.dead_packet_store_lanes import main

    tape = overwritten_lane() | {"subprogram": {"live_outs": {"v25_s": 25}}}
    source = tmp_path / "input.json"
    out = tmp_path / "output.json"
    source.write_text(json.dumps(tape))
    monkeypatch.setattr(
        sys, "argv", ["dead_packet_store_lanes", str(source), str(out), "--transitive", "--allow-unsupported"]
    )
    main()
    assert json.loads(out.read_text()) == tape
    assert "subprogram scratch boundaries" in json.loads(capsys.readouterr().out)["skipped"]
