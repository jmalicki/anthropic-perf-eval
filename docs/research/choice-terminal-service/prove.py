"""Recover an implementation-dependent terminal service bound from a native CP-SAT export."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from ortools.sat import cp_model_pb2 as pb

from scripts.research.choice_window_inventory import inventory
from scripts.research.cpsat_endpoint_certificate import (
    VEC_LANES,
    W,
    Work,
    differences,
    inventory as engine_inventory,
    require,
    terminal_caps,
)

MAX_INT = (1 << 63) - 1
CLOCK = re.compile(r"(?:c\d+|completion_c\d+|alu_c\d+_\d+|fma_cycle_\d+|cse_sub_cycle_\d+|max_cycle|makespan)")


def coordinates(model):
    names = {}
    for i, variable in enumerate(model.variables):
        name = variable.name
        if CLOCK.fullmatch(name) or name.startswith(("shift_", "alt_")):
            require(name not in names, f"ambiguous native variable {name!r}")
            names[name] = i
    require("makespan" in names, "missing makespan clock")
    end = names["makespan"]
    obj = model.objective
    require(
        model.HasField("objective")
        and not model.HasField("floating_point_objective")
        and list(obj.vars) == [end]
        and list(obj.coeffs) == [1]
        and obj.scaling_factor == 1
        and obj.offset == 0,
        "expected a single unscaled integer makespan objective",
    )
    return names, end


def recover(model, *, count_verified_subset=False):
    names, end = coordinates(model)
    require(model.variables[end].domain[0] >= 4, "terminal cycles could precede the counted window")
    resources = engine_inventory(model)
    indices = {
        i: W[row.name.removeprefix("cumul_")]
        for i, row in enumerate(model.constraints)
        if row.name in ("cumul_alu", "cumul_valu")
    }
    shifts = {i: int(name[6:]) for name, i in names.items() if re.fullmatch(r"shift_\d+", name)}
    choices = [i for i, row in enumerate(model.constraints) if row.HasField("exactly_one")]
    require(
        all(re.fullmatch(r"alt_one_\d+", model.constraints[i].name) for i in choices),
        "unsupported native exactly-one row",
    )
    bands = inventory(
        model,
        end=end,
        resources=indices,
        exactly_one=choices,
        binary_groups=tuple(shifts),
        clocks=[i for name, i in names.items() if CLOCK.fullmatch(name)],
    )
    outer, previous, core = (bands[t] for t in (2, 3, 4))
    require(
        core.release == outer.release == 1 and (outer.tail, previous.tail, core.tail) == (2, 3, 4),
        "unexpected terminal window geometry",
    )
    require(outer.capacity == previous.capacity == core.capacity > 0, "inconsistent arithmetic capacity")
    if not count_verified_subset:
        require(
            outer.prices == previous.prices == core.prices
            and outer.choice_minimum == previous.choice_minimum == core.choice_minimum,
            "a priced implementation may issue in the terminal band",
        )
    late = []
    for shift, op in shifts.items():
        # The core already charges its unconditional minimum on this switch.
        # Add a whole terminal group only if that minimum was zero.
        if core.binary_minimum[shift] or outer.binary_minimum[shift] != VEC_LANES:
            continue
        band = previous if previous.binary_minimum[shift] == VEC_LANES else outer
        vector, *lanes = (names[f"c{op}"], *(names[f"alu_c{op}_{k}"] for k in range(VEC_LANES)))
        scalar_uses = sorted((i.clock, i.weight) for i in band.members[shift])
        vector_uses = [(i.clock, i.weight) for i in band.members[~shift]]
        require(vector_uses == [(vector, VEC_LANES)], "unsupported terminal vector issues")
        require(scalar_uses == sorted((lane, 1) for lane in lanes), "unsupported terminal lane issues")
        late.append(Work((vector, *lanes), VEC_LANES, band.tail, op, shift))

    rows, _ = differences(model, end)
    terminals, parents, last, penultimate = terminal_caps(model, resources, names, end, rows, late, core.capacity)
    require(terminals + parents == len(late), "terminal chains do not cover every late group")
    # A late group's core minimum is zero, so its separately charged work
    # does not overlap the core minimum. Conditional prices below likewise
    # charge only work already proved inside the core.
    work = core.common + sum(job.weight for job in late)
    uncharged = outer.common - work
    require(uncharged >= 0, "duplicate common charge in the terminal band")
    if not count_verified_subset:
        require(uncharged == 0, "unclassified common arithmetic in the terminal band")
    # Among charged intervals, only the separately counted late groups can
    # consume the last two ticks. Other intervals can use those slots without
    # contributing to the demand in this inequality.
    unavailable = 2 * core.capacity - last - penultimate
    rhs = work + (outer.release + outer.tail - 1) * core.capacity + unavailable
    require(0 <= unavailable <= 2 * core.capacity and rhs <= MAX_INT, "invalid weighted arithmetic bound")
    floor = (rhs + core.capacity - 1) // core.capacity
    proof = {
        "core": core.common,
        "terminals": terminals,
        "parents": parents,
        "counted_work": work,
        "last_capacity": last,
        "penultimate_capacity": penultimate,
        "capacity": core.capacity,
        "rhs": rhs,
        "floor": floor,
        "choice_costs": {model.variables[i].name: price for i, price in core.prices.items()},
    }
    if count_verified_subset:
        proof["uncharged_common_work"] = uncharged
    return proof


def strengthened_proto(model, proof, *, floor_only=False):
    """Produce a private export using just the checked endpoint implication."""
    names, end = coordinates(model)
    checked = pb.CpModelProto()
    checked.CopyFrom(model)
    if floor_only:
        rows = [row for row in checked.constraints if row.name == "makespan_ge_projected_headtail"]
        require(len(rows) == 1, "expected one native projected head/tail row")
        (row,) = rows
        expr = row.linear
        require(
            row.HasField("linear")
            and not row.enforcement_literal
            and list(expr.vars) == [end]
            and list(expr.coeffs) == [1]
            and len(expr.domain) == 2
            and expr.domain[-1] == MAX_INT,
            "unsupported native projected head/tail row",
        )
        expr.domain[0] = max(expr.domain[0], proof["floor"])
    else:
        require(
            all(row.name != "verified_choice_terminal_service" for row in checked.constraints),
            "terminal service row already present",
        )
        cut = checked.constraints.add(name="verified_choice_terminal_service").linear
        cut.vars.append(end)
        cut.coeffs.append(proof["capacity"])
        cut.domain.extend([proof["rhs"], MAX_INT])
        for name, price in proof["choice_costs"].items():
            cut.vars.append(names[name])
            cut.coeffs.append(-price)
    return checked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--export", type=Path, help="new protobuf path for the verified row")
    parser.add_argument("--floor-only", action="store_true", help="use only the rounded common floor when exporting")
    parser.add_argument(
        "--count-verified-subset",
        action="store_true",
        help="leave arithmetic with an unproved terminal service limit uncharged",
    )
    args = parser.parse_args()
    raw = args.source.read_bytes()
    model = pb.CpModelProto.FromString(raw)
    proof = recover(model, count_verified_subset=args.count_verified_subset)
    if args.export:
        checked = strengthened_proto(model, proof, floor_only=args.floor_only)
        with args.export.open("xb") as output:
            output.write(checked.SerializeToString())
    print(json.dumps({"source_sha256": sha256(raw).hexdigest(), **proof}, indent=2))


if __name__ == "__main__":
    main()
