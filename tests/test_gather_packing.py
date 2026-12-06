"""Regression coverage for forming one vector use of eight scalar gathers."""

from copy import deepcopy

import pytest

from problem import SCRATCH_SIZE, VLEN
from solver.gather_packing import Pack, apply, dest, discover
from verification.kernel_dataflow import check
from verification.ssa_equivalence import check_temporal_equivalence


OTHER = 50
RESULT = 100
OTHER_WORDS = tuple(range(OTHER + 1, OTHER + 1 + VLEN))
RESULT_WORDS = tuple(range(RESULT + 1, RESULT + 1 + VLEN))
GATHERED = tuple(range(200, 200 + VLEN))
GATHER_IDS = tuple(range(20, 20 + VLEN))
SCALAR_IDS = tuple(range(30, 30 + VLEN))
GATHER_OFFSETS = tuple(8 + 3 * lane for lane in range(VLEN))
SHAPE = (1, VLEN, 4)


def reg(vid, width="scalar"):
    return {"VReg": {"id": vid, "width": width}}


def op(ident, engine, opcode, target, *args, deps=()):
    return {
        "id": ident,
        "engine": engine,
        "opcode": opcode,
        "dest": target,
        "srcs": list(args),
        "dep_ids": list(deps),
        "cycle": None,
    }


def workload_add():
    """Gather eight noncontiguous tree words and add the first dense vector."""
    ops = [
        op(0, "load", "const", "v1_s", {"Imm": 4}),
        op(1, "load", "const", "v2_s", {"Imm": 6}),
        op(2, "load", "load", "v3_s", reg(1), deps=(0,)),
        op(3, "load", "load", "v4_s", reg(2), deps=(1,)),
        op(4, "load", "vload", f"v{OTHER}_v", reg(3), deps=(2,)),
    ]
    for lane, offset in enumerate(GATHER_OFFSETS):
        address = 150 + lane
        ops.extend(
            (
                op(10 + lane, "flow", "add_imm", f"v{address}_s", reg(3), {"Imm": offset}, deps=(2,)),
                op(GATHER_IDS[lane], "load", "load", f"v{GATHERED[lane]}_s", reg(address), deps=(10 + lane,)),
            )
        )
    # The highest operation ID deliberately isn't the last issued scalar.
    for lane in (7, 0, 5, 1, 2, 6, 3, 4):
        args = reg(GATHERED[lane]), reg(OTHER_WORDS[lane])
        if lane % 2:
            args = args[::-1]
        ops.append(op(SCALAR_IDS[lane], "alu", "+", f"v{RESULT_WORDS[lane]}_s", *args, deps=(4, GATHER_IDS[lane])))
    ops.append(op(40, "store", "vstore", None, reg(4), reg(RESULT, "vector"), deps=(3, *SCALAR_IDS)))
    lanes = {str(OTHER): list(OTHER_WORDS), str(RESULT): list(RESULT_WORDS)}
    return ops, lanes


def lower_fixture(ops, lanes):
    """Give the fixture disjoint scratch homes and issue the operations in SSA order."""
    homes = {}
    cursor = 0
    for group, words in lanes.items():
        homes[int(group)] = cursor
        for word in words:
            homes[word] = cursor
            cursor += 1
    tape = []
    for instruction in ops:
        vid = dest(instruction)
        slot = [instruction["opcode"]]
        if vid is not None:
            if vid not in homes:
                homes[vid] = cursor
                cursor += 1
            slot.append(homes[vid])
        for arg in instruction["srcs"]:
            slot.append(arg["Imm"] if "Imm" in arg else homes[arg["VReg"]["id"]])
        tape.append({instruction["engine"]: [tuple(slot)]})
    assert cursor <= SCRATCH_SIZE
    return tape


def scheduler(ops, lanes):
    rounds, batch, height = SHAPE
    return {
        "ssa_ops": ops,
        "vector_group_lanes": lanes,
        "run_options": {"rounds": rounds, "batch_size": batch, "forest_height": height},
    }


