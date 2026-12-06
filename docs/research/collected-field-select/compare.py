"""Compare collected packet column encodings on the native 16-round graded configuration."""

from collections import Counter
from copy import deepcopy
import argparse
import hashlib
import json
import re
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.memory_contract_report import report
from solver.emission_plan import expand_plan
from solver.memory_contract import MemoryContract
from verification.kernel_dataflow import check, format_report

ARMS = {
    "original": None,
    "forced": "collected-field-select-fma",
    "open": "collected-field-select-delta",
}


def configure(arm, deterministic_time):
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_bytes())
    options = deepcopy(plan["build_options"])
    options.update(
        forest_height=10,
        batch_size=256,
        rounds=16,
        memory_contract="graded",
    )
    _, mid, distal = options["packet_records"]
    mid["anchor"] = dict(field=3, target_depth=7, half_anchors=True, chain_setup_offsets=True)
    distal.update(offset=0, lease_values=False, tree_resident=119, lookup="anchor")
    options["packet_address_reuse_prefix"][7] = 0
    # The same packet layout runs on the base compiler without the later
    # region-aware carry pass. Disable the dependent R9 reuse and leave
    # the three-bit address forms at their compiler-selected definitions.
    options["packet_address_reuse_prefix"][9] = 0
    if transform := ARMS[arm]:
        options["transform"].append(transform)
    if deterministic_time is not None:
        options.update(
            use_greedy=False,
            cpsat_deterministic_time=deterministic_time,
            cpsat_workers=1,
            cpsat_random_seed=0,
            force_zero_gap=True,
        )
    return expand_plan(plan, 16, 32, 10), options


def run(arm, deterministic_time, directory):
    access, options = configure(arm, deterministic_time)
    directory.mkdir(parents=True, exist_ok=True)
    export_path = directory / "ssa.json"
    try:
        tape, stats = build_kernel_with_args(emission_plan=access, output_json=str(export_path), **options)
    except RuntimeError as error:
        exhaustion = re.search(
            r"CP-SAT scheduling failed \(Unknown, deterministic budget, ([0-9.eE+-]+) deterministic time consumed\)",
            str(error),
        )
        if deterministic_time is None or exhaustion is None:
            raise
        result = dict(
            arm=arm,
            deterministic_budget=deterministic_time,
            status="Unknown",
            deterministic_time=float(exhaustion[1]),
            incumbent=None,
        )
        (directory / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result), flush=True)
        return
    kernel = directory / "kernel.json"
    contract = MemoryContract.parse(options["memory_contract"])
    save_kernel_to_json(tape, str(kernel), 10, 256, 16, 123, memory_contract=contract)
    record = json.loads(kernel.read_bytes())
    if MemoryContract.from_record(record) != contract:
        raise ValueError("saved kernel does not declare its build's memory contract")
    ssa = json.loads(export_path.read_bytes())
    typed = check(record, ssa)
    if not typed.ok:
        raise ValueError(format_report(typed))
    effects = report(kernel, layouts="all")
    if not effects["ok"]:
        raise ValueError(effects["violations"])

    def phase_ops(round_number):
        return [
            op
            for op in ssa["ssa_ops"]
            if (source := op.get("source_info"))
            and source.get("round") == round_number
            and source.get("phase") == "tree_access"
        ]

    r7_choices = {op["id"] for op in phase_ops(7) if op["opcode"] == "select_choice"}
    physical_r7 = Counter(op["opcode"] for op in ssa["ops"] if op.get("from_select_choice") in r7_choices)
    engines = Counter(engine for bundle in tape for engine, instructions in bundle.items() for _ in instructions)
    result = dict(
        arm=arm,
        deterministic_budget=deterministic_time,
        cycles=len(tape),
        issue_counts=engines,
        dataflow=typed.ok,
        declared_memory_contract=options["memory_contract"],
        physical=effects["ok"],
        physical_summary=effects["summary"],
        peak=stats["peak_live"],
        n_ops=len(ssa["ssa_ops"]),
        r5=Counter(op["opcode"] for op in phase_ops(5)),
        r7=Counter(op["opcode"] for op in phase_ops(7)),
        r7_choice_shapes=Counter(
            str(op.get("select_fma_vector_ops")) for op in phase_ops(7) if op["opcode"] == "select_choice"
        ),
        r7_physical_select_ops=physical_r7,
        cp_sat={
            key: value
            for key, value in stats.items()
            if key in ("lb_cycles", "lb_scope", "cpsat_status", "cpsat_stop", "cpsat_deterministic_time")
        },
        kernel_sha256=hashlib.sha256(kernel.read_bytes()).hexdigest(),
        tape_sha256=hashlib.sha256(json.dumps(tape, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
    )
    (directory / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=ARMS, required=True)
    parser.add_argument("--deterministic-time", type=float)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run(args.arm, args.deterministic_time, args.output)


if __name__ == "__main__":
    main()
