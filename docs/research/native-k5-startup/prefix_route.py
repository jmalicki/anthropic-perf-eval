#!/usr/bin/env python3
"""Replay a tick-zero LOAD/FLOW swap in W7 and probe it in W8."""

import argparse
import gzip
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from prefix_core import issue_record, solve, study

HERE = Path(__file__).resolve().parent


def key(event):
    return (event["resource"], event["source_clock_index"], event["tick"], event["source_guard_literal"])


def replay_swap():
    archive = (HERE / "w7-witness.json.gz").read_bytes()
    rerouted = (HERE / "w7-route-swap-witness.json.gz").read_bytes()
    original, source, symbols, *_ = study.build(7, True, True)
    metadata = json.loads(gzip.decompress(archive))
    swapped = json.loads(gzip.decompress(rerouted))
    study.require(metadata["source_sha256"] == swapped["source_sha256"] == study.SHA, "unexpected source")
    study.require(swapped["route_origin_sha256"] == sha256(archive).hexdigest(), "unexpected original witness")
    prior = bytes.fromhex(metadata["assignment_hex"])
    study.check_assignment(original, prior)
    values = list(prior)
    proto, bounds, _, _, tasks = source
    clock_count = len(proto.variables)
    early = {}
    for identity in symbols["issues"]:
        if identity[1] == 0:
            event = issue_record(source, identity)
            early[event["resource"], event["clock"]] = event["source_guard_literal"]
    changed = {}
    for resource, clock, active in (
        ("cumul_load", "c28", True),
        ("cumul_flow", "c28", False),
        ("cumul_flow", "c29", True),
    ):
        literal = early[resource, clock]
        changed[max(literal, ~literal)] = int(active == (literal >= 0))
    for guard, value in changed.items():
        values[symbols["guards"][guard].index] = value

    def le(clock, tick):
        if tick < bounds[clock]:
            return False
        if tick >= -bounds[clock_count + clock]:
            return True
        return values[symbols["thresholds"][clock, tick].index]

    for (task, tick), var in symbols["issues"].items():
        _, clock, literal = tasks[task]
        if literal is not None and max(literal, ~literal) in changed:
            present = changed[max(literal, ~literal)] == int(literal >= 0)
            values[var.index] = int(le(clock, tick) and not le(clock, tick - 1) and present)
    study.check_assignment(original, values)
    study.require(bytes(values).hex() == swapped["assignment_hex"], "rerouted witness differs")
    print(
        json.dumps(
            {
                "source_sha256": study.SHA,
                "assignment_sha256": sha256(bytes(values)).hexdigest(),
                "archive_sha256": sha256(rerouted).hexdigest(),
                "changed_values": sum(a != b for a, b in zip(prior, values, strict=True)),
            }
        )
    )


def run(budget, surviving):
    witness = (HERE / "w7-witness.json.gz").read_bytes()
    receipt = [json.loads(line) for line in (HERE / "prefix-branch.jsonl").read_text().splitlines()]
    study.require(receipt[0]["source_sha256"] == study.SHA, "different source for the W8 core")
    study.require(receipt[0]["archive_sha256"] == sha256(witness).hexdigest(), "different witness for the W8 core")
    (core,) = [row["no_good"] for row in receipt if "no_good" in row]
    four = {
        clock: next(row for row in core if row["clock"] == clock and row["tick"] == 4)
        for clock in ("c16", "c26", "c39", "c15")
    }
    support = [row for row in core if row not in four.values()]
    retained = [row for row in support if (row["clock"], row["tick"]) not in (("c28", 0), ("c29", 0))]
    study.require(len(support) == 24 and len(retained) == 22, "different source support")

    model, source, symbols, *_ = study.build(8, True, True)
    events = {var.index: issue_record(source, identity) for identity, var in symbols["issues"].items()}
    index = {key(event): i for i, event in events.items()}
    expected = {("cumul_load", "c28"), ("cumul_flow", "c29")}
    swap = [i for i, row in events.items() if row["tick"] == 0 and (row["resource"], row["clock"]) in expected]
    study.require(len(swap) == 2, "the alternative must use exactly two source resource arms")
    alternate = [*(index[key(row)] for row in retained), *swap]
    vectors = {clock: index[key(event)] for clock, event in four.items()}
    original = [index[key(row)] for row in support]
    others = [vectors[clock] for clock in ("c16", "c39", "c15")]
    if surviving:
        cases = (
            ("swap, retain c26 and release c16", [*alternate, vectors["c26"]], [vectors["c16"]], None),
            ("original route, c26 absent and at most two of the others", original, [vectors["c26"]], (others, 2)),
        )
    else:
        cases = (
            ("swap, retain c26 and c16", [*alternate, vectors["c26"], vectors["c16"]], [], None),
            ("original route, retain only c26 of the four VALUs", [*original, vectors["c26"]], others, None),
        )
    for name, pins, exclusions, cap in cases:
        case = model.clone()
        for i in exclusions:
            case.add(case.get_int_var_from_proto_index(i) == 0)
        if cap is not None:
            variables, upper = cap
            case.add(sum(case.get_int_var_from_proto_index(i) for i in variables) <= upper)
        _, _, values, stats = solve(case, pins, budget)
        row = {
            "width": 8,
            "arm": name,
            "source_sha256": study.SHA,
            "required": [events[i] for i in pins],
            "excluded": [events[i] for i in exclusions],
            **stats,
        }
        if cap is not None:
            row["at_most"] = {"issues": [events[i] for i in variables], "upper": upper}
        if values is not None:
            row["assignment_hex"] = bytes(values).hex()
            row["witness_sha256"] = sha256(bytes(values)).hexdigest()
        print(json.dumps(row), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--replay-swap", action="store_true")
    parser.add_argument("--surviving", action="store_true")
    args = parser.parse_args()
    if not isfinite(args.budget) or args.budget <= 0:
        parser.error("--budget must be finite and positive")
    if args.replay_swap:
        replay_swap()
    else:
        run(args.budget, args.surviving)


if __name__ == "__main__":
    main()
