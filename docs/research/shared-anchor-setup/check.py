"""Compare two full tapes whose packet layout and written footprint match."""

import argparse
import json
from pathlib import Path

from scripts.research.constant_issue_repair import verify_reference


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("shared", type=Path)
    args = parser.parse_args()

    def tape(path):
        return dict(forest_height=10, batch_size=256, rounds=16, instrs=json.loads(path.read_text()))

    verify_reference(tape(args.shared), tape(args.original))
    print("All written memory matched on both header layouts.")


if __name__ == "__main__":
    main()