def test_pack_commutative_add_keeps_lane_order_and_dependency_union():
    ops, lanes = workload_add()
    original = deepcopy((ops, lanes))
    expected = Pack(RESULT, GATHER_IDS, SCALAR_IDS, GATHERED, OTHER, "+")
    assert discover(ops, lanes) == [expected]

    packed_ops, packed_lanes = apply(ops, lanes, [expected])
    replacements = [instruction for instruction in packed_ops if instruction["opcode"] == "+"]
    (replacement,) = replacements
    assert replacement["id"] == SCALAR_IDS[4]
    assert replacement["dest"] == f"v{RESULT}_v"
    assert replacement["engine"] == "valu"
    assert replacement["cycle"] is None
    (new_group,) = packed_lanes.keys() - lanes.keys()
    assert packed_lanes[new_group] == list(GATHERED)
    assert replacement["srcs"] == [reg(int(new_group), "vector"), reg(OTHER, "vector")]
    assert replacement["dep_ids"] == [4, *GATHER_IDS]
    assert packed_ops[-1]["dep_ids"] == [3, SCALAR_IDS[4]]
    assert [o for o in packed_ops if o["id"] in GATHER_IDS] == [o for o in ops if o["id"] in GATHER_IDS]
    assert discover(packed_ops, packed_lanes) == []
    assert (ops, lanes) == original
    with pytest.raises(ValueError, match="overlapping scalar packs"):
        apply(ops, lanes, [expected, expected])


@pytest.mark.parametrize("read_kind", ["value", "dependency"])
def test_refuses_a_reader_before_the_last_scalar_write(read_kind):
    ops, lanes = workload_add()
    position = next(i for i, instruction in enumerate(ops) if instruction["id"] == SCALAR_IDS[7])
    if read_kind == "value":
        observer = op(50, "alu", "^", "v300_s", reg(RESULT_WORDS[7]), reg(1))
    else:
        observer = op(50, "alu", "^", "v300_s", reg(1), reg(2), deps=(SCALAR_IDS[7],))
    ops.insert(position + 1, observer)
    assert discover(ops, lanes) == []


def test_refuses_a_gathered_word_with_a_second_reader():
    ops, lanes = workload_add()
    ops.append(op(50, "alu", "^", "v300_s", reg(GATHERED[0]), reg(1), deps=(GATHER_IDS[0],)))
    assert discover(ops, lanes) == []


@pytest.mark.parametrize("metadata", [{"keep_live": True}, {"trace_id": 0}])
def test_refuses_observed_scalar_definitions(metadata):
    ops, lanes = workload_add()
    scalar = next(instruction for instruction in ops if instruction["id"] == SCALAR_IDS[0])
    scalar.update(metadata)
    assert discover(ops, lanes) == []


def test_refuses_noncommutative_operator_with_mixed_operand_order():
    ops, lanes = workload_add()
    for instruction in ops:
        if instruction["id"] in SCALAR_IDS:
            instruction["opcode"] = "-"
    assert discover(ops, lanes) == []


@pytest.mark.parametrize("dependency_kind", ["fma_only_deps", "vselect_only_deps", "mem_deps", "const_encodings"])
def test_refuses_dependencies_that_cannot_be_rebound_as_ordinary_users(dependency_kind):
    ops, lanes = workload_add()
    source = SCALAR_IDS[0]
    if dependency_kind == "mem_deps":
        dependency = [{"source": source, "kind": "raw", "latency": 1}]
    elif dependency_kind == "const_encodings":
        dependency = [{"producers": [source]}]
    else:
        dependency = [source]
    ops[-1][dependency_kind] = dependency
    assert discover(ops, lanes) == []


def test_refuses_a_misaligned_other_vector():
    ops, lanes = workload_add()
    a, b = (next(instruction for instruction in ops if instruction["id"] == SCALAR_IDS[i]) for i in (0, 2))
    a["srcs"][1], b["srcs"][1] = b["srcs"][1], a["srcs"][1]
    assert discover(ops, lanes) == []


