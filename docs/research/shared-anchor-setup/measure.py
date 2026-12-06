"""Price complete native packet plans with and without a shared setup address."""

import argparse
from collections import Counter
import json
from pathlib import Path

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from solver.count_bounds.record_layouts import plans


ARMS = ("ordinary", "mirrored", "anchor", "shared", "shared-digit", "split", "split-shared", "split-shared-digit")
CANONICAL_ARMS = (
    "canonical-ordinary",
    "canonical-anchor",
    "canonical-shared",
    "canonical-shared-digit",
    "canonical-shared-chain",
    "canonical-shared-chain-digit",
)


def options(arm):
    if arm in CANONICAL_ARMS:
        return canonical_options(arm)
    plan = json.loads(Path("docs/studies/stage1-shared-setup-address-897-plan.json").read_text())
    scheduler = {
        name: value for name, value in plan["build_options"].items() if name.startswith(("greedy", "pressure"))
    }
    result = scheduler | {
        "forest_height": 10,
        "batch_size": 256,
        "rounds": 16,
        "index_form": "mirrored",
        "values_only": True,
        "use_git_sha": False,
        "execution_contract": "graded",
        "greedy_groups_in_flight": 16,
        "merge_hash_stages": True,
        "reassociate_gather_xor": True,
        "index_early_terms": "final",
        "select_bit_source": "path",
        "emission_plan": {"access": plan["access"]},
    }
    if arm != "ordinary":
        recipe = "anchored/mirrored" if arm == "mirrored" else "anchored/anchor"
        first, target = dict(plans(5, 256, allow_value_lease=True))[recipe]
        if "shared" in arm:
            first["anchor"]["share_staging_address"] = True
        if arm.endswith("digit"):
            target["digit_flow"] = True
        if arm.startswith("split"):
            target["stride"] = 4
            target["tree_lease"] = {"offset": 1040, "first_parent": 96}
        result["packet_records"] = [first, target]
    return result


def canonical_options(arm):
    from solver.emission_plan import expand_plan

    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_text())
    options = plan["build_options"] | {
        "forest_height": 10,
        "batch_size": 256,
        "use_git_sha": False,
        "emission_plan": expand_plan(plan, 16, 32, 10),
        "address_forms": {f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])},
    }
    if arm == "canonical-ordinary":
        return options
    first, source, target = options["packet_records"]
    options["packet_records"] = [
        first | {"offset": 336, "lease_values": True},
        source
        | {
            "offset": 360,
            "lease_values": True,
            "anchor": {
                "field": 3,
                "target_depth": 7,
                "share_staging_address": "shared" in arm,
                "chain_setup_offsets": "chain" in arm,
            },
        },
        target
        | {
            "offset": 0,
            "lookup": "anchor",
            "fields": [0, 1, 2],
            "lookbehind": True,
            "digit_flow": arm.endswith("digit"),
            "tree_lease": {"offset": 1999, "first_parent": 16, "tree_first": True},
        },
    ]
    # The graph changes. Do not apply the original fingerprint's receiver IDs.
    options.update(pure_cse_classes=None, pure_cse_signature=None)
    return options


def shared_stores(graph):
    stores = [op for op in graph["ssa_ops"] if op["opcode"] == "vstore" and op["source_info"]["phase"] == "load_data"]
    lanes = graph["vector_group_lanes"]
    payload_owner = {word: op["id"] for op in stores for word in lanes.get(str(op["srcs"][1]["VReg"]["id"]), ())}
    return sorted(
        (op["id"], payload_owner[address]) for op in stores if (address := op["srcs"][0]["VReg"]["id"]) in payload_owner
    )


def replay(instructions):
    import problem
    from upstream.tests import frozen_problem
    import random

    for abi in (problem, frozen_problem):
        for seed in (0, 67, 123, 9241):
            random.seed(seed)
            tree = abi.Tree.generate(10)
            data = abi.Input.generate(tree, 256, 16)
            memory = abi.build_mem_image(tree, data)
            expected = list(abi.reference_kernel2(memory.copy(), {}))[-1]
            machine = abi.Machine(memory.copy(), instructions, abi.DebugInfo({}))
            machine.enable_debug = machine.enable_pause = False
            machine.run()
            indices, values = memory[5:7]
            assert machine.mem[:indices] == expected[:indices]
            assert machine.mem[values:] == expected[values:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=ARMS + CANONICAL_ARMS)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cold", action="store_true")
    parser.add_argument("--address-cse", action="store_true", help="also run the post-emission affine address pass")
    opts = parser.parse_args()
    opts.output.mkdir()
    build = options(opts.arm) | {"use_greedy": not opts.cold}
    if opts.address_cse:
        build["transform"] = [*build.get("transform", []), "address-cse"]
    if opts.cold:
        build.update(
            cpsat_workers=1,
            cpsat_random_seed=0,
            cpsat_interleave=True,
            cpsat_deterministic_time=4,
            cpsat_time_limit=300,
            force_zero_gap=True,
            cpsat_objective="makespan",
            cpsat_greedy_bounds="policy-only",
            cpsat_greedy_alap_slack="none",
            cpsat_symmetry_rows="none",
            cpsat_makespan_rows="floor",
            cpsat_split_shift_hint=True,
            enable_eliminate_vbroadcast=False,
        )
    schedule = opts.output / "schedule.json"
    kwargs = args_to_build_kwargs(**build, output_json=str(schedule))
    instructions, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": opts.cold}))
    engine_counts = Counter()
    for bundle in instructions:
        engine_counts.update({key: len(v) for key, v in bundle.items()})
    graph = json.loads(schedule.read_text())
    aliases = shared_stores(graph)
    if opts.arm.startswith("canonical"):
        expected_aliases = 14
    elif opts.arm.startswith("split"):
        expected_aliases = 24
    else:
        expected_aliases = 16
    if not opts.address_cse:
        assert len(aliases) == expected_aliases * ("shared" in opts.arm)
    replay(instructions)
    (opts.output / "kernel.json").write_text(json.dumps(instructions, separators=(",", ":")))
    report = {
        "arm": opts.arm,
        "cold": opts.cold,
        "cycles": graph["total_cycles"],
        "instruction_counts": dict(engine_counts),
        "replays": 8,
        "aliases": aliases,
        "lower_bound": graph.get("lb_cycles"),
        "lb_scope": graph.get("lb_scope"),
        "peak_scratch": graph["peak_live_words"],
        "scratch_words_used": graph["scratch_words_used"],
        "budget_exceeded": stats["budget_exceeded"],
    }
    if opts.address_cse:
        report["address_cse_sites"] = dict(stats["transform_sites"]).get("address-cse", 0)
    if opts.cold:
        for key in ("cpsat_status", "cpsat_stop", "cpsat_deterministic_time", "cpsat_variables", "cpsat_constraints"):
            if key in stats:
                report[key] = stats[key]
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
