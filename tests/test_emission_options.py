"""Emission options (docs/EMISSION_ABLATION.md): each must build a kernel that is PROVED equal
to its SSA program, PASSES numeric validation against the reference, and emits fewer ops than
the default emission.

Builds use the greedy scheduler at 3 rounds (root, depth-1 select, depth-2 select) or 6 rounds
(adds the depth-3 select and two gather rounds), 2 groups.
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scheduler_rs  # noqa: E402
from generate_ssa_kernel import validate_kernel  # noqa: E402
from scripts import schedule_report as sr  # noqa: E402
from verification.kernel_dataflow import check  # noqa: E402

BATCH = 16
SEED = 123


def build(tmp_path, rounds, **options):
    """Build (greedy unless use_cpsat is passed); require PROVED and PASSED.

    Returns the schedule report (scripts.schedule_report.analyze) and the scheduler JSON.
    """
    path = tmp_path / ("sched_" + "_".join(f"{k}-{v}" for k, v in sorted(options.items())) + f"_{rounds}.json")
    args = dict(forest_height=10, n_nodes=2047, batch_size=BATCH, rounds=rounds, enable_valu_shift=True,
                verbose=False, use_cpsat=False, output_json=str(path), values_only=False)
    args.update(options)
    instrs, stats = scheduler_rs.build_tick_tock_kernel_ssa(**args)
    assert not stats["budget_exceeded"]
    instrs = json.loads(json.dumps(list(instrs)))
    with open(path) as f:
        sched = json.load(f)
    report = check({"instrs": instrs}, sched)
    assert report.ok, report.findings[:2]  # PROVED: kernel equals the SSA program
    values_only = bool(options.get("values_only")) or "values-only" in (options.get("transform") or [])
    # PASSED: values and indices match the reference (values only for --values-only kernels).
    assert validate_kernel(instrs, 10, BATCH, rounds, SEED, values_only=values_only)
    if values_only and rounds % 11 != 0:
        # The flag changes the output: the indices in memory are not the reference's (unless
        # the last round is the wrap round, height 10: then every final index is 0, as the
        # untouched input indices are).
        assert not validate_kernel(instrs, 10, BATCH, rounds, SEED, values_only=False)
    rep = sr.analyze(sched)
    rep["transform_sites"] = [tuple(x) for x in stats.get("transform_sites", [])]
    return rep, sched


def opcode_counts(sched):
    """(engine, opcode) -> number of SSA ops scheduled."""
    counts = {}
    for o in sched["ssa_ops"]:
        key = (o["engine"], o["opcode"])
        counts[key] = counts.get(key, 0) + 1
    return counts


def vector_op_equivalents(rep):
    return rep["emission"]["vector_op_equivalents"]


def phase_ops(sched, phase, opcode=None):
    """SSA ops emitted in one phase (hash, branch, tree_access, xor), optionally one opcode."""
    return [o for o in sched["ssa_ops"]
            if (o.get("source_info") or {}).get("phase") == phase and (opcode is None or o["opcode"] == opcode)]


# ---------------------------------------------------------------------------
# --merge-hash-stages
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("rounds", [2, 3])
def test_merge_hash_stages_saves_one_op_per_hash(tmp_path, rounds):
    base, base_sched = build(tmp_path, rounds)
    merged, merged_sched = build(tmp_path, rounds, merge_hash_stages=True)
    groups = BATCH // 8
    assert len(phase_ops(base_sched, "hash")) == 11 * groups * rounds
    assert len(phase_ops(merged_sched, "hash")) == 10 * groups * rounds
    assert vector_op_equivalents(merged) < vector_op_equivalents(base)
    assert merged["floor"]["cycles"] <= base["floor"]["cycles"]
    # Two multiply_adds and an XOR replace multiply_add, add, shift, XOR: no shift by 9 is left.
    assert len(phase_ops(merged_sched, "hash", "multiply_add")) == 4 * groups * rounds
    assert len(phase_ops(base_sched, "hash", "multiply_add")) == 3 * groups * rounds


@pytest.mark.parametrize("rounds", [2, 3])
def test_hash_merge_transform_equals_merge_hash_stages(tmp_path, rounds):
    """--transform hash-merge rewrites the default program into the merged one: PROVED, PASSED,
    the same hash ops and op counts as --merge-hash-stages."""
    merged, merged_sched = build(tmp_path, rounds, merge_hash_stages=True)
    rewritten, rewritten_sched = build(tmp_path, rounds, transform=["hash-merge"])
    assert len(phase_ops(rewritten_sched, "hash")) == len(phase_ops(merged_sched, "hash"))
    assert len(phase_ops(rewritten_sched, "hash", "multiply_add")) == 4 * (BATCH // 8) * rounds
    for key in ("vector_ops", "non_shiftable_vector_ops", "native_scalar_ops", "vector_op_equivalents"):
        assert rewritten["emission"][key] == merged["emission"][key], key
    assert len(rewritten_sched["ssa_ops"]) == len(merged_sched["ssa_ops"])


TRANSFORM_FLAGS = {"hash-merge": "merge_hash_stages", "prune-index": "prune_dead_index", "values-only": "values_only"}  # boolean flags only


@pytest.mark.parametrize("rounds", [3, 11])
@pytest.mark.parametrize("index_form", ["zero-based", "mirrored"])
@pytest.mark.parametrize("transforms", [["prune-index"], ["values-only"], ["values-only", "prune-index"],
                                        ["prune-index", "values-only", "hash-merge"]], ids="+".join)
def test_index_transforms_equal_their_flags(tmp_path, rounds, index_form, transforms):
    """--transform prune-index / values-only rewrite the default program into the one the flags
    emit: PROVED, PASSED (values only with values-only), same op counts. 11 rounds end on the
    wrap round, so the shared zero vector is the stored index."""
    flags = {TRANSFORM_FLAGS[t]: True for t in transforms}
    emitted, emitted_sched = build(tmp_path, rounds, index_form=index_form, **flags)
    rewritten, rewritten_sched = build(tmp_path, rounds, index_form=index_form, transform=transforms)
    # Each transform did what it claims: prune-index has nothing to rewrite on the mirrored
    # index (no zero-based update, C2; the flag is then a no-op too, which this test checks
    # explicitly rather than by equal counts); every other transform rewrote sites.
    for name, sites in rewritten["transform_sites"]:
        if name == "prune-index" and index_form == "mirrored":
            assert sites == 0, (name, sites)
        else:
            assert sites > 0, (name, sites)
    assert [name for name, _ in rewritten["transform_sites"]] == transforms
    for key in ("vector_ops", "non_shiftable_vector_ops", "native_scalar_ops", "vector_op_equivalents"):
        assert rewritten["emission"][key] == emitted["emission"][key], key
    assert len(rewritten_sched["ssa_ops"]) == len(emitted_sched["ssa_ops"])
    assert opcode_counts(rewritten_sched) == opcode_counts(emitted_sched)
    for engine in ("load", "store"):
        assert rewritten["engines"][engine]["ops"] == emitted["engines"][engine]["ops"], engine


@pytest.mark.parametrize("rounds", [5, 16])
@pytest.mark.parametrize("index_form", ["zero-based", "mirrored"])
@pytest.mark.parametrize("cached_select", ["bits", "mobius"])
def test_select_bits_transform_equals_select_bit_source_path(tmp_path, rounds, index_form, cached_select):
    """--transform select-bits-path rewrites the index-extraction emission into the one
    --select-bit-source path emits: PROVED, PASSED, same op counts, and fewer vector ops than
    the extraction (rounds 3, 4, 14, 15 select at depths 3 and 4)."""
    common = dict(index_form=index_form, cached_select=cached_select, tree_reduce_max_depth=4)
    extracted, _ = build(tmp_path, rounds, **common)
    emitted, emitted_sched = build(tmp_path, rounds, select_bit_source="path", **common)
    rewritten, rewritten_sched = build(tmp_path, rounds, transform=["select-bits-path"], **common)
    for key in ("vector_ops", "non_shiftable_vector_ops", "native_scalar_ops", "vector_op_equivalents"):
        assert rewritten["emission"][key] == emitted["emission"][key], key
    assert len(rewritten_sched["ssa_ops"]) == len(emitted_sched["ssa_ops"])
    assert vector_op_equivalents(rewritten) < vector_op_equivalents(extracted)


@pytest.mark.parametrize("rounds", [3, 11, 12, 16])
@pytest.mark.parametrize("cached_select,depth", [("standard", 3), ("bits", 4), ("mobius", 4)])
@pytest.mark.parametrize("extra", [[], ["prune-index"], ["values-only"]], ids=lambda e: "+".join(e) or "alone")
def test_mirror_index_transform_equals_index_form_mirrored(tmp_path, rounds, cached_select, depth, extra):
    """--transform mirror-index rewrites the zero-based program into the one --index-form
    mirrored emits: PROVED, PASSED (values only with values-only), same op counts, loads and
    stores. 11 rounds end on the wrap round; 12 and 16 select after it."""
    common = dict(cached_select=cached_select, tree_reduce_max_depth=depth)
    flags = {TRANSFORM_FLAGS[t]: True for t in extra}
    emitted, emitted_sched = build(tmp_path, rounds, index_form="mirrored", **flags, **common)
    rewritten, rewritten_sched = build(tmp_path, rounds, transform=extra + ["mirror-index"], **common)
    for key in ("vector_ops", "non_shiftable_vector_ops", "native_scalar_ops", "vector_op_equivalents"):
        assert rewritten["emission"][key] == emitted["emission"][key], key
    assert len(rewritten_sched["ssa_ops"]) == len(emitted_sched["ssa_ops"])
    for engine in ("load", "store", "flow"):
        assert rewritten["engines"][engine]["ops"] == emitted["engines"][engine]["ops"], engine


def test_transform_rejects_unknown_rule():
    with pytest.raises(ValueError, match="hash-merge"):
        scheduler_rs.build_tick_tock_kernel_ssa(10, 2047, BATCH, 2, verbose=False, transform=["nope"])


# ---------------------------------------------------------------------------
# --index-form mirrored
# ---------------------------------------------------------------------------
def test_mirrored_index_updates_in_two_ops(tmp_path):
    """6 rounds visit depths 0 to 5: root, three cached levels, two gathers."""
    rounds, groups = 6, BATCH // 8
    base, base_sched = build(tmp_path, rounds)
    mirrored, mirrored_sched = build(tmp_path, rounds, index_form="mirrored")
    # Zero-based: AND, SUB, multiply_add every round. Mirrored: AND every round, plus one
    # multiply_add except at depth 0, where n is the bit itself.
    assert len(phase_ops(base_sched, "branch")) == 3 * groups * rounds
    assert len(phase_ops(mirrored_sched, "branch")) == groups * (rounds + rounds - 1)
    assert not phase_ops(mirrored_sched, "branch", "-")
    # The initial indices are not loaded (taken to be 0); the final ones are still stored.
    assert len(phase_ops(base_sched, "load_data", "vload")) == 2 * groups
    assert len(phase_ops(mirrored_sched, "load_data", "vload")) == groups
    assert len(phase_ops(mirrored_sched, "store_data", "vstore")) == 2 * groups
    assert vector_op_equivalents(mirrored) < vector_op_equivalents(base)


@pytest.mark.parametrize("rounds", [1, 3, 11, 12, 13])
def test_mirrored_index_stores_reference_indices(tmp_path, rounds):
    """Final depth 1 and 3; the wrap round last (11), and one and two rounds after it."""
    build(tmp_path, rounds, index_form="mirrored")  # PROVED, and PASSED compares the stored indices


def test_mirrored_index_has_no_wrap_broadcast(tmp_path):
    """After the bottom level every index is 0: zero-based broadcasts 0 per group, mirrored emits nothing."""
    rounds, groups = 11, BATCH // 8
    _, base_sched = build(tmp_path, rounds)
    _, mirrored_sched = build(tmp_path, rounds, index_form="mirrored")
    wrap_round = [o for o in phase_ops(base_sched, "branch") if o["source_info"]["round"] == 10]
    assert [o["opcode"] for o in wrap_round] == ["vbroadcast"] * groups
    assert not [o for o in phase_ops(mirrored_sched, "branch") if o["source_info"]["round"] == 10]


def test_index_form_rejects_unknown_value(tmp_path):
    with pytest.raises(ValueError, match="index_form"):
        scheduler_rs.build_tick_tock_kernel_ssa(
            forest_height=10, n_nodes=2047, batch_size=BATCH, rounds=2, verbose=False, index_form="one-based")


# ---------------------------------------------------------------------------
# --prune-dead-index
# ---------------------------------------------------------------------------
def test_prune_dead_index_drops_known_index_work(tmp_path):
    """12 rounds: depth 0 twice (rounds 0 and 11) and the wrap round (10)."""
    rounds, groups = 12, BATCH // 8
    base, base_sched = build(tmp_path, rounds)
    pruned, pruned_sched = build(tmp_path, rounds, prune_dead_index=True)

    def branch(sched, rnd):
        return sorted(o["opcode"] for o in phase_ops(sched, "branch") if o["source_info"]["round"] == rnd)

    for rnd in (0, 11):  # depth 0: no multiply_add, the offset is the index
        assert branch(base_sched, rnd) == sorted(["&", "-", "multiply_add"] * groups)
        assert branch(pruned_sched, rnd) == sorted(["&", "-"] * groups)
    assert branch(base_sched, 10) == ["vbroadcast"] * groups
    # The zeros of the wrap round are not read (round 11 is at depth 0), so nothing is emitted.
    assert branch(pruned_sched, 10) == []
    assert branch(pruned_sched, 5) == branch(base_sched, 5)
    assert len(phase_ops(base_sched, "load_data", "vload")) == 2 * groups
    assert len(phase_ops(pruned_sched, "load_data", "vload")) == groups
    assert vector_op_equivalents(pruned) < vector_op_equivalents(base)


def test_prune_dead_index_shares_one_zero_vector_when_the_wrap_round_is_last(tmp_path):
    rounds, groups = 11, BATCH // 8
    _, base_sched = build(tmp_path, rounds)
    _, pruned_sched = build(tmp_path, rounds, prune_dead_index=True)
    wrap = lambda sched: [o["opcode"] for o in phase_ops(sched, "branch") if o["source_info"]["round"] == 10]  # noqa: E731
    assert wrap(base_sched) == ["vbroadcast"] * groups
    assert wrap(pruned_sched) == ["vbroadcast"]


@pytest.mark.parametrize("options", [{}, {"prune_dead_index": True}], ids=["default", "prune"])
@pytest.mark.parametrize("values_only,buffers", [(False, 2), (True, 1)], ids=["full-output", "values-only"])
def test_zero_rounds_keep_observed_loads_and_stores(tmp_path, options, values_only, buffers):
    """With no rounds each observed output needs its original load. Under the full-output
    contract, --prune-dead-index must keep the index load (CodeRabbit on #33: pruning it left nothing to store and the build panicked).

    Only PROVED is checked: reference_kernel2 does not support 0 rounds (it stores C instead of
    the input values), so numeric validation fails for the default emission as well.
    """
    path = tmp_path / "sched.json"
    instrs, stats = scheduler_rs.build_tick_tock_kernel_ssa(
        forest_height=10, n_nodes=2047, batch_size=BATCH, rounds=0, verbose=False, use_cpsat=False,
        output_json=str(path), values_only=values_only, **options)
    with open(path) as f:
        sched = json.load(f)
    assert check({"instrs": json.loads(json.dumps(list(instrs)))}, sched).ok
    groups = BATCH // 8
    assert len(phase_ops(sched, "load_data", "vload")) == buffers * groups
    assert len(phase_ops(sched, "store_data", "vstore")) == buffers * groups


def test_prune_dead_index_is_a_no_op_for_the_mirrored_form(tmp_path):
    _, mirrored = build(tmp_path, 3, index_form="mirrored")
    _, both = build(tmp_path, 3, index_form="mirrored", prune_dead_index=True)
    assert [(o["opcode"], o["engine"]) for o in mirrored["ssa_ops"]] == \
           [(o["opcode"], o["engine"]) for o in both["ssa_ops"]]


# ---------------------------------------------------------------------------
# --values-only
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("index_form", ["zero-based", "mirrored"])
def test_values_only_stores_no_indices_and_drops_what_fed_them(tmp_path, index_form):
    """3 rounds (depths 0, 1, 2): the selects of rounds 1 and 2 read the index, round 2's update is dead."""
    rounds, groups = 3, BATCH // 8
    full, full_sched = build(tmp_path, rounds, index_form=index_form)
    values, values_sched = build(tmp_path, rounds, index_form=index_form, values_only=True)
    assert len(phase_ops(full_sched, "store_data", "vstore")) == 2 * groups
    assert len(phase_ops(values_sched, "store_data", "vstore")) == groups
    last = [o for o in phase_ops(values_sched, "branch") if o["source_info"]["round"] == rounds - 1]
    assert not last, "the last round's index update only fed the index store"
    assert [o for o in phase_ops(values_sched, "branch") if o["source_info"]["round"] == rounds - 2]
    assert vector_op_equivalents(values) < vector_op_equivalents(full)
    assert values["engines"]["store"]["ops"] == groups


@pytest.mark.deep
def test_validate_only_remembers_values_only(tmp_path):
    """A kernel saved by a --values-only build is re-validated on values only."""
    from generate_ssa_kernel import load_kernel_from_json, save_kernel_to_json

    path = tmp_path / "kernel.json"
    save_kernel_to_json([{"alu": [("+", 1, 2, 3)]}], str(path), 10, BATCH, 2, SEED, values_only=True)
    _, params = load_kernel_from_json(str(path))
    assert params["values_only"] is True
    save_kernel_to_json([{"alu": [("+", 1, 2, 3)]}], str(path), 10, BATCH, 2, SEED, values_only=False)
    assert load_kernel_from_json(str(path))[1]["values_only"] is False


# ---------------------------------------------------------------------------
# --cached-select bits | bits-flow | mobius, --select-bit-source
# ---------------------------------------------------------------------------
def tree_access(sched, rnd):
    """Opcode counts of one round's tree access, constants (emitted once, not per group) left out."""
    counts = {}
    for o in phase_ops(sched, "tree_access"):
        if o["source_info"]["round"] == rnd and o["opcode"] not in ("const_choice", "vbroadcast"):
            counts[o["opcode"]] = counts.get(o["opcode"], 0) + 1
    return counts


# Per group, by depth (= round): leaf selects, selects above the leaves, extraction ops.
SELECTS = {1: (1, 0), 2: (2, 1), 3: (4, 3), 4: (8, 7)}


@pytest.mark.parametrize("mode", ["bits", "bits-flow", "mobius"])
@pytest.mark.parametrize("index_form", ["zero-based", "mirrored"])
def test_cached_select_from_branch_bits(tmp_path, mode, index_form):
    """5 rounds: root, the three cached levels and one gather round that reads the index."""
    rounds, groups = 5, BATCH // 8
    base, base_sched = build(tmp_path, rounds, index_form=index_form)
    rep, sched = build(tmp_path, rounds, index_form=index_form, cached_select=mode)
    assert tree_access(sched, 0) == {}, "one shared root vector, nothing per group"
    for depth in (1, 2, 3):
        leaves, upper = SELECTS[depth]
        expected = {}
        if mode == "bits":
            expected = {"multiply_add": leaves * groups, "select_choice": upper * groups}
        elif mode == "bits-flow":
            expected = {"select_choice": (leaves + upper) * groups}
        elif mode == "mobius":
            expected = {"multiply_add": (leaves + upper) * groups}
        if depth == 3:  # two older bits plus a SUB in the zero-based form
            top_bit = "<" if mode == "bits-flow" else ">>"
            expected.update({"&": groups, top_bit: groups})
            if index_form == "zero-based":
                expected["-"] = groups
        assert tree_access(sched, depth) == {k: v for k, v in expected.items() if v}, f"depth {depth}"
    assert tree_access(sched, 4) == tree_access(base_sched, 4), "gather round unchanged"
    assert vector_op_equivalents(rep) < vector_op_equivalents(base)
    if mode == "mobius":
        assert not any(o["opcode"] == "vselect" for o in sched["ops"])
    if mode == "bits":
        base_selects = sum(1 for o in base_sched["ssa_ops"] if o["opcode"] == "select_choice")
        assert sum(1 for o in sched["ssa_ops"] if o["opcode"] == "select_choice") < base_selects


@pytest.mark.parametrize("mode", ["bits", "mobius"])
def test_select_bit_source_path_needs_no_extraction(tmp_path, mode):
    rounds, groups = 4, BATCH // 8
    index, index_sched = build(tmp_path, rounds, index_form="mirrored", cached_select=mode)
    path, path_sched = build(tmp_path, rounds, index_form="mirrored", cached_select=mode, select_bit_source="path")
    assert tree_access(index_sched, 3).get("&") == groups
    assert "&" not in tree_access(path_sched, 3) and ">>" not in tree_access(path_sched, 3)
    assert vector_op_equivalents(path) == vector_op_equivalents(index) - 2 * groups


@pytest.mark.parametrize("mode", ["bits", "bits-flow", "mobius"])
def test_cached_select_at_depth_4(tmp_path, mode):
    """--tree-reduce-max-depth 4: 15 selects per group at depth 4, three older bits extracted."""
    rounds, groups = 6, BATCH // 8
    _, sched = build(tmp_path, rounds, index_form="mirrored", cached_select=mode, tree_reduce_max_depth=4)
    counts = tree_access(sched, 4)
    assert counts.get("multiply_add", 0) + counts.get("select_choice", 0) == 15 * groups
    assert counts["&"] == 2 * groups
    assert counts[">>"] == (groups if mode == "bits-flow" else 2 * groups)
    assert counts.get("<", 0) == (groups if mode == "bits-flow" else 0)
    assert "load" not in counts
    assert tree_access(sched, 5)["load"] == 8 * groups


@pytest.mark.parametrize("rounds", [12, 14])
def test_cached_select_after_the_wrap(tmp_path, rounds):
    """The path restarts after the wrap round: rounds 11 to 13 select with the new bits."""
    build(tmp_path, rounds, cached_select="bits", index_form="mirrored")
    build(tmp_path, rounds, cached_select="mobius")


@pytest.mark.deep
@pytest.mark.parametrize("select_choice", ["fma", "vselect", "optimize"])
def test_cached_select_bits_flow_with_cpsat_select_modes(tmp_path, select_choice):
    """Every select of bits-flow is a SelectChoice; CP-SAT must be able to encode it either way."""
    _, sched = build(tmp_path, 3, cached_select="bits-flow", index_form="mirrored", use_cpsat=True,
                     cpsat_time_limit=60.0, cpsat_deterministic_time=5.0, select_choice=select_choice)
    lowered = sched["ops"]
    if select_choice == "fma":
        assert not any(op["opcode"] == "vselect" for op in lowered)
    if select_choice == "vselect":
        assert sum(1 for op in lowered if op["opcode"] == "vselect") == (1 + 3) * (BATCH // 8)


@pytest.mark.parametrize("option, value", [("cached_select", "flow"), ("select_bit_source", "idx")])
def test_cached_select_rejects_unknown_values(option, value):
    with pytest.raises(ValueError, match=option):
        scheduler_rs.build_tick_tock_kernel_ssa(
            forest_height=10, n_nodes=2047, batch_size=BATCH, rounds=2, verbose=False, **{option: value})


# ---------------------------------------------------------------------------
# --depth4-select-rounds after-wrap (with --tree-reduce-max-depth 4)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("options", [
    {},
    {"cached_select": "bits", "index_form": "mirrored"},
    {"cached_select": "mobius", "index_form": "mirrored", "merge_hash_stages": True},
], ids=["standard", "bits-mirrored", "mobius-mirrored-merged"])
def test_depth4_select_after_wrap_gathers_round_4_and_selects_round_15(tmp_path, options):
    rounds, groups = 16, BATCH // 8
    _, every = build(tmp_path, rounds, tree_reduce_max_depth=4, **options)
    rep, after = build(tmp_path, rounds, tree_reduce_max_depth=4, depth4_select_rounds="after-wrap", **options)
    _, never = build(tmp_path, rounds, **options)

    def loads(sched, rnd):
        return tree_access(sched, rnd).get("load", 0)

    assert (loads(every, 4), loads(every, 15)) == (0, 0)
    assert (loads(after, 4), loads(after, 15)) == (8 * groups, 0)
    assert (loads(never, 4), loads(never, 15)) == (8 * groups, 8 * groups)
    assert tree_access(after, 4) == tree_access(never, 4), "first pass gathers exactly as without depth-4 caching"
    assert tree_access(after, 15) == tree_access(every, 15), "after the wrap it selects exactly as with it"
    never_rep = sr.analyze(never)
    assert rep["engines"]["load"]["ops"] < never_rep["engines"]["load"]["ops"]


