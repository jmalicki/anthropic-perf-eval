"""Which memory regions a saved kernel changes, and which memory contracts it satisfies.

    uv run python -m scripts.memory_contract_report --kernel kernel.json [--contract SPEC]
        [--layouts all|frozen7|local8] [--enforce] [--json]

Runs the kernel on each layout of the contract and two seeds (solver/memory_contract), checks the
outputs against the reference, and prints per region the words changed at exit and ever written,
the presets the kernel satisfies (frame-preserving, graded) and whether the contract it was built
under (the file's ``memory_contract``; legacy files: frame-preserving) holds. Informational by
default; ``--enforce`` exits 1 when that contract does not hold. Works on any instruction tape,
including public donor kernels (``--layouts frozen7``: they assume the 7-word header).
"""
from __future__ import annotations

import argparse
import dataclasses
import gzip
import json
import sys
from pathlib import Path

from solver.memory_contract import MemoryContract, format_effects, run_and_check
from solver.memory_contract.benchmark import observe_indices, shape


def load(path: Path):
    raw = path.read_bytes()
    data = json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)
    record = data if isinstance(data, dict) else {}
    instrs = data["instrs"] if isinstance(data, dict) else data
    return [{e: [tuple(op) for op in ops] for e, ops in b.items()} for b in instrs], record


def report(path: Path, spec=None, layouts=None) -> dict:
    instrs, record = load(path)
    contract = MemoryContract.parse(spec) if spec is not None else MemoryContract.from_record(record)
    if layouts is not None:
        contract = dataclasses.replace(
            contract, layouts=contract.instance.layouts if layouts == "all" else tuple(layouts.split("+")))
    # This benchmark's output contract: the index array is compared unless the file says values-only.
    contract = observe_indices(contract, bool(record.get("values_only", True)))
    result = run_and_check(instrs, contract, shape=shape(record.get("forest_height", 10),
                                                         record.get("batch_size", 256), record.get("rounds", 16)))
    result["summary"] = format_effects(result)
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kernel", type=Path, required=True)
    ap.add_argument("--contract", default=None, help="contract to check (default: the file's own, legacy frame-preserving)")
    ap.add_argument("--layouts", default=None, help="all, or layouts joined by + (frozen7, local8)")
    ap.add_argument("--enforce", action="store_true", help="exit 1 when the contract does not hold")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    result = report(args.kernel, args.contract, args.layouts)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        label = ", ".join(result["satisfies"]) or "no preset (outputs wrong or a layout faulted)"
        print(f"memory contract {result['contract']}: {'holds' if result['ok'] else 'DOES NOT HOLD'}")
        print(f"  regions: {result['summary']}")
        print(f"  satisfies: {label}")
        for problem in result["violations"]:
            print(f"  !! {problem}")
    return 1 if args.enforce and not result["ok"] else 0


if __name__ == "__main__":
    sys.exit(main())
