"""Expose the terminal store placements of an endpoint-certified CP-SAT model."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2 as pb

from scripts.research.cpsat_endpoint_certificate import (
    VEC_LANES,
    certificate,
    counted_work,
    differences,
    inventory,
    terminal_chains,
)

_MIN, _MAX = -(1 << 63), (1 << 63) - 1


def add_linear(model, name, variables, coefficients, lo, hi, *, guard=None):
    row = model.constraints.add(name=name)
    if guard is not None:
        row.enforcement_literal.append(guard)
    row.linear.vars.extend(variables)
    row.linear.coeffs.extend(coefficients)
    row.linear.domain.extend((lo, hi))


def add_terminal_placement(model, makespan, chains, store_capacity, proof):
    """Add exact threshold bits and consequences of the certified producer links."""
    latest, suffix = [], []
    hinted = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))

    def at_least(store, distance):
        index = len(model.variables)
        model.variables.add(name=f"terminal_store_{store}_within_{distance}", domain=[0, 1])
        add_linear(model, f"terminal_in_{index}", [store, makespan], [1, -1], -distance, _MAX, guard=index)
        add_linear(model, f"terminal_out_{index}", [store, makespan], [1, -1], _MIN, -distance - 1, guard=-1 - index)
        if store in hinted and makespan in hinted:
            model.solution_hint.vars.append(index)
            model.solution_hint.values.append(int(hinted[store] >= hinted[makespan] - distance))
        return index

    for chain in chains:
        final = at_least(chain.store, 1)
        near = at_least(chain.store, 2)
        latest.append(final)
        suffix.append(near)
        model.constraints.add(name=f"terminal_suffix_nesting_{chain.store}").bool_or.literals.extend((-1 - final, near))
        add_linear(
            model,
            f"terminal_completion_final_{chain.store}",
            [chain.completion, makespan],
            [1, -1],
            _MIN,
            -3,
            guard=-1 - final,
        )
        add_linear(
            model,
            f"terminal_completion_suffix_{chain.store}",
            [chain.completion, makespan],
            [1, -1],
            _MIN,
            -4,
            guard=-1 - near,
        )
        for parent in chain.parent_completions:
            add_linear(
                model,
                f"terminal_parent_not_final_{parent}",
                [parent, makespan],
                [1, -1],
                _MIN,
                -4,
                guard=-1 - final,
            )

    n = len(chains)
    add_linear(model, "terminal_last_store_capacity", latest, [1] * n, 0, store_capacity)
    add_linear(model, "terminal_penultimate_store_capacity", suffix + latest, [1] * n + [-1] * n, 0, store_capacity)
    capacity = proof["interior_capacity"]
    startup_loss = capacity - proof["startup_cycle_cap"]
    # Cycles 1..H-4 contribute at most C(H-4)-startup_loss.
    # Every store in the suffix admits up to one vector at H-3 or H-2.
    # A final store additionally admits up to max(1, parent count) vectors at H-3.
    add_linear(
        model,
        "terminal_store_linked_issue_capacity",
        [makespan, *suffix, *latest],
        [capacity, *([VEC_LANES] * n), *(VEC_LANES * max(1, len(c.parent_completions)) for c in chains)],
        proof["mandatory_work"] + 4 * capacity + startup_loss,
        _MAX,
    )
    return latest, suffix


def prioritize_placement(model, latest, suffix):
    """Prefer assigning the last tick's occupants, then the penultimate tick's."""
    original_strategy = pb.CpModelProto()
    original_strategy.search_strategy.extend(model.search_strategy)
    del model.search_strategy[:]
    for group in (latest, suffix):
        strategy = model.search_strategy.add()
        strategy.variable_selection_strategy = pb.DecisionStrategyProto.CHOOSE_FIRST
        strategy.domain_reduction_strategy = pb.DecisionStrategyProto.SELECT_MAX_VALUE
        for index in group:
            strategy.exprs.add(vars=[index], coeffs=[1])
    model.search_strategy.extend(original_strategy.search_strategy)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--sha256", required=True, help="expected SHA-256 of the native input model")
    parser.add_argument("--startup", type=int, default=41)
    parser.add_argument("--cutoff", type=int, default=883)
    args = parser.parse_args()
    data = args.model.read_bytes()
    proof = certificate(data, startup=args.startup, rlimit=10_000_000, expected_sha=args.sha256)
    model = pb.CpModelProto.FromString(data)
    resources = inventory(model)
    names = {v.name: i for i, v in enumerate(model.variables)}
    makespan = names["makespan"]
    rows, lag = differences(model, makespan)
    chains = terminal_chains(model, resources, names, makespan, rows, counted_work(model, resources, names, lag))
    if args.cutoff < proof["makespan_floor"]:
        parser.error("choose a cutoff at or above the certified floor")
    model.ClearField("solution_hint")
    add_linear(model, "matched_endpoint_makespan", [makespan], [1], proof["makespan_floor"], args.cutoff)
    args.output_dir.mkdir(parents=True, exist_ok=True)

    def write(name):
        binary = model.SerializeToString()
        with (args.output_dir / f"{name}.pb").open("xb") as file:
            file.write(binary)
        return {
            "sha256": hashlib.sha256(binary).hexdigest(),
            "variables": len(model.variables),
            "rows": len(model.constraints),
        }

    control = write("control")
    latest, suffix = add_terminal_placement(model, makespan, chains, resources["store"][0], proof)
    propagated = write("placement")
    prioritize_placement(model, latest, suffix)
    ordered = write("ordered")
    print(
        json.dumps(
            {
                "certificate": proof,
                "cutoff": args.cutoff,
                "control": control,
                "placement": propagated,
                "ordered": ordered,
            }
        )
    )


if __name__ == "__main__":
    main()
