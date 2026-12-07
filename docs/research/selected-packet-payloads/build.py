"""Build and physically replay an ordinary banked plan with selected payload routes."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import replay
from solver.emission_plan import expand_plan


def build(output, memory, registers, mux, *, joint_site=None, packed_xor_site=None, budget=2.0):
    plan = json.loads(Path("docs/studies/stage1-graded-888-plan.json").read_bytes())
    height, groups, rounds = (plan[k] for k in ("forest_height", "groups", "rounds"))
    batch = groups * 8
    options = plan["build_options"]
    options.update(
        forest_height=height,
        batch_size=batch,
        rounds=rounds,
        packet_bank_payload_select_groups=memory,
        packet_bank_register_select_groups=registers,
        address_forms={f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])},
    )
    if mux:
        options["transform"].append("parallel-mux-fma")
        selected = options["packet_strided_selects"]
        existing = {(r, g) for r, g, _ in selected}
        selected.extend((r, g, 2) for r in (4, 15) for g in range(groups) if (r, g) not in existing)
    if joint_site is not None and packed_xor_site is not None:
        raise ValueError("choose one whole-kernel experiment")
    if joint_site is not None or packed_xor_site is not None:
        options.update(
            use_greedy=False,
            cpsat_deterministic_time=budget,
            force_zero_gap=True,
            cpsat_workers=1,
            cpsat_random_seed=0,
            cpsat_objective="makespan",
            cpsat_makespan_rows="floor",
            cpsat_greedy_bounds="policy-only",
            cpsat_packet_payload_choice=joint_site,
            cpsat_packed_xor_choice=packed_xor_site,
            cpsat_greedy_alap_slack="none",
            cpsat_compact_precedence=False,
        )
    output.mkdir(parents=True, exist_ok=True)
    ssa, kernel = output / "ssa.json", output / "kernel.json"
    tape, _ = build_kernel_with_args(
        emission_plan=expand_plan(plan, rounds, groups, height), output_json=str(ssa), use_git_sha=False, **options
    )
    save_kernel_to_json(tape, kernel, height, batch, rounds, 123, memory_contract="graded")
    issues = Counter()
    for bundle in tape:
        issues.update({engine: len(slots) for engine, slots in bundle.items()})
    receipt = dict(
        memory_sites=memory,
        register_sites=registers,
        parallel_mux=mux,
        engine_issues=issues,
        arithmetic_lanes=issues["alu"] + 8 * issues["valu"],
        peak_live_words=json.loads(ssa.read_bytes())["peak_live_words"],
        kernel_sha256=sha256(kernel.read_bytes()).hexdigest(),
        ssa_sha256=sha256(ssa.read_bytes()).hexdigest(),
        replay=replay(kernel, ssa),
    )
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--memory", nargs="*", type=int, default=[])
    parser.add_argument("--registers", nargs="*", type=int, default=[])
    parser.add_argument(
        "--parallel-mux", action="store_true", help="Include the optional parallel-mux-fma compiler rule."
    )
    parser.add_argument("--joint-site", type=int)
    parser.add_argument("--packed-xor-site", type=int)
    parser.add_argument("--budget", type=float, default=2.0)
    args = parser.parse_args()
    build(
        args.output,
        args.memory,
        args.registers,
        args.parallel_mux,
        joint_site=args.joint_site,
        packed_xor_site=args.packed_xor_site,
        budget=args.budget,
    )
