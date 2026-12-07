"""Compare the compiler's store and register alternatives on the same banked program."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import replay
from solver.emission_plan import expand_plan


def build(directory, keep):
    plan = json.loads(Path("docs/studies/stage1-graded-888-plan.json").read_bytes())
    height, groups, rounds = (plan[k] for k in ("forest_height", "groups", "rounds"))
    opts = plan["build_options"]
    opts.update(
        forest_height=height,
        batch_size=groups * 8,
        rounds=rounds,
        address_forms={f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])},
    )
    opts["transform"].append("parallel-mux-fma")
    shallow = opts["packet_strided_selects"]
    existing = {(r, g) for r, g, _ in shallow}
    shallow.extend((r, g, 2) for r in (4, 15) for g in range(groups) if (r, g) not in existing)
    if keep != groups:
        opts.pop("packet_grandchild_bank_limit")
        opts["packet_grandchild_bank_sites"] = [(7, g) for g in range(keep)]
        opts["packet_child_shared_bank_sites"] = [(r, g) for r, g in opts["packet_child_shared_bank_sites"] if g < keep]
        if not opts["packet_child_shared_bank_sites"]:
            opts["packet_child_dedicated_bank"] = False
        if not keep:
            opts["packet_grandchild_shared_sink"] = False
    directory.mkdir(parents=True, exist_ok=True)
    kernel, ssa = directory / "kernel.json", directory / "ssa.json"
    tape, statistics = build_kernel_with_args(
        emission_plan=expand_plan(plan, rounds, groups, height), output_json=str(ssa), use_git_sha=False, **opts
    )
    save_kernel_to_json(tape, kernel, height, groups * 8, rounds, 123, memory_contract="graded")
    counts = Counter()
    for bundle in tape:
        counts.update({engine: len(slots) for engine, slots in bundle.items()})
    result = dict(
        kept_R7=keep,
        cycles=len(tape),
        counts=counts,
        arithmetic_lanes=counts["alu"] + 8 * counts["valu"],
        peak=statistics["peak_live"],
        instruction_sha256=sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(),
        replay=replay(kernel, ssa),
    )
    (directory / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("keep", type=int, choices=range(33), nargs="+")
    args = parser.parse_args()
    for keep in args.keep:
        row = build(args.output / str(keep), keep)
        print(keep, row["cycles"], row["arithmetic_lanes"], row["counts"], flush=True)
