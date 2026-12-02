"""Project the pinned 880 reference onto the available emitter choices and measure it."""

import argparse
import ast
import json
import random
from itertools import product
from pathlib import Path

from scripts.attribute_kernel_gap import REFERENCE_HASH, machine_slots, reference_rows
from scripts.compose_packet_choices import write
from scripts.study_bank_pointer import ENGINES, Trial, measure, trial_options
from solver.emission_plan import expand_plan, plan_document

INCUMBENT = Path("docs/studies/stage1-pointer-934-round9-plan.json")


def reference_access(source, kernel):
    """Extract active source coordinates after auditing issue slots against the capture."""
    slots = machine_slots(kernel)
    reference_rows(source, slots)
    module = ast.parse(source.read_bytes())
    issue = ast.literal_eval(
        next(node.value for node in module.body if isinstance(node, ast.Assign) and node.targets[0].id == "_ISSUE_PLAN")
    )

    def active(family):
        axes, cycles = issue[family]
        return [coords for coords, cycle in zip(product(*axes), cycles, strict=True) if cycle is not None]

    packet = active("packet")
    shallow = {
        str(r): len(
            {group for round_, group, _ in packet if round_ == r} | ({31} if r == 14 and active("packet_10") else set())
        )
        for r in (3, 14)
    }
    overlap = {str(r): sorted({group for round_, group, _ in active("overlap_child") if round_ == r}) for r in (4, 15)}
    round7_stores = (
        sum(round_ == 5 and word == 4 for round_, _, _, word in active("packet_3"))
        + sum(word == 6 for _, _, word in active("packet_6"))
        + len(active("packet_7"))
        + len(active("packet_8"))
    )
    return {
        "source_sha256": REFERENCE_HASH,
        "raw_root_groups": len({coords[0] for family in ("root_xor", "root_xor_2") for coords in active(family)}),
        "shallow_packet_groups": shallow,
        "shallow_overlap_consumer_groups": overlap,
        "deep_packet_groups": len({group for group, _ in active("packet_2")}),
        "round6_scratch_select_groups": sorted(group for (group,) in active("packet_select")),
        "round6_bank_groups": sorted(
            group for family in ("middle_node", "middle_bank_node") for (group,) in active(family)
        ),
        "round7_bank_groups": len({group for (group,) in active("leaf_node")}),
        "round7_bank_stores": round7_stores,
        "round8_to10_window_groups": {
            str(r): len({group for round_, group, _ in active("deep_packet") if round_ == r}) for r in (8, 9, 10)
        },
        "slots": {engine: sum(len(bundle.get(engine, ())) for bundle in kernel["instrs"]) for engine in ENGINES},
    }


def reference_contract(kernel):
    """Check the captured machine program against the two compiler memory contracts."""
    import problem
    from upstream.tests import frozen_problem

    results = {}
    for model in (frozen_problem, problem):
        random.seed(123)
        tree = model.Tree.generate(10)
        inp = model.Input.generate(tree, 256, 16)
        mem = model.build_mem_image(tree, inp)
        tree_p, indices_p, values_p = mem[4:7]
        ends = (0, tree_p, indices_p, values_p, values_p + 256, len(mem))
        machine = model.Machine(mem, kernel["instrs"], model.DebugInfo(scratch_map={}), n_cores=model.N_CORES)
        machine.enable_pause = machine.enable_debug = False
        try:
            machine.run()
        except (AssertionError, IndexError) as err:
            results[model.__name__] = {"failure": type(err).__name__}
        else:
            expected = list(model.reference_kernel2(mem))[-1]
            regions = ("header", "tree", "indices", "values", "extra")
            changes = {
                region: sum(a != b for a, b in zip(machine.mem[lo:hi], expected[lo:hi]))
                for region, lo, hi in zip(regions, ends, ends[1:])
            }
            results[model.__name__] = {"cycles": machine.cycle, "cycle_format": 2, "different_words": changes}
    return results


