"""Count placed tree-access operations on a supplied native SSA receipt."""

from argparse import ArgumentParser
from collections import Counter
import json
from pathlib import Path


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    args = parser.parse_args()
    rows = json.loads(args.ssa.read_bytes())["ssa_ops"]
    for depth in range(3, 10):
        counts = Counter(
            op["opcode"]
            for op in rows
            if op["source_info"]["round"] == depth and op["source_info"]["phase"] == "tree_access" and op["cycle"] >= 0
        )
        print(depth, dict(sorted(counts.items())))
