"""Count charged issue movement and verify the paired-load readout."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from scripts.inspect_schedule import Schedule, slot_effects
from scripts.research.scratch_reuse_distance import trace
from solver.joint_packet_portfolio import cost


def census(kernel, source):
    code = kernel["instrs"]
    schedule = Schedule(source)
    by_slot = {}
    for i, row in enumerate(schedule.lowered):
        name, *args = row["slot"]
        by_slot[row["cycle"], row["engine"], (name, *map(int, args))] = schedule.ssa.get(schedule.owner[i][0])
    issues, _, _, _, raw = trace(code)
    assert len(by_slot) == len(issues)
    owners = [by_slot[issue.tick, issue.engine, tuple(issue.slot)] for issue in issues]
    reads = iter(raw)
    operands = [[next(reads) for _ in slot_effects(issue.engine, issue.slot)[1]] for issue in issues]
    assert next(reads, None) is None
    demanded = defaultdict(set)
    for users in operands:
        for words in users:
            for producer, lane in words:
                demanded[producer].add(lane)

    issue_counts, signatures = defaultdict(Counter), defaultdict(Counter)
    readout = defaultdict(set)
    for ref, (issue, op) in enumerate(zip(issues, owners, strict=True)):
        owner = op or {}
        rnd = (owner.get("source_info") or {}).get("round")
        issue_counts[rnd][issue.engine] += 1
        signatures[rnd][f"{issue.engine}:{issue.slot[0]}"] += 1
        if owner.get("opcode") != "demanded_packet_select":
            continue
        assert issue.engine == "flow" and issue.slot[0] == "vselect"
        _, left, right = operands[ref]
        assert len(left) == len(right) == 8
        for lane in sorted(demanded[ref]):
            a, b = left[lane], right[lane]
            if a[0] != b[0] or abs(a[1] - b[1]) != 1 or a[0] is None or a[0] < 0:
                continue
            producer = owners[a[0]] or {}
            if issues[a[0]].slot[0] == "vload" and (producer.get("region") or {}).get("round") == rnd - 1:
                readout[rnd].add(a[0])
    return {
        "sha256": sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest(),
        "total": cost(sum(issue_counts.values(), Counter())),
        "rounds": {"setup" if rnd is None else str(rnd): cost(issues) for rnd, issues in issue_counts.items()},
        "paired_reads": {str(rnd): len(refs) for rnd, refs in readout.items()},
        "setup_and_6_through_9_opcodes": {
            "setup" if rnd is None else str(rnd): counts
            for rnd, counts in signatures.items()
            if rnd is None or 6 <= rnd <= 9
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("ssa", type=Path)
    args = parser.parse_args()
    print(json.dumps(census(*(json.loads(path.read_bytes()) for path in (args.kernel, args.ssa))), indent=2))
