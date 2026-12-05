"""Cross-complete original clocks and construct a feasible all-alternate calendar."""

import argparse
import json
import re
from pathlib import Path

from compare import implementations, pin, solve
from ortools.sat import cp_model_pb2 as pb


def run(root):
    def read(arm):
        directory = root / f"result-{arm}"
        return (
            (directory / "model.pb").read_bytes(),
            json.loads((directory / "solution.json").read_text()),
        )

    def complete(name, raw, pins, choice, cap, budget):
        model = pb.CpModelProto.FromString(raw)
        objective = model.objective.vars[0]
        model.ClearField("objective")
        model.ClearField("solution_hint")
        for idx, tick in pins.items():
            pin(model, idx, tick)
        for group in implementations(model):
            pin(model, group[choice], 1)
        bound = model.constraints.add().linear
        bound.vars.append(objective)
        bound.coeffs.append(1)
        bound.domain.extend([-(2**63), cap])
        solver, status, values = solve(model, budget)
        report = {
            "name": name,
            "pins": len(pins),
            "choice": choice,
            "cap": cap,
            "status": status,
            "consumed": solver.response_proto.deterministic_time,
            "branches": solver.num_branches,
            "objective": values[objective] if values else None,
        }
        directory = root / name
        directory.mkdir()
        (directory / "report.json").write_text(json.dumps(report, indent=2))
        if values:
            (directory / "model.pb").write_bytes(raw)
            (directory / "solution.json").write_text(json.dumps(values))
        print(json.dumps(report))
        return values

    raw, source_values = read("source")
    offered, offered_values = read("original")
    source, expanded = (pb.CpModelProto.FromString(data) for data in (raw, offered))

    def clocks(model):
        return {
            v.name: i
            for i, v in enumerate(model.variables)
            if re.fullmatch(r"c[0-9]+", v.name)
        }

    a, b = clocks(source), clocks(expanded)
    if len(a) != 1412 or not a.keys() <= b.keys():
        raise ValueError("compiler input does not have the archived shared clocks")
    common = sorted(a, key=a.get)
    for name, model_data, pins in (
        ("raw-date-offered", offered, {b[n]: source_values[a[n]] for n in common}),
        ("offered-date-raw", raw, {a[n]: offered_values[b[n]] for n in common}),
    ):
        complete(name, model_data, pins, 0, 134, 0.5)

    mandatory = set()
    for row in expanded.constraints:
        if row.name not in {
            "cumul_alu",
            "cumul_valu",
            "cumul_load",
            "cumul_store",
            "cumul_flow",
        }:
            continue
        for idx in row.cumulative.intervals:
            event = expanded.constraints[idx]
            start = event.interval.start
            if not event.enforcement_literal:
                if (
                    list(start.coeffs) != [1]
                    or start.offset != 0
                    or len(start.vars) != 1
                ):
                    raise ValueError("unexpected engine clock expression")
                mandatory.add(start.vars[0])
    if len(mandatory) != 1398:
        raise ValueError("unexpected compulsory clock count")
    for factor in (1, 2):
        pins = {idx: factor * offered_values[idx] for idx in sorted(mandatory)}
        if complete(f"forced-scale-{factor}", offered, pins, 1, 134 * factor + 1, 1):
            break


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    run(parser.parse_args().directory)
