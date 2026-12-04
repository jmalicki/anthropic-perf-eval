"""Express a checked FLOW-path certificate on the original minimization objective."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from certificate import CHAINS, DIGEST, STUDY, check_model

MAX = (1 << 63) - 1


def row(proto, name, terms, lower):
    linear = proto.constraints.add(name=name).linear
    for var, coefficient in terms:
        linear.vars.append(var)
        linear.coeffs.append(coefficient)
    linear.domain.extend([lower, MAX])


def augment(raw, *, scalar=False):
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        raise ValueError("expected the archived three-round export")
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    check_model(proto)
    indices = {v.name: i for i, v in enumerate(proto.variables) if v.name}
    makespan = indices["makespan"]
    releases, tails, pair_floors, modes = [], [], [], []
    for first, second, chain in CHAINS:
        pair = [indices[f"select_choice_{op}"] for op in (first, second)]
        modes.extend(pair)
        first_release, second_release = (proto.variables[indices[f"c{op}"]].domain[0] for op in (first, second))
        # The checker validates each downstream edge and the final unit makespan lag.
        second_tail = len(chain) + 1
        first_tail = second_tail + 1
        releases.extend([first_release, second_release])
        tails.extend([first_tail, second_tail])
        pair_floor = first_release + first_tail
        pair_floors.append(pair_floor)
        if not scalar:
            row(
                proto, f"select_pair_tail_{first}_{second}", [(makespan, 1), *((mode, -1) for mode in pair)], pair_floor
            )

    if len(set(modes)) != len(modes):
        raise ValueError("FLOW certificate requires distinct modes and intervals")
    release, tail = min(releases), min(tails)
    if max(pair_floors) < release + tail - 1:
        raise ValueError("a nonnegative relative window length was not proved")
    # At most M - tail - release + 1 unit events fit. Each negative mode
    # selects a distinct original interval on the checked capacity-one resource.
    flow_floor = len(modes) + release + tail - 1
    if scalar:
        # Summing the pair and capacity rows eliminates every mode term.
        row(proto, "summed_select_path_and_flow", [(makespan, len(pair_floors) + 1)], sum(pair_floors) + flow_floor)
    else:
        row(proto, "select_flow_before_drain", [(makespan, 1), *((mode, 1) for mode in modes)], flow_floor)
    return proto


def run():
    from cpsat_lab import compare_models, compare_proof_effort

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=4)
    args = parser.parse_args()
    raw = gzip.decompress((STUDY / "native-model.pb.gz").read_bytes())
    relational, scalar = augment(raw), augment(raw, scalar=True)
    result = {"source_sha256": DIGEST, "seeds": [], "root": {}}
    for name, proto in (("implied", relational), ("summed", scalar)):
        root = compare_models(raw, proto, project="^makespan$", stage="root", deterministic_budget=args.budget)
        result["root"][name] = root.report
    for seed in range(4):
        pair = compare_proof_effort(relational, scalar, deterministic_budget=args.budget, random_seed=seed)
        result["seeds"].append(pair)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    run()