def test_depth4_select_rounds_is_ignored_without_depth4_caching(tmp_path):
    _, default = build(tmp_path, 6)
    _, after = build(tmp_path, 6, depth4_select_rounds="after-wrap")
    assert [(o["opcode"], o["engine"]) for o in default["ssa_ops"]] == \
           [(o["opcode"], o["engine"]) for o in after["ssa_ops"]]


def test_depth4_select_rounds_rejects_unknown_value():
    with pytest.raises(ValueError, match="depth4_select_rounds"):
        scheduler_rs.build_tick_tock_kernel_ssa(
            forest_height=10, n_nodes=2047, batch_size=BATCH, rounds=2, verbose=False, depth4_select_rounds="last")


# ---------------------------------------------------------------------------
# Validation follows what the build did, not what was requested
# ---------------------------------------------------------------------------
def test_indices_unobserved_follows_the_outcome():
    """--transform values-only that rewrote nothing (or was refused) leaves the index stores in
    place: the indices must then be validated."""
    from generate_ssa_kernel import indices_unobserved_after_build as f
    assert f(True, None, {})
    assert not f(False, None, {"transform_sites": [("values-only", 4)]})
    assert f(False, ["values-only"], {"transform_sites": [("values-only", 4)]})
    assert not f(False, ["values-only"], {"transform_sites": [("values-only", 0)]})
    assert not f(False, ["values-only"], {"transform_sites": []})
    assert not f(False, ["prune-index", "values-only"], {"transform_sites": [("prune-index", 3), ("values-only", 0)]})


