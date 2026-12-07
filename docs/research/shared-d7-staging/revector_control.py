"""Replay the granted 13-octet control using a compact physical assignment."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

import sparse_splats
from revector_prefix import ARMS, META, analyze, require
from scripts.research.constant_issue_repair import checked_ops
from scripts.research.retiming_revectorization import verified_octets


def compact(value):
    return json.dumps(value, separators=(",", ":")).encode()


def replay():
    data = json.loads(Path(__file__).with_name("revector-control-receipt.json").read_bytes())
    tape, dates = sparse_splats.compose(sparse_splats.s.oracle, 32, 0)
    require(sha256(compact(tape)).hexdigest() == data["source_sha256"] == ARMS[32][0], "unexpected source tape")
    ops, grants, physical, _, _, _ = analyze(tape, dates)
    times = [op.cycle for op in (*ops, *grants)]
    octets = data["selected"]
    optional = {i for octet in octets for i in octet}
    moved = set()
    for i, tick in data["moved"]:
        require(0 <= i < len(ops) and i not in moved and 0 <= tick < len(tape), "invalid issue move")
        require(ops[i].engine == "valu" or i in optional, "a fixed source issue moved")
        require(0 < abs(tick - times[i]) <= data["radius"], "issue move leaves its local window")
        times[i] = tick
        moved.add(i)
    require(all(times[i] + lag <= times[j] for (i, j), lag in physical.items()), "scratch precedence violated")
    chosen = verified_octets(ops, times[: len(ops)], octets)
    require(len(chosen) == 13, "unexpected number of selected octets")
    retired = {i for group in chosen.values() for i in group[1:]}
    result = [{} for _ in tape]
    for op in ops:
        if op.index not in retired:
            engine = "valu" if op.index in chosen else op.engine
            result[times[op.index]].setdefault(engine, []).append(op.slot)
    counts = Counter(op.engine for op in checked_ops(dict(META, instrs=result)))
    require(counts == data["engine_counts"], "control issue counts changed")
    require(sha256(compact(result)).hexdigest() == data["control_sha256"], "control digest changed")
    reference, reference_dates = sparse_splats.s.build(sparse_splats.s.executable, 32, 0)
    symbolic = sparse_splats.verify_conditional_memory(result, dates, reference, reference_dates, META)
    sampled = sparse_splats.s.samples(result, dates, True)
    return result, {
        "cycles": len(result),
        "fused_octets": len(chosen),
        "engine_counts": dict(counts),
        "control_sha256": data["control_sha256"],
        "symbolic_memory": symbolic,
        "seed_replays": sampled,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", type=Path, help="save the conditional tape to a new file")
    args = parser.parse_args()
    tape, receipt = replay()
    if args.write:
        with args.write.open("xb") as handle:
            handle.write(compact(tape))
    print(json.dumps(receipt, indent=2))
