"""Certify the 48-word timing optimum with switch-free issue-window proofs."""

import argparse
from collections import Counter
from hashlib import sha256
from itertools import product
import json
from pathlib import Path

from enumerate_timing import representatives
from scripts.kernel_lift import asap, check_schedule, condense, heights
from scripts.research.fixed_instruction_control import check_identity
from scripts.research.retiming_endpoint_proof import prune_endpoints, verify_endpoint_proof
from solve import Layout, Lower, replay
from timing import CLASSES, joint_model


def verify_upper(reference):
    proof = json.loads(Path(__file__).with_name("timing-receipt.json").read_text())
    candidate = proof["enumerated_horizons"]["34"]["families"]["rank"]["searched"][0]
    code = reference.read_bytes()
    if sha256(code).hexdigest() != candidate["tape_sha256"]:
        raise ValueError("expected the recorded 34-cycle rank tape")
    tape = json.loads(code)
    layout = Layout(**candidate["layout"])
    lower = Lower()
    graph = lower.lower(layout)
    check_identity(lower.code, tape)
    times = {(e, tuple(op)): t for t, bundle in enumerate(tape) for e, slots in bundle.items() for op in slots}
    dates = [times[engine, tuple(slots[0])] for bundle in lower.code for engine, slots in bundle.items()]
    if len(times) != graph.n or check_schedule(graph, dates):
        raise ValueError("candidate calendar has an invalid fixed-graph issue")
    return {"sha256": candidate["tape_sha256"], "physical": replay(layout, tape)}


def prove():
    result = {"horizon_excluded": 33, "families": {}}
    for shape in ("rank", "anchor"):
        placements, layouts = representatives(shape)
        cases = []
        for ordinal, layout in enumerate(layouts):
            graph = Lower().lower(layout)
            groups = condense(graph)
            proof = []
            _, _, stats = prune_endpoints(
                graph, asap(graph, groups), [33 - t for t in heights(graph, groups)], proof=proof
            )
            verify_endpoint_proof(graph, 33, proof, stats["conflict"])
            witnesses = Counter(step[3] for step in proof)
            cases.append({"signature": ordinal, "stats": stats, "witnesses": dict(witnesses)})
        result["families"][shape] = {"placements": placements, "checked": len(layouts), "cases": cases}
    other = {}
    for first, second in product(CLASSES, repeat=2):
        if (first, second) in (("rank", "rank"), ("anchor", "rank")):
            continue
        if "carry" in (first, second):
            row = joint_model(48, (first, second), 33)[-1]
            assert row["bound"] >= 34
        else:
            live = 42 + 2 * (first == "anchor") + 4 * (second == "anchor")
            assert live > 44
            row = {"live_words": live, "usable_words": 44}
        other[f"{first}-{second}"] = row
    return result | {"other_families": other, "cp_deterministic_time": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upper-tape", type=Path)
    args = parser.parse_args()
    result = prove()
    if args.upper_tape is not None:
        result["upper"] = verify_upper(args.upper_tape)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
