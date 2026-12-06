"""Compare ordered STORE ties on ordinary SSA packet kernels."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import random

import problem
from kernel_build_args import build_kernel_with_args
from scripts.research.greedy_neighbourhood import resolve_address_encoding
from solver.emission_plan import expand_plan
from upstream.tests import frozen_problem


def measure(tape, shape, model, seed):
    """Check final Values and trace genuine conflicting physical writes."""
    conflicting_bundles = 0

    class Traced(model.Machine):
        def step(self, instr, core):
            self.bundle_stores = {}
            super().step(instr, core)

        def store(self, core, *slot):
            nonlocal conflicting_bundles
            addr = core.scratch[slot[1]]
            width = model.VLEN if slot[0] == "vstore" else 1
            source = slot[2]
            writes = {addr + lane: core.scratch[source + lane] for lane in range(width)}
            conflicting_bundles += any(
                cell in self.bundle_stores and self.bundle_stores[cell] != value for cell, value in writes.items()
            )
            self.bundle_stores.update(writes)
            super().store(core, *slot)
            assert all(self.mem_write[cell] == value for cell, value in writes.items())

    height, batch, rounds = shape
    rng = random.Random(seed)
    tree = model.Tree(height, [rng.randrange(1 << 30) for _ in range((1 << (height + 1)) - 1)])
    args = model.Input([0] * batch, [rng.randrange(1 << 30) for _ in range(batch)], rounds)
    image = model.build_mem_image(tree, args)
    vm = Traced(image.copy(), tape, model.DebugInfo({}))
    vm.enable_pause = vm.enable_debug = False
    vm.run()
    expected = list(model.reference_kernel2(image.copy()))[-1]
    values = image[6]
    assert vm.mem[values : values + batch] == expected[values : values + batch]
    assert vm.mem[: image[4]] == image[: image[4]]
    return dict(abi=model.__name__, seed=seed, conflicting_bundles=conflicting_bundles, memory_sha256=digest(vm.mem))


def digest(obj):
    return sha256(json.dumps(obj, separators=(",", ":")).encode()).hexdigest()


def build_case(case, out, cp):
    common = dict(use_greedy=not cp, emit_pauses=False, execution_contract="graded", use_git_sha=False, verbose=False)
    if cp:
        common.update(cpsat_deterministic_time=2, cpsat_workers=1)
    if case == "graded890":
        plan = json.loads(Path("docs/studies/stage1-graded-890-plan.json").read_bytes())
        shape = (10, 256, 16)
        opts = plan["build_options"] | dict(common, forest_height=10, batch_size=256)
        rows = expand_plan(plan, 16, 32, 10)
        encoding = plan["incumbent"]["address_encoding"]
        discovery = {key: value for key, value in opts.items() if key != "verbose"}
        forms, _ = resolve_address_encoding(
            rows, discovery | {"use_greedy": True}, out / "discovery.ssa.json", encoding
        )
        return shape, opts | forms | dict(emission_plan=rows)
    shape = (7, 256, 8)
    shared = case == "shared"
    return shape, dict(
        common,
        forest_height=7,
        batch_size=256,
        rounds=8,
        index_form="mirrored",
        select_bit_source="path",
        values_only=True,
        packet_groups=4,
        packet_levels=3,
        transform=["packet-grandchild-bank"],
        packet_grandchild_bank_sites=[[7, 1], [7, 2]] if shared else [[7, 1]],
        packet_grandchild_shared_sink=shared,
        greedy_barriers="none",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=("single", "shared", "graded890"))
    parser.add_argument("out", type=Path)
    parser.add_argument("--cp", action="store_true")
    args = parser.parse_args()
    args.out.mkdir()
    shape, options = build_case(args.case, args.out, args.cp)
    results = {}
    for label, ties in (("strict", False), ("ordered", True)):
        report = args.out / f"{label}.ssa.json"
        tape, stats = build_kernel_with_args(**options, allow_ordered_store_ties=ties, output_json=str(report))
        ops = json.loads(report.read_bytes())["ssa_ops"]
        by_id = {op["id"]: op for op in ops}
        weak = [
            (edge["source"], op)
            for op in ops
            for edge in op.get("mem_deps", ())
            if edge["kind"] == "waw" and edge["latency"] == 0 and edge["source"] in by_id
        ]
        pairs = sum(op["cycle"] >= 0 and op["cycle"] == by_id[source]["cycle"] for source, op in weak)
        counts = {engine: sum(len(bundle.get(engine, ())) for bundle in tape) for engine in problem.SLOT_LIMITS}
        runs = [measure(tape, shape, model, seed) for model in (problem, frozen_problem) for seed in (7, 123, 9241)]
        results[label] = dict(
            cycles=len(tape),
            tape_sha256=digest(tape),
            weak_waw_edges=len(weak),
            tied_pairs=pairs,
            issues=counts,
            samples=runs,
            solver={
                key: stats[key]
                for key in ("cpsat_status", "cpsat_stop", "cpsat_deterministic_time", "lb_cycles")
                if key in stats and stats[key] is not None
            },
        )
        with (args.out / f"{label}.json").open("x") as out:
            json.dump(tape, out, separators=(",", ":"))
    assert [row["memory_sha256"] for row in results["strict"]["samples"]] == [
        row["memory_sha256"] for row in results["ordered"]["samples"]
    ]
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
