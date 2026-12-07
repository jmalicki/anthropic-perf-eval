"""Complete a physical direct-XOR calendar in a matching native packed-XOR group model."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re

from scripts.research.cpsat_proto_ops import domain_contains, index_ops, load_model, select_fma_literals, solve


def match_operations(model, packed, direct):
    positions, _ = index_ops(model)
    omitted = {int(v.name.rsplit("_", 1)[1]) for v in model.variables if v.name.startswith("alt_present_")}
    producers = {packed[i]["id"] for i in omitted}
    if len(producers) != 16:
        raise ValueError("expected one complete pair of XOR packs")
    (inline,) = [
        i for i, op in enumerate(packed) if op["opcode"] == "select_choice" and producers <= set(op["dep_ids"])
    ]
    (output,) = [i for i, op in enumerate(direct) if op.get("dest") == packed[inline]["dest"] and op["opcode"] == "^"]
    raw = [i for i, op in enumerate(direct) if op["id"] in direct[output]["dep_ids"] and op["opcode"] == "select"]
    if len(raw) != 8:
        raise ValueError("expected eight selected child fields")

    def bucket(ops, skip):
        groups = defaultdict(list)
        for i, op in enumerate(ops):
            if i not in skip:
                key = (json.dumps(op.get("region"), sort_keys=True), op["opcode"], op["engine"])
                groups[key].append(i)
        return groups

    left = bucket(packed, omitted | {inline})
    right = bucket(direct, set(raw) | {output})
    if left.keys() != right.keys() or any(len(v) != len(right[k]) for k, v in left.items()):
        raise ValueError("source operations do not align")
    matched = {i: j for k, items in left.items() for i, j in zip(items, right[k], strict=True)}
    matched.update({len(packed) + k: value for k, value in enumerate([*raw, output])})
    if len(matched) != len(direct) or any(i not in positions for i in matched):
        raise ValueError("unmapped active operation")
    return matched, omitted


def complete(model, packed, tape):
    ops, names = index_ops(model)
    selected = select_fma_literals(model)
    match, omitted = match_operations(model, packed, tape["ssa_ops"])
    addresses = {int(re.search(r"id: (\d+)", k)[1]): v for k, v in tape["vreg_to_addr"].items()}
    written = defaultdict(set)
    for op in tape["ops"]:
        written[op["cycle"], op["engine"]].update(op.get("writes", []))
    split = {int(k): v for k, v in tape["shifted_alu_cycles"].items()}
    hint = {}
    for i, j in match.items():
        op = tape["ssa_ops"][j]
        tick = op["cycle"]
        clocks = ops[i]
        hint[clocks.c] = tick
        dest = op.get("dest")
        base = addresses.get(int(re.search(r"\d+", dest)[0])) if dest else None
        if clocks.shift is not None:
            lanes = split.get(op["id"])
            shifted = lanes is not None or (
                base is not None and all(base + k in written[tick, "alu"] for k in range(8))
            )
            hint[clocks.shift] = int(shifted)
            hint.update(zip(clocks.lanes, lanes or [tick] * len(clocks.lanes), strict=True))
        if i in selected:
            fma = int(base not in written[tick, "flow"])
            literal = selected[i]
            hint[literal if literal >= 0 else ~literal] = fma if literal >= 0 else 1 - fma
            if (finish := names.get(f"fma_cycle_{i}")) is not None:
                hint[finish] = tick + 1
    for k in range(3):
        hint[names[f"alt_0_{k}"]] = int(k == 1)
    for i in omitted:
        hint[names[f"alt_present_{i}"]] = 0
    hint[names["makespan"]] = tape["total_cycles"]
    if any(not domain_contains(model, var, value) for var, value in hint.items()):
        raise ValueError("transferred coordinate outside source domain")
    model.ClearField("solution_hint")
    model.solution_hint.vars.extend(hint)
    model.solution_hint.values.extend(hint.values())
    status, objective, _, response, _ = solve(
        model, dtime=2, params={"fix_variables_to_their_hinted_value": True, "random_seed": 0}
    )
    if status not in {"FEASIBLE", "OPTIMAL"} or objective != tape["total_cycles"]:
        raise ValueError(f"could not complete donor calendar: {status}")
    return list(response.solution), dict(
        active=len(match), fixed=len(hint), cycles=objective, dtime=response.deterministic_time
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("model", "packed_ssa", "direct_ssa", "output"):
        parser.add_argument(field, type=Path)
    args = parser.parse_args()
    solution, receipt = complete(
        load_model(str(args.model)),
        json.loads(args.packed_ssa.read_bytes())["ssa_ops"],
        json.loads(args.direct_ssa.read_bytes()),
    )
    args.output.write_text(json.dumps(solution, separators=(",", ":")))
    print(json.dumps(receipt, indent=2))
