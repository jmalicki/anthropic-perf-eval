"""`--transform tree-access --transform-plan PATH`: a tree-access plan applied as a transform
on the emitted SSA program (scheduler_rs/src/kernel_builder/transform/apply.rs) instead of by
the emitter (`--emission-plan PATH`).

- With the context as emitter flags (merged hash, mirrored index, bit source) the transformed
  program is the plan's emission op for op (ids and VRegs renamed in order of first
  appearance), and the greedy puts every op in the same cycle (scratch addresses can differ,
  since VRegs are numbered differently): at 5 rounds and 4 groups
  on every PR, and at 16 rounds and 32 groups (ci_only) for a plan that spells out
  `--cached-select bits`, docs/emission_plans/flow90.json and path_flow90.json (path bits).
- Through CP-SAT (deep tier) the program is the emission's as well, and the kernel is PROVED.
- Followed by `hash-merge` and `select-bits-path` it gives a kernel that is PROVED and PASSED,
  with the emission's op count, proved equal to the emission by verification.ssa_equivalence.
- Configurations that would choose a site twice, or that the transform cannot serve, are
  errors before anything is built.

The Rust tests (transform/tests_tree_access.rs) compare the programs with every op field; the
scheduler JSON compared here carries fewer fields but goes through the CLI's option handling.
"""

import argparse
import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scheduler_rs  # noqa: E402
from generate_ssa_kernel import validate_kernel  # noqa: E402
from kernel_build_args import add_kernel_build_args, args_to_build_kwargs  # noqa: E402
from solver.emission_plan import expand_plan, load_plan  # noqa: E402
from verification import ssa_equivalence as se  # noqa: E402
from verification.kernel_dataflow import check  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLANS = os.path.join(ROOT, "docs", "emission_plans")
SEED = 123
CONTEXT = dict(merge_hash_stages=True, index_form="mirrored")
# The greedy shape of the recorded kernels: path bits do not fit the scratch budget with the
# default shape at 16 rounds.
SHAPED = dict(
    greedy_barriers="none",
    greedy_priority="wavefront",
    greedy_split_shift=True,
    pressure_inflation_threshold=0.95,
    greedy_load_priority="final-last",
    greedy_stagger_cycles=9,
    greedy_groups_in_flight=32,
)


def build(tmp_path, name, rounds=16, batch_size=256, prove=False, **options):
    """Build through kernel_build_args (as the CLI does), greedy unless `use_greedy=False` is
    passed. Returns (instrs, sched, stats)."""
    path = tmp_path / f"sched_{name}.json"
    options.setdefault("use_greedy", True)
    options.setdefault("values_only", False)
    kwargs = args_to_build_kwargs(
        None, output_json=str(path), use_git_sha=False, rounds=rounds, batch_size=batch_size, **options
    )
    kwargs["verbose"] = False
    instrs, stats = scheduler_rs.build_tick_tock_kernel_ssa(**kwargs)
    assert not stats["budget_exceeded"]
    instrs = json.loads(json.dumps(list(instrs)))
    with open(path) as f:
        sched = json.load(f)
    if prove:
        report = check({"instrs": instrs}, sched)
        assert report.ok, report.findings[:2]  # PROVED
        assert validate_kernel(
            instrs, 10, batch_size, rounds, SEED, values_only=options["values_only"]
        )  # PASSED (values and indices)
    return instrs, sched, stats


def normalized_program(sched):
    """The SSA program without scheduling results, with op ids renumbered in order and VRegs
    renamed in order of first appearance, and region ids dropped (dense per emission): equal
    for two programs exactly when they are the same ops, operands and order."""
    ids = {op["id"]: i for i, op in enumerate(sched["ssa_ops"])}
    names = {}

    def name(vreg):
        return names.setdefault(vreg, len(names))

    out = []
    for op in sched["ssa_ops"]:
        new = {k: v for k, v in op.items() if k != "cycle"}
        new["id"] = ids[op["id"]]
        for field in ("dep_ids", "vselect_only_deps", "fma_only_deps"):
            if field in op:
                new[field] = sorted(ids[d] for d in op[field])
        if "const_encodings" in op:
            new["const_encodings"] = [
                {**encoding, "producers": [ids[producer] for producer in encoding["producers"]]}
                if "producers" in encoding
                else encoding
                for encoding in op["const_encodings"]
            ]
        new["srcs"] = [{"VReg": dict(s["VReg"], id=name(s["VReg"]["id"]))} if "VReg" in s else s for s in op["srcs"]]
        if op["dest"] is not None:
            number, width = re.fullmatch(r"v(\d+)_(\w+)", op["dest"]).groups()
            new["dest"] = f"v{name(int(number))}_{width}"
        if "region" in op:
            new["region"] = {k: v for k, v in op["region"].items() if k != "id"}
        out.append(new)
    return out


