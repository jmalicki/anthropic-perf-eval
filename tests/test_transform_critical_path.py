"""The critical-path rewrites R16 to R18 as `--transform` rules (docs/CRITICAL_PATH.md,
scheduler_rs/src/kernel_builder/transform/critical_path.rs): each rule rewrites the emission
without its flag into the SSA program the flag emits, op for op, and the greedy then gives the
same schedule. Every kernel is proved against its SSA program and validated.

Small builds: 6 rounds, batch 16, mirrored index, path bits, bits-flow on the cached levels
(rounds 1 to 3 select, rounds 4 and 5 gather), as tests/test_critical_path_rewrites.py.
The 16-round builds of the best kernels (1,012 path, 1,033 index) are CI only.
"""

import json
import os
import re
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from generate_ssa_kernel import validate_kernel  # noqa: E402
from kernel_build_args import TRANSFORM_RULES, build_kernel_with_args  # noqa: E402
from solver.emission_plan import expand_plan, load_plan  # noqa: E402
from verification.kernel_dataflow import check  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROUNDS, BATCH, HEIGHT = 6, 16, 10
GROUPS = BATCH // 8
BASE = dict(
    values_only=False,
    rounds=ROUNDS,
    batch_size=BATCH,
    use_greedy=True,
    merge_hash_stages=True,
    index_form="mirrored",
    cached_select="bits-flow",
    select_bit_source="path",
)

# transform name -> (the flag it stands for, sites in the small build)
RULES = {
    "reassociate-gather-xor": (dict(reassociate_gather_xor=True), 2 * GROUPS),  # rounds 4, 5
    "index-early-final": (dict(index_early_terms="final"), GROUPS),  # the final conversion
    "index-early-first-gather": (dict(index_early_terms="first-gather"), 2 * GROUPS),  # and round 4
    "select-xor-pushdown-first-pass": (dict(select_xor_pushdown="first-pass"), 3 * GROUPS),  # rounds 1 to 3
    "select-xor-pushdown-all": (dict(select_xor_pushdown="all"), 3 * GROUPS),
}

_DEST = re.compile(r"^v(\d+)_([vs])$")


def program(sched, cycles=True):
    """The SSA program of a scheduler JSON with VRegs named by first appearance, op ids by
    position and region ids dropped (they number regions in emission order, which a rewrite
    that moves an op changes); with `cycles`, each op's scheduled cycle too."""
    names = {}

    def name(vid, width):
        return names.setdefault((int(vid), width[0]), len(names))

    def walk(x):
        if isinstance(x, dict):
            if set(x) == {"VReg"}:
                return {"VReg": name(x["VReg"]["id"], x["VReg"]["width"])}
            return {k: walk(v) for k, v in x.items()}
        if isinstance(x, list):
            return [walk(v) for v in x]
        if isinstance(x, str):
            m = _DEST.match(x)
            if m:
                return "v%d" % name(m.group(1), {"v": "vector", "s": "scalar"}[m.group(2)])
        return x

    position = {op["id"]: i for i, op in enumerate(sched["ssa_ops"])}
    out = []
    for op in sched["ssa_ops"]:
        op = dict(op, id=position[op["id"]], dep_ids=sorted(position[d] for d in op["dep_ids"]))
        if not cycles:
            del op["cycle"]
        if op.get("region"):
            op["region"] = {k: v for k, v in op["region"].items() if k != "id"}
        out.append(walk(op))
    return out


def build(**options):
    """Build, prove (dataflow replay) and validate; returns (scheduler JSON, stats)."""
    opts = dict(BASE, **options)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "sched.json")
        instrs, stats = build_kernel_with_args(verbose=False, output_json=path, **opts)
        with open(path) as f:
            sched = json.load(f)
    instrs = json.loads(json.dumps(list(instrs)))
    assert check({"instrs": instrs}, sched).ok, f"dataflow replay failed for {options}"
    assert validate_kernel(instrs, HEIGHT, opts["batch_size"], opts["rounds"], 123, values_only=opts["values_only"]), (
        f"validation failed for {options}"
    )
    return sched, stats


def assert_same_build(rewritten, emitted, what):
    (r_sched, r_stats), (e_sched, e_stats) = rewritten, emitted
    assert program(r_sched, cycles=False) == program(e_sched, cycles=False), f"{what}: SSA programs differ"
    assert program(r_sched) == program(e_sched), f"{what}: same program, different schedule"
    assert r_stats["cycles"] == e_stats["cycles"], what


@pytest.fixture(scope="module")
def base():
    return build()


@pytest.mark.parametrize("rule", list(RULES))
def test_rule_reproduces_its_flag(base, rule):
    flag, sites = RULES[rule]
    rewritten = build(transform=[rule])
    assert [tuple(x) for x in rewritten[1]["transform_sites"]] == [(rule, sites)]
    assert_same_build(rewritten, build(**flag), rule)
    assert program(rewritten[0], cycles=False) != program(base[0], cycles=False), (
        "control: the rule changed the program"
    )


@pytest.mark.parametrize(
    "order",
    [
        ["reassociate-gather-xor", "index-early-final", "select-xor-pushdown-first-pass"],
        ["select-xor-pushdown-first-pass", "index-early-final", "reassociate-gather-xor"],
        ["index-early-first-gather", "select-xor-pushdown-all", "reassociate-gather-xor"],
    ],
    ids="+".join,
)
def test_rules_together_reproduce_the_flags(order):
    flags = {}
    for rule in order:
        flags.update(RULES[rule][0])
    rewritten = build(transform=order)
    assert [tuple(x) for x in rewritten[1]["transform_sites"]] == [(rule, RULES[rule][1]) for rule in order]
    assert_same_build(rewritten, build(**flags), "+".join(order))


