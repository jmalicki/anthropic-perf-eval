"""Project native terminal vector service across all possible last-store owners."""

import argparse
from collections import defaultdict
import gzip
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import CAPACITY, objective_cap, read_model, require
from exact_terminal_shifts import audit
from joint_flow import hint_values, replay
from launch_vector_loss import construct, coordinates, digest, solver
from optimizer import MAX, linear, new_var
from scripts.research.cpsat_proto_ops import to_solver_model
from startup_compare import unique_variable

HERE = Path(__file__).parent


def all_literals(model, literals, name, hint):
    value = all(hint[max(i, ~i)] == (i >= 0) for i in literals)
    joined = new_var(model, name, 0, 1, value)
    for literal in literals:
        model.constraints.add(name=name).bool_or.literals.extend([~joined, literal])
    model.constraints.add(name=name).bool_or.literals.extend([joined, *(~lit for lit in literals)])
    return joined


def measured_sum(model, name, terms, upper, hint):
    value = sum(coef * hint[i] for i, coef in terms)
    total = new_var(model, name, 0, upper, value)
    linear(model, name + "_definition", [(total, -1), *terms], 0, 0)
    return total


def build(raw):
    # Re-solve the eight launch-mask maxima and reconstruct the native all-horizon proof.
    base, _, launch, shifts, options, _ = construct(raw)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal = unique_variable(source, "makespan")
    choices, _, sizes = audit(source, goal, shifts)
    owners = defaultdict(lambda: defaultdict(list))
    for owner, distance, bit in choices:
        owners[owner][distance].append(bit)
    terminal = [bit for row in owners.values() for bit in row[1]]
    require(
        CAPACITY["cumul_store"] == 2
        and len(owners) == 32
        and all(len(row[1]) == 3 and len(row[2]) == 1 and row[2][0] in row[1] for row in owners.values())
        and sizes == {"cumul_alu": 768, "cumul_valu": 96}
        and len(set(terminal)) == len(terminal) == 96
        and not set(launch).intersection(terminal),
        "unexpected native terminal modes or overlap with launch modes",
    )
    short = [row[2][0] for row in owners.values()]
    control, k, rest = coordinates(base, launch, shifts, options, use_counts=True)
    hint = hint_values(control)
    retained = {}
    for name, group in (("outside_short", short), ("outside_terminal", terminal)):
        retained[name] = measured_sum(control, name, [(rest, 1), *((i, -1) for i in group)], 3813 - len(group), hint)

    events = defaultdict(list)
    for owner, row in sorted(owners.items()):
        (short_bit,) = row[2]
        long_bits = [i for i in row[1] if i != short_bit]
        for name, literals in (
            ("long_pair_vector", [~i for i in long_bits]),
            ("all_scalar", row[1]),
            ("all_vector", [~i for i in row[1]]),
        ):
            events[name].append(all_literals(control, literals, f"{name}_{owner}", hint))
    hint = hint_values(control)
    for name, ids in events.items():
        retained[name] = measured_sum(control, name, [(i, 1) for i in ids], len(owners), hint)
    retained["short_vector"] = new_var(control, "short_vector", 0, len(short), len(short) - sum(hint[i] for i in short))
    linear(
        control,
        "short_vector_definition",
        [(retained["short_vector"], 1), (rest, 1), (retained["outside_short"], -1)],
        len(short),
        len(short),
    )
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(control)
    outside_short, outside_terminal = retained["outside_short"], retained["outside_terminal"]
    # Price the final and penultimate roles separately. The (3,1) price is the
    # existing launch inequality; the five other nondominated prices follow.
    for name, terms, rhs in (
        ("price_0_0", [(outside_terminal, 1)], 6109),
        ("price_1_0", [(outside_short, 1), (retained["long_pair_vector"], 1)], 6171),
        ("price_2_0", [(outside_short, 1)], 6169),
        ("price_1_1", [(outside_terminal, 1), (retained["all_scalar"], 1)], 6137),
        ("price_2_1", [(rest, 1), (retained["all_vector"], 1)], 6199),
    ):
        linear(candidate, name, [(goal, 6), (k, -1), *terms], rhs, MAX)
    require(not replay(candidate, hint_values(candidate))["violations"], "extended native 883 hint fails replay")
    return control, candidate, {"makespan": goal, "shifts": shifts, "optional": k, "outside_launch": rest, **retained}


def probe(model, variables, zero_slack):
    query = cp_model_pb2.CpModelProto()
    query.CopyFrom(model)
    objective_cap(query, 882)
    if zero_slack:
        for name, value in (("shifts", 905), ("optional", 0)):
            linear(query, "probe_" + name, [(variables[name], 1)], value, value)
    query.ClearField("objective")
    query.ClearField("solution_hint")
    s = solver(4)
    s.parameters.keep_all_feasible_solutions_in_presolve = True
    s.parameters.fill_tightened_domains_in_response = True
    s.parameters.stop_after_root_propagation = True
    status = s.solve(to_solver_model(query))
    r = s.response_proto
    require(
        status != cp_model.MODEL_INVALID and len(r.tightened_variables) == len(query.variables), "missing root domains"
    )
    return dict(
        query_sha256=digest(query),
        status=s.status_name(status),
        budget=4,
        deterministic_time=r.deterministic_time,
        branches=r.num_branches,
        domains={name: list(r.tightened_variables[i].domain) for name, i in variables.items()},
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--export", type=Path, help="write the augmented unrestricted optimization model as a gzip protobuf")
    args = p.parse_args()
    control, candidate, variables = build(read_model(HERE / "native-control.pb.gz"))
    if args.export is not None:
        with args.export.open("xb") as f:
            f.write(gzip.compress(candidate.SerializeToString(deterministic=True), mtime=0))
    results = {}
    for zero_slack in (False, True):
        for arm, model in (("control", control), ("candidate", candidate)):
            label = f"{arm}_{'s905k0' if zero_slack else 'free'}"
            results[label] = probe(model, variables, zero_slack)
            print(label, results[label], flush=True)
    receipt = {
        "ortools": ortools.__version__,
        "workers": 1,
        "seed": 0,
        "linearization_level": 2,
        "control_sha256": digest(control),
        "candidate_sha256": digest(candidate),
        "probes": results,
    }
    with args.output.open("x") as f:
        json.dump(receipt, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