def experiments(anchor, coverage):
    rows = expand_plan(anchor, 16, 32, 10)
    incumbent = anchor["build_options"]
    yield "934-control", anchor
    shallow = list(coverage["shallow_packet_groups"].values())
    deep = coverage["deep_packet_groups"]
    pointers = coverage["round8_to10_window_groups"]["8"]
    bank = coverage["round7_bank_groups"]
    root = coverage["raw_root_groups"]
    projected = incumbent | {"shallow_packet_groups": shallow, "packet_groups": deep, "raw_root_groups": root}
    pack_prefix = list(projected["pack_xor_prefix"])
    pack_prefix[4] = shallow[0]
    projected["pack_xor_prefix"] = pack_prefix
    choices = (
        ("root-only", incumbent | {"raw_root_groups": root}, None),
        ("shallow-coverage", projected | {"raw_root_groups": incumbent["raw_root_groups"]}, None),
        ("shallow-and-root", projected, None),
        ("full-three-level", projected, Trial(deep)),
        (
            "full-three-level-window",
            projected,
            Trial(deep, pointer_mode="window", pointer_limit=pointers, pointer_start=8),
        ),
        (
            "full-three-level-flow",
            projected,
            Trial(deep, pointer_mode="window-flow", pointer_limit=pointers, pointer_start=8),
        ),
        ("full-bank", projected, Trial(deep, bank)),
        ("full-bank-window", projected, Trial(deep, bank, "window", pointers, 8)),
        ("full-bank-flow", projected, Trial(deep, bank, "window-flow", pointers, 8)),
        ("partial-bank-window", projected, Trial(deep, 4, "window", pointers, 8)),
        ("partial-bank-flow", projected, Trial(deep, 4, "window-flow", pointers, 8)),
    )
    for label, opts, trial in choices:
        if trial is not None:
            opts = trial_options(opts, trial)
        yield label, plan_document(rows, 10, build_options=opts)


def neighbors(options):
    for bank in (8, 16, 24, 28, 30, 31):
        yield f"bank{bank}", {"packet_grandchild_bank_limit": bank}
    for start, quotas in ((8, (8, 16, 24, 28, 30, 31)), (9, (16, 32))):
        for quota in quotas:
            prefix = [quota if r == start else 0 for r in range(16)]
            yield f"pointer{start}-{quota}", {"deep_pointer_prefix": prefix}
    for bank, quota in product((24, 28, 30), repeat=2):
        prefix = [quota if r == 8 else 0 for r in range(16)]
        yield f"joint-{bank}-{quota}", {"packet_grandchild_bank_limit": bank, "deep_pointer_prefix": prefix}
    for shallow in (16, 24, 28, 30):
        pack_prefix = list(options["pack_xor_prefix"])
        pack_prefix[4] = shallow
        yield f"shallow{shallow}", {"shallow_packet_groups": [shallow, 32], "pack_xor_prefix": pack_prefix}
    for cap in (0, 8, 16, 24, 32, 48, 64, None):
        suffix = "-all" if cap is None else str(cap)
        yield f"affine{suffix}", {"affine_packet_limit": cap}


def measure_neighbors(out, plan, best):
    out.mkdir(exist_ok=True)
    options = plan["build_options"]
    rows = {}
    for label, overrides in neighbors(options):
        candidate = plan | {"build_options": options | overrides}
        row = measure(out, candidate)
        if row.get("cycles", float("inf")) < best:
            best = row["cycles"]
            row = measure(out, candidate, save=label)
        rows[label] = {"overrides": overrides, **row}
        print(label, row, flush=True)
    write(out / "trials.json", rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--neighbors", action="store_true", help="also measure nearby full-bank options")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    kernel = json.loads(args.kernel.read_text())
    coverage = reference_access(args.source, kernel)
    rows = {}
    plans = dict(experiments(json.loads(INCUMBENT.read_text()), coverage))
    for label, plan in plans.items():
        row = measure(args.out, plan, save=label)
        print(label, row, flush=True)
        rows[label] = {"options": plan["build_options"], **row}
    write(
        args.out / "projection.json",
        {"reference": coverage, "reference_contract": reference_contract(kernel), "measurements": rows},
    )
    if args.neighbors:
        measure_neighbors(args.out / "neighbors", plans["full-bank-flow"], rows["full-bank-flow"]["cycles"])


if __name__ == "__main__":
    main()