def assert_same_program(actual, expected):
    actual_ops = normalized_program(actual)
    expected_ops = normalized_program(expected)
    assert len(actual_ops) == len(expected_ops)
    for i, (got, want) in enumerate(zip(actual_ops, expected_ops, strict=True)):
        assert got == want, f"normalized SSA op {i}"


def flag_plan(rounds=16):
    """What `--cached-select bits` chooses (depth limit 3), spelled out."""
    return {"access": ["bits" if r % 11 <= 3 else "gather" for r in range(rounds)]}


MIXED = (
    [
        "bits",
        {"gather": 1, "bits": 1, "bits-flow": 1, "mobius": 1},
        ["mobius", "bits-flow", "gather", "bits"],
        {"bits-flow": 2, "gather": 2},
        {"gather": 3, "bits": 1},
    ]
    + ["gather"] * 6
    + [
        "mobius",
        {"bits": 2, "gather": 2},
        "bits-flow",
        {"mobius": 1, "bits": 3},
        {"bits-flow": 1, "mobius": 1, "gather": 2},
    ]
)


# Five rounds visit depths 0 to 4, so every cached level; every encoding appears, and levels 1 to
# 4 also gather. The last round is at depth 4 (the final index conversion reads L_4).
SMALL_MIXED = {"access": MIXED[:5]}


