"""Optimistic aggregate port test for the emitted choice graph after the verified padding removal."""

import argparse
from collections import Counter
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("physical", type=Path)
    parser.add_argument("receipt", type=Path)
    args = parser.parse_args()
    graph = json.loads(args.physical.read_bytes())
    report = json.loads(args.receipt.read_bytes())
    ops = [op for op in graph["ssa_ops"] if op.get("cycle", -1) >= 0]
    counts = Counter(op["engine"] for op in ops)
    constants = [op for op in ops if op["opcode"] == "const_choice"]
    selections = [op for op in ops if op["opcode"] == "select_choice"]
    alu_constants = sum(any(e["enc"] == "alu" for e in op["const_encodings"]) for op in constants)
    fixed_loads = counts["load"] - len(constants)
    fixed_flow = counts["flow"] - len(selections)
    fixed_arithmetic = 8 * counts["valu"] + counts["alu"] - report["proof"]["retired"]
    if fixed_arithmetic != report["arithmetic"]:
        raise ValueError("this pricing fixture requires the reproduced arithmetic count")
    # Grant every select a free shared arm difference and every eligible scalar a one-issue ALU form.
    # Ignore timing, register pressure, and how the 60 arithmetic lanes split across engines.
    for horizon in range(1, len(ops) + 1):
        if fixed_loads > 2 * horizon or fixed_flow > horizon or counts["store"] > 2 * horizon:
            continue
        for shifted_selects in range(len(selections) + 1):
            remaining_flow = horizon - fixed_flow - (len(selections) - shifted_selects)
            if remaining_flow < 0:
                continue
            shifted_constants = max(0, len(constants) - (2 * horizon - fixed_loads) - remaining_flow)
            if shifted_constants > alu_constants:
                continue
            if fixed_arithmetic + 8 * shifted_selects + shifted_constants <= 60 * horizon:
                print(f"first optimistic issue-feasible horizon {horizon}")
                return
    raise ValueError("no horizon satisfies the issue counts")


if __name__ == "__main__":
    main()
