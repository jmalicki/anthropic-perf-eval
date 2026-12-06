"""Compare cold schedules and certified makespan bounds on an identical open model."""

import argparse
from dataclasses import asdict
import gzip
from hashlib import sha256
import json
from pathlib import Path

import ortools
from cpsat_lab import discover_resource_lags, resource_lag_bound

from ancestor_packet import MODES, program, replay
from study import DTIME, DUAL16_SHA, require, solve, source_check, source_sites, wire


def certify(fixture, mode, model, choice, dates, resources, end, *, joins):
    """Find release bounds at multi-input joins, then propagate to the terminal."""
    guards = [choice[mode].index]
    anchors = [
        (-1, dates[i].index)
        for i, op in enumerate(fixture.ops)
        if joins and len(op.preds) >= 4 and op.mode in (mode, None)
    ]
    anchors.append((-1, end.index))
    rows = {row.index: engine for engine, row in resources.items()}
    source_bound, _ = resource_lag_bound(model, before=-1, after=end.index, guards=guards)
    found = discover_resource_lags(model, guards=guards, anchor_pairs=anchors, resource_rows=rows)
    floor, checked = resource_lag_bound(model, before=-1, after=end.index, guards=guards, steps=found.steps)
    return {
        "dependency_bound": source_bound,
        "floor": floor,
        "anchors": len(anchors),
        "passes": found.passes,
        "resource_checks": found.resource_checks,
        "converged": found.converged,
        "witnesses": [
            {**asdict(w.step), "engine": rows[w.step.resource_row], "capacity": w.capacity, "interval_rows": w.jobs}
            for w in checked
        ],
    }


def compare(source):
    sites = source_sites(source)
    _, cut = source_check(source, sites)
    fixture, observers = program()
    proof = {}

    def strengthen(model, choice, dates, resources, end, *, strategy="intermediate_joins"):
        # Both certificates must replay on exactly the original open model.
        for mode in MODES:
            proof[mode] = {
                kind: certify(fixture, mode, model, choice, dates, resources, end, joins=joins)
                for kind, joins in (("endpoint_only", False), ("intermediate_joins", True))
            }
        if strategy == "common_floor":
            model.add(end >= min(row["intermediate_joins"]["floor"] for row in proof.values()))
        else:
            for mode in MODES:
                model.add(end >= proof[mode][strategy]["floor"]).only_enforce_if(choice[mode])

    def run(mode, **options):
        row, tape = solve(fixture, mode, MODES, **options)
        if tape is not None:
            selected = row["selected"]
            row["replays"] = replay(fixture, tape, selected, cut, observers[selected])
        return row

    cold = run(None)
    fixed = run("address", budget=DTIME / 2)
    require("objective" in fixed, "first partition produced no incumbent")
    threshold = fixed["objective"]
    restricted = run("ancestor", budget=DTIME - fixed["consumed_dtime"], improve_on=threshold)
    from functools import partial

    endpoint = run(None, strengthen=partial(strengthen, strategy="endpoint_only"))
    common = run(None, strengthen=partial(strengthen, strategy="common_floor"))
    priced = run(None, strengthen=strengthen)
    return {
        "fixture": "one eight-lane R5-R10 group with two complete implementations",
        "source_sha256": DUAL16_SHA,
        "ortools": ortools.__version__,
        "workers": 1,
        "random_seed": 0,
        "cold_open": cold,
        "split": {
            "address": fixed,
            "ancestor_strictly_below": threshold,
            "ancestor": restricted,
            "consumed_dtime": fixed["consumed_dtime"] + restricted["consumed_dtime"],
        },
        "proof": proof,
        "endpoint_only_open": endpoint,
        "common_floor_open": common,
        "strengthened_open": priced,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    data = args.source.read_bytes()
    parsed = json.loads(gzip.decompress(data) if data.startswith(b"\x1f\x8b") else data)
    source = parsed["instrs"] if isinstance(parsed, dict) else parsed
    require(sha256(wire(source)).hexdigest() == DUAL16_SHA, "unexpected ordered source")
    print(json.dumps(compare(source), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