def test_rules_compose_with_the_other_transforms():
    """The zero-based, index-bit emission rewritten by `mirror-index` and `select-bits-path`
    and then by these rules is the flag emission of all five. (`hash-merge` is left to its
    flag here: its rewrite differs from the flag emission by one variable-type label that the
    emitter leaks, see BUGS.md, and this test compares every field.)"""
    plain = dict(index_form="zero-based", select_bit_source="index", cached_select="bits")
    transforms = [
        "mirror-index",
        "select-bits-path",
        "reassociate-gather-xor",
        "index-early-final",
        "select-xor-pushdown-first-pass",
    ]
    flags = dict(
        cached_select="bits", reassociate_gather_xor=True, index_early_terms="final", select_xor_pushdown="first-pass"
    )
    rewritten = build(transform=transforms, **plain)
    assert all(sites > 0 for _, sites in rewritten[1]["transform_sites"]), rewritten[1]["transform_sites"]
    assert_same_build(rewritten, build(**flags), "five transforms")


def test_select_xor_pushdown_rule_leaves_standard_selection_alone():
    """`--select-xor-pushdown` is an error with `--cached-select standard`. Standard selection
    XORs the deferred constant into the selected node (`sel ^ K`) and the round XOR reads that;
    the rule does not take `sel ^ K` for a round XOR, so it rewrites nothing either."""
    standard = dict(cached_select="standard", select_bit_source="index")
    with pytest.raises(ValueError, match="select_xor_pushdown"):
        build_kernel_with_args(verbose=False, **dict(BASE, select_xor_pushdown="all", **standard))
    plain, _ = build(**standard)
    sched, stats = build(transform=["select-xor-pushdown-all"], **standard)
    assert [tuple(x) for x in stats["transform_sites"]] == [("select-xor-pushdown-all", 0)]
    assert program(sched) == program(plain)


def test_rules_rewrite_nothing_where_the_flags_are_errors(base):
    """A zero-based index has no update n' = 2n + bit under a SUB; with every flag already set
    nothing is left. The build is then the one without the transform."""
    sched, stats = build(index_form="zero-based", transform=["index-early-first-gather"])
    assert [tuple(x) for x in stats["transform_sites"]] == [("index-early-first-gather", 0)]
    assert program(sched) == program(build(index_form="zero-based")[0])
    flags = dict(reassociate_gather_xor=True, index_early_terms="first-gather", select_xor_pushdown="all")
    rules = ["reassociate-gather-xor", "index-early-first-gather", "select-xor-pushdown-all"]
    sched, stats = build(transform=rules, **flags)
    assert [tuple(x) for x in stats["transform_sites"]] == [(rule, 0) for rule in rules]
    assert program(sched) == program(build(**flags)[0])


def test_cli_and_binding_accept_the_same_rules():
    import argparse

    import scheduler_rs
    from kernel_build_args import add_emission_args

    parser = argparse.ArgumentParser()
    add_emission_args(parser)
    for rule in TRANSFORM_RULES:
        assert parser.parse_args(["--transform", rule]).transform == [rule]
        options = dict(index_form="mirrored", transform_plan=[["bits"]]) if rule == "tree-access" else {}
        scheduler_rs.build_tick_tock_kernel_ssa(
            HEIGHT, 2047, 8, 1, verbose=False, use_cpsat=False, transform=[rule], **options
        )
    assert set(RULES) <= set(TRANSFORM_RULES)
    with pytest.raises(ValueError) as err:
        scheduler_rs.build_tick_tock_kernel_ssa(HEIGHT, 2047, 8, 1, verbose=False, transform=["nope"])
    # The binding's message names every rule the CLI offers, and no other.
    assert re.findall(r"'([a-z-]+)'", str(err.value).split("must be one of")[1]) == TRANSFORM_RULES


# ----------------------------------------------------------------------------
# The best kernels built with the three rewrites as transforms (16 rounds: CI only)
# ----------------------------------------------------------------------------
SHAPED = dict(
    rounds=16,
    batch_size=256,
    use_greedy=True,
    greedy_barriers="none",
    greedy_priority="wavefront",
    greedy_split_shift=True,
    pressure_inflation_threshold=0.95,
    greedy_load_priority="final-last",
    greedy_groups_in_flight=32,
    greedy_stagger_cycles=9,
    merge_hash_stages=True,
    index_form="mirrored",
    greedy_justify=10,
    cached_select="standard",
    select_bit_source="index",
)
BEST = {
    "path": (
        dict(
            plan="path_flow90.json",
            select_bit_source="path",
            greedy_flow_priority="chain-first",
            greedy_alu_priority="native-first",
        ),
        1012,
        (236, 32, 116),
    ),
    "index": (dict(plan="flow90.json"), 1033, (241, 32, 79)),
}
BEST_FLAGS = dict(reassociate_gather_xor=True, index_early_terms="final", select_xor_pushdown="first-pass")
BEST_RULES = ["reassociate-gather-xor", "index-early-final", "select-xor-pushdown-first-pass"]


@pytest.mark.ci_only
@pytest.mark.parametrize("name", list(BEST))
def test_best_kernel_with_the_rewrites_as_transforms(name):
    options, cycles, sites = BEST[name]
    options = dict(SHAPED, **options)
    options["emission_plan"] = expand_plan(
        load_plan(os.path.join(ROOT, "docs/emission_plans", options.pop("plan"))), 16, 32, 10
    )
    rewritten = build(transform=BEST_RULES, **options)
    assert [tuple(x) for x in rewritten[1]["transform_sites"]] == list(zip(BEST_RULES, sites))
    assert rewritten[1]["cycles"] == cycles and not rewritten[1]["budget_exceeded"]
    assert_same_build(rewritten, build(**BEST_FLAGS, **options), name)
