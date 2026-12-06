"""Compile the ordinary plan with Index and Tree packet origins and validate both ABIs."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.memory_contract_report import report
from solver.memory_contract import MemoryContract
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check

from carry_trace import replay_carries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir()
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_bytes())
    forms = {f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])}
    common = plan["build_options"] | dict(memory_contract="graded", address_forms=forms)
    results = {}
    for label, tree in (("ordinary", False), ("tree", True)):
        records = [dict(record) for record in common["packet_records"]]
        if tree:
            records[-1].update(offset=0, lease_values=False, tree_resident=119)
        options = common | dict(packet_records=records)
        schedule = args.output / f"{label}.ssa.json"
        tape, stats = build_kernel_with_args(
            emission_plan=expand_plan(plan, 16, 32, 10),
            forest_height=10,
            batch_size=256,
            output_json=str(schedule),
            verbose=False,
            **options,
        )
        kernel = args.output / f"{label}.kernel.json"
        contract = MemoryContract.parse(options["memory_contract"])
        save_kernel_to_json(tape, str(kernel), 10, 256, 16, 123, memory_contract=contract)
        record = json.loads(kernel.read_bytes())
        if MemoryContract.from_record(record) != contract:
            raise ValueError("saved kernel does not declare its build's memory contract")
        schedule_data = json.loads(schedule.read_bytes())
        proven = check(record, schedule_data)
        if not proven.ok:
            raise ValueError(proven.findings[:5])
        graded = report(kernel, layouts="all")
        if not graded["ok"]:
            raise ValueError(graded["violations"])
        results[label] = dict(
            cycles=len(tape),
            tape_sha256=sha256(json.dumps(tape, separators=(",", ":"), sort_keys=True).encode()).hexdigest(),
            ports=Counter(engine for bundle in tape for engine, ops in bundle.items() for _ in ops),
            peak_scratch=stats["peak_live"],
            declared_memory_contract=options["memory_contract"],
            address_replays=replay_carries(tape, schedule_data, tree=tree),
            graded=graded["summary"],
            frame_preserving=report(kernel, spec="frame-preserving", layouts="all")["ok"],
        )
    (args.output / "receipt.json").write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps(results))


if __name__ == "__main__":
    main()
