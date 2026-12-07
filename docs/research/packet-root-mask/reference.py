"""Check the actual first and wrap root inputs of the pinned public 861."""

import argparse
from collections import Counter
import json
from pathlib import Path

from scripts.research.d5_d9_reload_frontier import ENCODING, Donor


def measure(path, seed):
    donor = Donor(path, 861, seed)
    result = {}
    for rnd, mask in ((0, 0), (11, ENCODING)):
        node_sources = Counter()
        issues = set()
        for item in range(256):
            issue = donor.heads[rnd, item]
            operands = donor.operands[issue]
            assert donor.op(issue)[0] == "^"
            node = donor.reference[rnd, item, "node_val"]
            incoming = donor.reference[rnd, item, "val"]
            assert sorted(v for _, _, v in operands) == sorted((node ^ mask, incoming ^ mask))
            (producer,) = [src for _, src, value in operands if value == node ^ mask]
            node_sources[donor.op(producer)[0]] += 1
            issues.add(producer[:3])
        result[rnd] = {"mask": mask, "root_producers_by_lane": node_sources, "root_issue_count": len(issues)}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = {seed: measure(args.tape, seed) for seed in (123, 9241)}
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
