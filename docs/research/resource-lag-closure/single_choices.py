"""Propose windows from two endpoint cases and certify their prices one choice at a time."""

import argparse
from dataclasses import asdict
import gzip
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2 as pb

from cpsat_lab import ResourceLagStep, price_unit_window, replay_resource_lags
from native_input import HERE, SOURCE, choices
from study import add_side, verified_hint


def propose(raw):
    from discover import discover

    model = pb.CpModelProto.FromString(raw)
    masks = (0, (1 << len(choices(model))) - 1)
    examples = [discover(model, mask)["steps"] for mask in masks]
    windows = set()
    for steps in examples:
        before, after, resource, _, release, tail = steps[-1]
        windows.add((before, after, resource, release, tail))
    return {
        "source_sha256": sha256(raw).hexdigest(),
        "seed_masks": masks,
        "inner": sorted({tuple(step) for steps in examples for step in steps[:-1]}),
        "windows": sorted(windows),
    }


def check(raw, proposal):
    if proposal["source_sha256"] != sha256(raw).hexdigest():
        raise ValueError("window proposal belongs to a different source")
    steps = [ResourceLagStep(*s) for s in proposal["inner"]]
    # Every proposed intermediate must hold with all choices open.
    replay_resource_lags(raw, steps=steps)
    model = pb.CpModelProto.FromString(raw)
    for step in steps:
        add_side(model, [(step.target, 1), (step.source, -1)], step.minimum_lag)
    rows = [
        i
        for i, r in enumerate(model.constraints)
        if r.name.startswith("alt_one_") and r.HasField("exactly_one") and not r.enforcement_literal
    ]
    return [
        price_unit_window(model, before=a, after=b, resource_row=resource, release=r, tail=t, exactly_one=rows)
        for a, b, resource, r, t in proposal["windows"]
    ]


def crosscheck(raw, prices, cases):
    """Compare two independently derived descriptions of the same case floors."""
    model = pb.CpModelProto.FromString(raw)
    (end,) = model.objective.vars
    pairs = choices(model)
    if cases["source_sha256"] != sha256(raw).hexdigest() or any(len(p) != 2 for p in pairs):
        raise ValueError("expected the same binary-choice archive")
    for price in prices:
        if (price.source, price.target) != (-1, end):
            raise ValueError("expected a makespan price")
        if [tuple(lit for lit, _ in group) for group in price.groups] != pairs:
            raise ValueError("unexpected implementation groups")
    if [r["mask"] for r in cases["cases"]] != list(range(1 << len(pairs))):
        raise ValueError("incomplete case table")
    for case in cases["cases"]:
        bounds = []
        for price in prices:
            charged = set(price.common_jobs)
            for i, group in enumerate(price.groups):
                _, extra = group[(case["mask"] >> i) & 1]
                if charged.intersection(extra):
                    raise ValueError("multiple charges for the same interval")
                charged.update(extra)
            bounds.append(price.release + price.tail + (len(charged) - 1) // price.capacity)
        if max(bounds) != cases["final_steps"][case["final"]][3]:
            raise ValueError(f"price disagrees with the exhaustive proof for mask {case['mask']}")


def priced_model(raw, prices):
    model = pb.CpModelProto.FromString(raw)
    for price in prices:
        terms, lower = price.linear_bound()
        add_side(model, terms, lower)
    return model


def export_model(path, model):
    data = model.SerializeToString(deterministic=True)
    with path.open("xb") as handle:
        handle.write(data)


def check_benchmark_model(raw, prices):
    model = priced_model(raw, prices)
    assignment = verified_hint(raw)
    model.ClearField("solution_hint")
    model.solution_hint.vars.extend(range(len(assignment)))
    model.solution_hint.values.extend(assignment)
    digest = sha256(model.SerializeToString(deterministic=True)).hexdigest()
    benchmark = json.loads((HERE / "benchmark.json").read_bytes())
    if {r["model_sha256"] for r in benchmark["results"] if r["formulation"] == "price"} != {digest}:
        raise ValueError("direct window prices differ from the paired solver models")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--discover", action="store_true", help="regenerate both endpoint proposals")
    p.add_argument("--crosscheck", action="store_true", help="also compare with the exhaustive study")
    p.add_argument(
        "--export-model", type=Path, help="write the open source model with just its certified price rows added"
    )
    args = p.parse_args()
    if args.discover and (args.crosscheck or args.export_model):
        p.error("--discover only produces proposals; run again to certify and export them")
    raw = gzip.decompress(SOURCE.read_bytes())
    if args.discover:
        output = propose(raw)
    else:
        prices = check(raw, json.loads((HERE / "single-proof.json").read_bytes()))
        if args.crosscheck:
            crosscheck(raw, prices, json.loads((HERE / "proof.json").read_bytes()))
            check_benchmark_model(raw, prices)
        if args.export_model:
            export_model(args.export_model, priced_model(raw, prices))
        output = [asdict(price) for price in prices]
    print(json.dumps(output, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