@pytest.mark.parametrize(
    "name,rounds,batch_size,plan,context",
    [
        ("small-flags-bits", 5, 32, flag_plan(5), {}),
        ("small-mixed", 5, 32, SMALL_MIXED, {}),
        ("small-mixed-path", 5, 32, SMALL_MIXED, dict(select_bit_source="path")),
        pytest.param("flags-bits", 16, 256, flag_plan(), {}, marks=pytest.mark.ci_only),
        pytest.param("flow90", 16, 256, os.path.join(PLANS, "flow90.json"), {}, marks=pytest.mark.ci_only),
        pytest.param(
            "path_flow90",
            16,
            256,
            os.path.join(PLANS, "path_flow90.json"),
            dict(select_bit_source="path"),
            marks=pytest.mark.ci_only,
        ),
    ],
)
def test_tree_access_transform_is_the_emission_plan_program(tmp_path, name, rounds, batch_size, plan, context):
    """The same SSA program and schedule as --emission-plan. Shallow tier: 5 rounds, 4 groups
    (every cached level and encoding), kernel PROVED and PASSED. ci_only: 16 rounds, 32 groups,
    the recorded plans.

    The kernels are not compared byte for byte: VRegs are numbered differently (the emitter also
    numbered the alternatives that were removed), and scratch addresses can then differ although
    every op sits in the same cycle (small-mixed: two cycles differ in addresses only)."""
    options = dict(CONTEXT, rounds=rounds, batch_size=batch_size, **SHAPED, **context)
    emitted_instrs, emitted, _ = build(tmp_path, "emitted", emission_plan=plan, **options)
    instrs, transformed, stats = build(
        tmp_path, "transformed", prove=rounds < 16, transform=["tree-access"], transform_plan=plan, **options
    )
    assert_same_program(transformed, emitted)
    # The same schedule: every op in the same cycle, every kernel slot the same opcode.
    assert [op["cycle"] for op in transformed["ssa_ops"]] == [op["cycle"] for op in emitted["ssa_ops"]]
    assert transformed["total_cycles"] == emitted["total_cycles"]

    def opcodes(kernel):
        return [{engine: [slot[0] for slot in slots] for engine, slots in bundle.items()} for bundle in kernel]

    assert opcodes(instrs) == opcodes(emitted_instrs)
    rows = expand_plan(load_plan(plan) if isinstance(plan, str) else plan, rounds, batch_size // 8, 10)
    selecting = sum(e != "gather" for r, row in enumerate(rows) if 1 <= r % 11 <= 4 for e in row)
    assert [tuple(x) for x in stats["transform_sites"]] == [("tree-access", selecting)]
    if "flags-bits" in name:
        # ... which is also the program of the flags the plan spells out.
        _, by_flags, _ = build(tmp_path, "flags", cached_select="bits", **options)
        assert_same_program(transformed, by_flags)
    run_options = transformed["run_options"]
    assert run_options["transform"] == ["tree-access"] and run_options["transform_plan"] == rows
    assert run_options["emission_plan"] is None


@pytest.mark.deep
def test_tree_access_transform_through_cpsat(tmp_path):
    """2 rounds, 2 groups, CP-SAT (build_and_schedule_cpsat) with a deterministic-time budget:
    round 1 is at depth 1, a choice site, selecting in one group and gathering in the other. The
    SSA program is the --emission-plan build's, and the kernel is PROVED and PASSED."""
    plan = {"access": ["bits", ["bits-flow", "gather"]]}
    options = dict(
        rounds=2,
        batch_size=16,
        use_greedy=False,
        cpsat_deterministic_time=5.0,
        cpsat_time_limit=600.0,
        index_form="mirrored",
    )
    _, emitted, _ = build(tmp_path, "emitted", emission_plan=plan, **options)
    _, transformed, stats = build(
        tmp_path, "transformed", prove=True, transform=["tree-access"], transform_plan=plan, **options
    )
    assert [tuple(x) for x in stats["transform_sites"]] == [("tree-access", 1)]
    assert_same_program(transformed, emitted)


def test_tree_access_then_hash_merge_and_path_bits_is_proved_and_passes(tmp_path):
    """Mixed plan (every cached depth, all four encodings in one round), 4 groups: tree-access,
    then hash-merge and select-bits-path as transforms, against the emission with the flags.
    PROVED, PASSED, same op count, and proved equal to the emission for every input."""
    plan = {"access": MIXED}
    _, emitted, _ = build(
        tmp_path, "emitted", batch_size=32, prove=True, **CONTEXT, select_bit_source="path", emission_plan=plan
    )
    _, transformed, stats = build(
        tmp_path,
        "transformed",
        batch_size=32,
        prove=True,
        index_form="mirrored",
        transform=["tree-access", "hash-merge", "select-bits-path"],
        transform_plan=plan,
    )
    assert [name for name, _ in stats["transform_sites"]] == ["tree-access", "hash-merge", "select-bits-path"]
    assert all(sites > 0 for _, sites in stats["transform_sites"])
    assert len(transformed["ssa_ops"]) == len(emitted["ssa_ops"])
    result = se.check_equivalence(emitted, transformed, shape=(16, 32, 10))
    assert result.verdict == "proved", se.format_result(result)


def test_tree_access_transform_cli_options(tmp_path):
    """The parsed command line reaches the binding: the plan file expanded, the transform named."""
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    plan = os.path.join(PLANS, "flow90.json")
    args = parser.parse_args(
        [
            "--use-greedy",
            "--index-form",
            "mirrored",
            "--transform",
            "tree-access",
            "--transform-plan",
            plan,
            "--transform",
            "hash-merge",
        ]
    )
    kwargs = args_to_build_kwargs(args, use_git_sha=False)
    assert kwargs["transform"] == ["tree-access", "hash-merge"]
    assert kwargs["transform_plan"] == expand_plan(load_plan(plan), 16, 32, 10)
    assert kwargs["emission_plan"] is None
    with pytest.raises(SystemExit):
        parser.parse_args(["--transform", "tree-acess"])


@pytest.mark.parametrize(
    "options,message",
    [
        (dict(transform=["tree-access"]), "needs a plan"),
        (dict(transform_plan=flag_plan(3)), "which is not given"),
        (dict(transform=["hash-merge"], transform_plan=flag_plan(3)), "which is not given"),
        (dict(transform=["tree-access"], transform_plan=flag_plan(3), emission_plan=flag_plan(3)), "chosen twice"),
        (dict(transform=["tree-access"], transform_plan=flag_plan(3), cached_select="bits"), "chosen twice"),
        (
            dict(
                transform=["tree-access"],
                transform_plan=flag_plan(3),
                tree_reduce_max_depth=4,
                depth4_select_rounds="after-wrap",
            ),
            "chosen twice",
        ),
        (dict(transform=["tree-access"], transform_plan={"access": ["gather", "bits", "bits"]}), "depth 0"),
    ],
)
def test_tree_access_transform_option_conflicts_are_rejected(options, message):
    """The conflicts kernel_build_args itself rejects, before the binding is called: a plan
    without the transform, the transform without a plan, an emitter option choosing the same
    sites, and a malformed plan. The others (not first, twice, zero-based index, mirror-index,
    R16 to R18) are the binding's (next test)."""
    with pytest.raises(ValueError, match=message):
        args_to_build_kwargs(None, use_git_sha=False, rounds=3, batch_size=16, index_form="mirrored", **options)


def test_binding_rejects_tree_access_transform_misuse():
    """The binding checks the same conflicts itself, and what only it can know."""
    base = dict(forest_height=10, n_nodes=2047, batch_size=16, rounds=3, verbose=False)
    rows = [["bits", "bits"]] * 3
    mirrored = dict(index_form="mirrored", transform=["tree-access"], transform_plan=rows)
    scheduler_rs.build_tick_tock_kernel_ssa(**base, **mirrored)  # the configuration itself is fine
    for options, message in [
        (dict(index_form="mirrored", transform=["tree-access"]), "needs a plan"),
        (dict(index_form="mirrored", transform_plan=rows), "without --transform tree-access"),
        (dict(mirrored, emission_plan=rows), "chosen twice"),
        (dict(mirrored, cached_select="bits"), "chosen twice"),
        (dict(mirrored, transform=["hash-merge", "tree-access"]), "before every other transform"),
        (dict(mirrored, transform=["tree-access", "tree-access"]), "once"),
        # A zero-based index, also with mirror-index after it: the alternatives cannot be built.
        (dict(transform=["tree-access"], transform_plan=rows), "--index-form mirrored"),
        (dict(transform=["tree-access", "mirror-index"], transform_plan=rows), "--index-form mirrored"),
        # ... and with the emitter's mirrored index, mirror-index would rewrite nothing.
        (dict(mirrored, transform=["tree-access", "mirror-index"]), "cannot be combined with --transform mirror-index"),
        # The critical-path rewrites are emitter options the alternatives are built without.
        (dict(mirrored, reassociate_gather_xor=True), "R16 to R18"),
        (dict(mirrored, index_early_terms="final"), "R16 to R18"),
        (dict(mirrored, select_xor_pushdown="first-pass"), "R16 to R18"),
        (dict(mirrored, transform_plan=[["gather", "gather"]] * 3), "depth 0"),
        (dict(mirrored, transform_plan=[["bits", "fetch"]] * 3), "fetch"),
    ]:
        with pytest.raises(ValueError, match=message):
            scheduler_rs.build_tick_tock_kernel_ssa(**base, **options)


def test_tree_access_transform_rejects_shallow_packet_access():
    options = dict(
        forest_height=4,
        n_nodes=31,
        batch_size=32,
        rounds=5,
        verbose=False,
        index_form="mirrored",
        transform=["tree-access"],
        transform_plan=[["bits-flow"] * 4 for _ in range(5)],
    )
    scheduler_rs.build_tick_tock_kernel_ssa(**options, shallow_packet_groups=[0])
    with pytest.raises(ValueError, match="--shallow-packet-groups"):
        scheduler_rs.build_tick_tock_kernel_ssa(**options, shallow_packet_groups=[1])


@pytest.mark.ci_only
@pytest.mark.parametrize(
    "plan,context",
    [
        ("flow90.json", {}),
        ("path_flow90.json", dict(select_bit_source="path")),
    ],
)
def test_tree_access_transform_16_rounds_is_proved_and_passes(tmp_path, plan, context):
    """16 rounds, batch 256, shaped greedy: the transformed build is PROVED (dataflow replay) and
    PASSED (values and indices), has the cycles of the --emission-plan build, and its SSA
    program is proved equal to that build's for every input."""
    path = os.path.join(PLANS, plan)
    options = dict(CONTEXT, **SHAPED, **context)
    _, emitted, _ = build(tmp_path, "emitted", emission_plan=path, **options)
    _, transformed, _ = build(
        tmp_path, "transformed", prove=True, transform=["tree-access"], transform_plan=path, **options
    )
    assert transformed["total_cycles"] == emitted["total_cycles"]
    result = se.check_equivalence(emitted, transformed, shape=(16, 256, 10))
    assert result.verdict == "proved", se.format_result(result)
