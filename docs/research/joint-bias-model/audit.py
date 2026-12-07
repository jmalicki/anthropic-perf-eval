"""Audit the exact bias-work differences in the two exported native models."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2


def read_arm(directory):
    raw = (directory / "model.pb").read_bytes()
    receipt = json.loads((directory / "receipt.json").read_bytes())
    if sha256(raw).hexdigest() != receipt["model_sha256"]:
        raise ValueError("native model does not match its replay receipt")
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    return proto, receipt


def alternatives(proto):
    names = [v.name for v in proto.variables]
    groups = {}
    for row in proto.constraints:
        if row.name.startswith("alt_one_"):
            group = int(row.name.rsplit("_", 1)[1])
            if group in groups:
                raise ValueError("repeated native group")
            indices = row.exactly_one.literals
            if (
                row.WhichOneof("constraint") != "exactly_one"
                or not indices
                or any(not 0 <= lit < len(names) for lit in indices)
            ):
                raise ValueError("invalid alternative group row")
            literals = tuple(names[lit] for lit in indices)
            if literals != tuple(f"alt_{group}_{i}" for i in range(len(literals))):
                raise ValueError("unrecognized native alternative literals")
            groups[group] = literals
    if list(groups) != list(range(len(groups))):
        raise ValueError("native alternative groups must be consecutive and ordered")
    return groups


def dependencies(proto):
    names = [v.name for v in proto.variables]
    forces, upper = defaultdict(list), {}
    for row in proto.constraints:
        if row.name.startswith("alt_needed_"):
            i, reader = map(int, row.name.rsplit("_", 2)[1:])
            negative, positive = row.bool_or.literals
            if row.enforcement_literal or negative >= 0 or names[positive] != f"alt_present_{i}":
                raise ValueError("unrecognized optional producer implication")
            forces[names[-negative - 1]].append((i, reader))
        elif row.name.startswith("alt_unneeded_"):
            i = int(row.name.rsplit("_", 1)[1])
            coefficients = {names[v]: coeff for v, coeff in zip(row.linear.vars, row.linear.coeffs)}
            if row.enforcement_literal or row.linear.domain[-1] != 0 or coefficients.pop(f"alt_present_{i}") != 1:
                raise ValueError("unrecognized optional producer support row")
            if any(coefficient != -1 for coefficient in coefficients.values()):
                raise ValueError("unexpected coefficient on a producer reader")
            upper[i] = set(coefficients)
    return forces, upper


def audit(compact_dir, expanded_dir):
    compact, original = read_arm(compact_dir)
    expanded, offered = read_arm(expanded_dir)
    if original["tape_sha256"] != offered["tape_sha256"]:
        raise ValueError("this census requires the same checked original tape on both arms")
    old_count = len(alternatives(compact))
    extra = {g: lits for g, lits in alternatives(expanded).items() if g >= old_count}
    forces, upper = dependencies(expanded)
    ops = json.loads((expanded_dir / "schedule.json").read_bytes())["ssa_ops"]

    def reg(src):
        v = src["VReg"]
        return f"v{v['id']}_{v['width'][0]}"

    counts = Counter()
    groups_by_round = defaultdict(set)
    for g, (before, after) in extra.items():
        bias_edges = [
            (i, j)
            for i, j in forces[before]
            if i < len(ops)
            and j < len(ops)
            and ops[i]["opcode"] == "vselect"
            and ops[j]["opcode"] == "multiply_add"
            and ops[i]["dest"] == reg(ops[j]["srcs"][2])
            and upper[i] == {before}
        ]
        ((bias, predecessor),) = bias_edges
        if ops[bias]["engine"] != "flow" or ops[predecessor]["engine"] != "valu":
            raise ValueError("unexpected engine assignment in the bias cone")
        round_no = ops[predecessor]["region"]["round"]
        counts[round_no] += 1
        groups_by_round[round_no].add(after)
    _, original_support = dependencies(compact)
    stage = {i: lits for i, lits in upper.items() if i not in original_support and i >= len(ops)}
    setup = {}
    for i, readers in stage.items():
        matching = [round_no for round_no, literals in groups_by_round.items() if readers == literals]
        (round_no,) = matching
        setup.setdefault(round_no, []).append(i)
    if sum(map(len, setup.values())) != dict(offered["transform_sites"])["packet-full-bias-setup"]:
        raise ValueError("shared setup count differs from the native receipt")
    return {"groups": counts, "shared_optional_setup": setup, "retired_bias_vselect_per_new_arm": 1}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compact", type=Path)
    parser.add_argument("expanded", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.compact, args.expanded), sort_keys=True))
