"""Regenerate the same banked source with each of the existing CSE policies."""

from collections import Counter
from hashlib import sha256
from pathlib import Path
import argparse
import json

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.memory_contract_report import report
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check

PAIRS = (
    ("v32713_s", "v116_s"),
    ("v32750_s", "v118_s"),
    ("v124_s", "v32824_s"),
    ("v32787_s", "v121_s"),
    ("v32915_s", "v127_s"),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir()
    plan = json.loads(Path("docs/studies/stage1-graded-888-plan.json").read_bytes())
    base = plan["build_options"]
    forms = {f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])}
    rows = []
    for mode in ("original", "late-pure-cse", "address-cse"):
        out = args.output / mode
        out.mkdir()
        transform = base["transform"] + ([] if mode == "original" else [mode])
        options = base | {
            "rounds": 16,
            "batch_size": 256,
            "forest_height": 10,
            "address_forms": forms,
            "transform": transform,
        }
        tape, stats = build_kernel_with_args(
            emission_plan=expand_plan(plan, 16, 32, 10), output_json=str(out / "ssa.json"), **options
        )
        save_kernel_to_json(tape, out / "kernel.json", 10, 256, 16, 123, memory_contract="graded")
        kernel = json.loads((out / "kernel.json").read_bytes())
        schedule = json.loads((out / "ssa.json").read_bytes())
        proof = check(kernel, schedule)
        assert proof.ok, proof.findings[:5]
        replay = report(out / "kernel.json", layouts="all")
        assert replay["ok"], replay["violations"]
        ports = Counter(engine for bundle in tape for engine, slots in bundle.items() for _ in slots)
        defs = {op["dest"]: op for op in schedule["ssa_ops"] if op["dest"] is not None}
        rows.append(
            {
                "mode": mode,
                "cycles": stats["cycles"],
                "instruction_sha256": sha256(json.dumps(kernel["instrs"], separators=(",", ":")).encode()).hexdigest(),
                "arithmetic": ports["alu"] + 8 * ports["valu"],
                "ports": ports,
                "peak": stats["peak_live"],
                "transform_sites": stats["transform_sites"],
                "replay_series": [[x["layout"], x["seed"]] for x in replay["samples"]],
                "paid_alias_definitions": [
                    [{"vreg": reg, "pc": defs[reg]["cycle"]} for reg in pair if reg in defs] for pair in PAIRS
                ],
            }
        )
    assert rows[0]["instruction_sha256"] == plan["incumbent"]["instr_sha256"]
    receipt = args.output / "receipt.json"
    receipt.write_text(json.dumps(rows, indent=2) + "\n")
    print(f"wrote {receipt}")


if __name__ == "__main__":
    main()