def test_add_packing_complete_memory_and_dual_abi_lowering():
    from importlib import import_module

    ops, lanes = workload_add()
    packed_ops, packed_lanes = apply(ops, lanes, discover(ops, lanes))
    original = lower_fixture(ops, lanes)
    packed = lower_fixture(packed_ops, packed_lanes)
    original_ssa, packed_ssa = scheduler(ops, lanes), scheduler(packed_ops, packed_lanes)
    for tape, graph in ((original, original_ssa), (packed, packed_ssa)):
        report = check(tape, graph)
        assert report.ok, report.findings
    assert [result.verdict for result in check_temporal_equivalence(original_ssa, packed_ssa)] == [
        "proved",
        "proved",
    ]

    mask = (1 << 32) - 1
    rounds, batch, height = SHAPE
    for name in ("problem", "upstream.tests.frozen_problem"):
        machine = import_module(name)
        for seed in (0, 3, 29):
            words = [(0xFE123456 * i + seed) & mask for i in range(2 ** (height + 1) - 1)]
            words[0] = mask
            words[GATHER_OFFSETS[0]] = seed + 1
            case = machine.Input([0] * batch, [seed] * batch, rounds)
            image = machine.build_mem_image(machine.Tree(height, words), case)
            expected = list(image)
            values = image[6]
            expected[values : values + VLEN] = [(words[i] + words[j]) & mask for i, j in enumerate(GATHER_OFFSETS)]
            assert expected[values] == seed
            for tape in (original, packed):
                runner = machine.Machine(image, tape, machine.DebugInfo({}))
                runner.run()
                assert runner.mem == expected


def test_rejects_a_stale_pack_after_dependency_changes():
    ops, lanes = workload_add()
    original = discover(ops, lanes)
    ops[-1]["fma_only_deps"] = [GATHER_IDS[0]]
    with pytest.raises(ValueError, match="not available"):
        apply(ops, lanes, original)


def test_rejects_ambiguous_lane_ownership():
    ops, lanes = workload_add()
    lanes["300"] = list(OTHER_WORDS)
    with pytest.raises(ValueError, match="overlapping vector aliases"):
        discover(ops, lanes)


@pytest.mark.parametrize(
    "auxiliary",
    [
        [{"op": SCALAR_IDS[7], "reads": [], "observed": True}],
        [{"op": SCALAR_IDS[0], "reads": ["v107_s"], "observed": False}],
        [{"op": 40, "reads": ["v200_s"], "observed": False}],
    ],
)
def test_native_auxiliary_metadata_survives_packing_cli(auxiliary, tmp_path, monkeypatch):
    import json
    import sys
    from solver.gather_packing import main

    ops, lanes = workload_add()
    graph = {**scheduler(ops, lanes), "ssa_placement": "unplaced", "auxiliary_uses": auxiliary}
    src, out = tmp_path / "input.json", tmp_path / "output.json"
    src.write_text(json.dumps(graph))
    monkeypatch.setattr(sys, "argv", ["gather_packing", str(src), str(out)])
    main()
    assert json.loads(out.read_text()) == graph


def test_unrelated_observation_allows_packing_but_missing_native_table_is_ambiguous(tmp_path, monkeypatch):
    import json
    import sys
    from solver.gather_packing import main

    ops, lanes = workload_add()
    graph = {**scheduler(ops, lanes), "ssa_placement": "unplaced"}
    src, out = tmp_path / "input.json", tmp_path / "output.json"
    monkeypatch.setattr(sys, "argv", ["gather_packing", str(src), str(out)])
    src.write_text(json.dumps(graph))
    with pytest.raises(SystemExit):
        main()
    assert not out.exists()
    aux = [{"op": 40, "reads": ["v1_s"], "observed": True}]
    src.write_text(json.dumps({**graph, "auxiliary_uses": aux}))
    main()
    result = json.loads(out.read_text())
    assert result["auxiliary_uses"] == aux
    assert len(result["ssa_ops"]) == len(ops) - VLEN + 1


def test_failed_cli_export_leaves_output_available_for_retry(tmp_path, monkeypatch):
    import json
    import sys
    from solver.gather_packing import main

    ops, lanes = workload_add()
    src, out = tmp_path / "input.json", tmp_path / "output.json"
    src.write_text(json.dumps({**scheduler(ops, lanes), "ssa_placement": "unplaced", "auxiliary_uses": []}))
    monkeypatch.setattr(sys, "argv", ["gather_packing", str(src), str(out)])

    def incomplete_write(graph, file, **kwargs):
        file.write("{")
        raise OSError("disk full")

    with monkeypatch.context() as fail:
        fail.setattr(json, "dump", incomplete_write)
        with pytest.raises(OSError, match="disk full"):
            main()
    assert list(tmp_path.iterdir()) == [src]
    main()
    assert json.loads(out.read_text())["ssa_ops"][-2]["engine"] == "valu"
    with pytest.raises(FileExistsError):
        main()
