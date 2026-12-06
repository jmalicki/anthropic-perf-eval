"""Build the full graded signed-relative R5 and descending pitch-four R7 layout."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.memory_contract_report import report
from solver.emission_plan import expand_plan
from solver.memory_contract import MemoryContract
from verification.kernel_dataflow import check


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--full-bias-groups", type=int, choices=(0, 32), default=32)
    args = parser.parse_args()
    args.output.mkdir()
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_bytes())
    forms = {f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])}
    opts = plan["build_options"] | {"address_forms": forms}
    opts.update(json.loads(Path(__file__).with_name("full-options.json").read_bytes()))
    opts["packet_address_full_bias_sites"] = [[9, group] for group in range(args.full_bias_groups)]
    ssa = args.output / "ssa.json"
    tape, stats = build_kernel_with_args(
        emission_plan=expand_plan(plan, 16, 32, 10), output_json=str(ssa), verbose=False, **opts
    )
    kernel = args.output / "kernel.json"
    contract = MemoryContract.parse(opts["memory_contract"])
    save_kernel_to_json(tape, str(kernel), 10, 256, 16, 123, values_only=True, memory_contract=contract)
    record = json.loads(kernel.read_bytes())
    if MemoryContract.from_record(record) != contract:
        raise ValueError("saved tape contract mismatch")
    schedule = json.loads(ssa.read_bytes())
    proof = check(record, schedule)
    replay = report(kernel, layouts="all")
    if not (proof.ok and replay["ok"]):
        raise ValueError((proof.findings[:3], replay["violations"]))
    by_id = {op["id"]: op for op in schedule["ssa_ops"]}
    addresses = {}
    for op in schedule["ssa_ops"]:
        site = op.get("source_info") or {}
        if op["opcode"] != "vload" or site.get("phase") != "tree_access" or site.get("round") not in (7, 9):
            continue
        (parent,) = op["dep_ids"]
        key = site["round"], site["group"]
        if addresses.setdefault(key, by_id[parent]) != by_id[parent]:
            raise ValueError(f"multiple native address producers for {key}")
    if len(addresses) != 64:
        raise ValueError("missing R7 or R9 address producer")
    if args.full_bias_groups:
        for group in range(32):
            pointer = addresses[7, group]["dest"]
            sub = addresses[9, group]
            source = sub["srcs"][1]["VReg"]
            if sub["opcode"] != "-" or pointer != f"v{source['id']}_{source['width'][0]}":
                raise ValueError(f"group {group} lost the exact R7-to-R9 subtraction")
    slots = Counter(engine for bundle in tape for engine, ops in bundle.items() for _ in ops)
    result = dict(
        cycles=len(tape),
        tape_sha256=sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(),
        full_bias_groups=args.full_bias_groups,
        slots=slots,
        arithmetic=slots["alu"] + 8 * slots["valu"],
        peak_scratch=stats["peak_live"],
        graded=replay["summary"],
    )
    (args.output / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