def test_stats_report_transform_sites(tmp_path):
    # 2 rounds: no wrap round, so prune-index has one site per group (round 0's update).
    rep, _ = build(tmp_path, 2, transform=["prune-index", "values-only"])
    assert rep["transform_sites"] == [("prune-index", BATCH // 8), ("values-only", BATCH // 8)]


def test_bits_flow_pairs_broadcast_high_and_emit_no_delta(tmp_path):
    """`cached_pair_high="broadcast"`: a bits-flow level's leaf pair is two broadcasts (base, high): no delta broadcast, no
    scalar subtraction and no `base + delta` add, and its leaf selects are plain SelectChoices
    (their FMA form shares `high - base` per pair as a CP-SAT CSE group). 3 rounds select at
    depths 1 and 2 (3 pairs): 3 x 9 = 27 lanes fewer than the delta form."""
    _, sched = build(tmp_path, 3, cached_select="bits-flow", tree_reduce_max_depth=2, cached_pair_high="broadcast")
    _, default = build(tmp_path, 3, cached_select="bits-flow", tree_reduce_max_depth=2)
    # The default (sum) form is unchanged: one `base + delta` add and one delta subtraction per pair.
    default_setup = [o for o in default["ssa_ops"] if (o.get("region") or {}).get("kind") == "cached_level_setup"]
    assert sum(o["opcode"] == "+" and o["dest"].endswith("_v") for o in default_setup) == 3
    setup = [o for o in sched["ssa_ops"] if (o.get("region") or {}).get("kind") == "cached_level_setup"]
    assert sum(o["opcode"] == "vbroadcast" for o in setup) == 1 + 2 * 3  # root + (base, high) x 3
    assert not any(o["opcode"] in ("+", "-") and o["engine"] in ("alu", "valu") and o["dest"].endswith("_v")
                   for o in setup)
    assert not any(o["opcode"] == "-" for o in setup)
    assert any(o["opcode"] == "select_choice" for o in sched["ssa_ops"])


@pytest.mark.parametrize("rounds", [3, 6])
def test_default_pair_form_is_the_broadcast_form_plus_exactly_the_delta_ops(tmp_path, rounds):
    """Default (`sum`) op list, exactly and in order: it is the `broadcast` op list with, per
    leaf pair, the delta's scalar subtraction and the `base + delta` add in place of the
    `vbroadcast(t1)` of `high`, and the leaf selects reading the shared delta (one-op FMA form).
    Nothing else differs, so the default emission is the pre-#257 one (also checked byte for
    byte against pre-change builds at r2/b16, r3/b64, r4/b64, r4/b256 when the PR was made)."""
    opts = dict(cached_select="bits-flow", tree_reduce_max_depth=2, merge_hash_stages=True,
                index_form="mirrored", select_bit_source="path")
    _, default = build(tmp_path, rounds, **opts)
    _, bcast = build(tmp_path, rounds, cached_pair_high="broadcast", **opts)

    def setup(o):
        return (o.get("region") or {}).get("kind") == "cached_level_setup"

    def key(o):
        return (o["opcode"], o["engine"], (o.get("region") or {}).get("kind"), o.get("var_type"),
                (o.get("source_info") or {}).get("phase"), (o.get("source_info") or {}).get("round"))

    # Default: drop each pair's `t1 - t0` (scalar ALU) and turn `base + delta` (VALU add) into
    # the high broadcast it equals; drop the delta broadcast (the vbroadcast right before it).
    seq = []
    pairs = 0
    for o in default["ssa_ops"]:
        if setup(o) and o["opcode"] == "-" and o["engine"] == "alu":
            pairs += 1
            continue
        if setup(o) and o["opcode"] == "+" and o["dest"].endswith("_v"):
            assert seq[-1][0] == "vbroadcast"  # the delta broadcast
            seq[-1] = ("vbroadcast",) + seq[-1][1:]
            continue
        seq.append(key(o))
    assert pairs == 3
    assert seq == [key(o) for o in bcast["ssa_ops"]]
    # Leaf selects: shared-delta (one-op FMA form) by default, plain (two-op) with broadcast.
    fma_ops = lambda s: sorted(o["select_fma_vector_ops"] for o in s["ssa_ops"] if o["opcode"] == "select_choice")
    assert fma_ops(default).count(1) - fma_ops(bcast).count(1) == fma_ops(bcast).count(2) - fma_ops(default).count(2)
    default_selects = [o for o in default["ssa_ops"] if o["opcode"] == "select_choice"]
    assert any(o["vselect_only_deps"] and o["fma_only_deps"] for o in default_selects)
    for o in default_selects:
        assert set(o["vselect_only_deps"]) <= set(o["dep_ids"])
        assert set(o["fma_only_deps"]).isdisjoint(o["dep_ids"])
    assert all(
        o["vselect_only_deps"] == o["fma_only_deps"] == []
        for o in bcast["ssa_ops"]
        if o["opcode"] == "select_choice" and o["select_fma_vector_ops"] == 2
    )


@pytest.mark.parametrize("rounds", [3, 6])
def test_vector_constants_transform_replaces_small_constant_broadcasts(tmp_path, rounds):
    _vector_constants_build(tmp_path, rounds)


def test_vector_constants_read_overlaps_a_live_value(tmp_path):
    """At 6 rounds some value lives in scratch words 1..7 at the ones op's cycle and the
    kernel is still PROVED and PASSED: the `z == z` read does not depend on those words."""
    foreign = _vector_constants_build(tmp_path, 6)
    assert foreign, "no live value at words 1..7 when the ones op reads them: the case is not exercised"


def _vector_constants_build(tmp_path, rounds):
    """`--transform vector-constants`: the broadcasts of 1, 2, 3, 9, 16, 19, 33, -3, -7 become
    VALU ops rooted at one `z == z` (no LOAD or FLOW root); PROVED and PASSED (`build`)."""
    small = {1, 2, 3, 9, 16, 19, 33, 2**32 - 3, 2**32 - 7}
    _, base = build(tmp_path, rounds, merge_hash_stages=True)
    _, sched = build(tmp_path, rounds, merge_hash_stages=True, transform=["vector-constants"])

    def broadcast_values(s):
        value = {o["dest"]: o["srcs"][0]["Imm"] % 2**32 for o in s["ssa_ops"]
                 if o["opcode"] == "const_choice"}
        out = []
        for o in s["ssa_ops"]:
            if o["opcode"] == "vbroadcast" and "VReg" in o["srcs"][0]:
                v = value.get(f"v{o['srcs'][0]['VReg']['id']}_s")
                if v is not None:
                    out.append(v)
        return out

    assert small & set(broadcast_values(base))
    assert not small & set(broadcast_values(sched))
    ones = [o for o in sched["ssa_ops"] if o["opcode"] == "==" and o["engine"] in ("valu", "alu")
            and not o["dep_ids"]]
    assert len(ones) == 1
    # The ones op reads scratch words 0..8, but only the zero VReg (word 0) is its operand:
    # words 1..7 are ordinary allocations, not reserved and not kept live by it. PROVED above
    # (`build`) is the check that matters when another value is live there at the read.
    read_at = ones[0]["cycle"]
    foreign = [v for v in sched["vregs"] if v["id"] != 0 and not v["is_dead"]
               and v["address"] is not None and v["address"] < 8 and v["address"] + v["size_words"] > 1
               and v["interval_start"] <= read_at <= v["interval_end"]]
    occupied_after = [v for v in sched["vregs"] if v["id"] != 0 and v["address"] is not None
                      and 1 <= v["address"] < 8]
    assert occupied_after, "words 1..7 are allocated to other values (not reserved for the ones read)"
    return foreign


def test_vector_constants_choice_offers_without_changing_the_kernel(tmp_path):
    """`--transform vector-constants-choice`: offered broadcasts carry their alternatives
    (`Broadcast` plus `Ones` or `Derive`) and nothing else changes until the scheduler chooses:
    the kernel equals the build without the rule."""
    instrs_plain = scheduler_rs.build_tick_tock_kernel_ssa(
        forest_height=10, n_nodes=2047, batch_size=BATCH, rounds=6, enable_valu_shift=True, verbose=False,
        use_cpsat=False, merge_hash_stages=True, values_only=False)[0]
    _, sched = build(tmp_path, 6, merge_hash_stages=True, transform=["vector-constants-choice"])
    offered = [o for o in sched["ssa_ops"] if o.get("vector_const_alternatives")]
    assert offered and all(o["opcode"] == "vbroadcast" for o in offered)
    assert all(o["vector_const_alternatives"][0] == {"enc": "broadcast"} for o in offered)
    assert any(a["enc"] == "ones" for o in offered for a in o["vector_const_alternatives"])
    instrs = scheduler_rs.build_tick_tock_kernel_ssa(
        forest_height=10, n_nodes=2047, batch_size=BATCH, rounds=6, enable_valu_shift=True, verbose=False,
        use_cpsat=False, merge_hash_stages=True, values_only=False, transform=["vector-constants-choice"])[0]
    assert json.loads(json.dumps(list(instrs))) == json.loads(json.dumps(list(instrs_plain)))


@pytest.mark.deep
def test_vector_constants_choice_with_cpsat_is_proved_and_passes(tmp_path):
    """CP-SAT chooses per offered broadcast between `Broadcast` and its alternative, and may drop
    a scalar root nothing then reads; the choice is resolved before address assignment, so the
    scheduler JSON is an ordinary program (no offers left) and the kernel is PROVED and PASSED
    (`build`)."""
    _, sched = build(tmp_path, 2, merge_hash_stages=True, transform=["vector-constants-choice"], use_cpsat=True,
                     cpsat_time_limit=120.0, cpsat_deterministic_time=5.0)
    assert not [o for o in sched["ssa_ops"] if o.get("vector_const_alternatives")]
