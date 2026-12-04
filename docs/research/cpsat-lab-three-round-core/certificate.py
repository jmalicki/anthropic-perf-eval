"""Check the four-pair FLOW overload directly against the native model proto."""

import gzip
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

DIGEST = "fcbf5951f3ed721bade7d1a87326ff0f8c95ccbf9fefdb123a0da33dbd24ba34"
STUDY = Path(__file__).resolve().parents[1] / "cpsat-lab-three-round"
# The 12 edges after each third clock reach its final makespan-controlled operation.
CHAINS = [
    (234, 236, [237, 262, 266, 271, 272, 282, 287, 288, 298, 302, 303, 310, 315]),
    (242, 244, [245, 263, 267, 274, 275, 283, 290, 291, 299, 304, 305, 311, 317]),
    (250, 252, [253, 264, 268, 277, 278, 284, 293, 294, 300, 306, 307, 312, 319]),
    (258, 260, [261, 265, 269, 280, 281, 285, 296, 297, 301, 308, 309, 313, 321]),
]
MAX = (1 << 63) - 1


def check_model(proto):
    """Verify every premise of the analytic capacity argument; reject mismatches."""

    def require(condition, message):
        if not condition:
            raise ValueError(message)

    needed = {"makespan"}
    for first, second, chain in CHAINS:
        needed.update(f"c{i}" for i in (first, second, *chain))
        needed.update(
            (
                f"select_choice_{first}",
                f"select_choice_{second}",
                f"select_fma_extra_{first}_{second}",
                f"select_fma_extra_{second}_{chain[0]}",
            )
        )
    optional = {f"completion_c{i}" for _, _, chain in CHAINS for i in chain[:-1]}
    names = {}
    for i, var in enumerate(proto.variables):
        if var.name in needed or var.name in optional:
            require(var.name not in names, f"duplicate variable name {var.name}")
            names[var.name] = i
    require(needed <= names.keys(), "missing required variable")
    rows = {}
    for i, row in enumerate(proto.constraints):
        if row.name:
            rows[row.name] = i if row.name not in rows else None
    checked = set()

    def linear(name, terms, lower, upper=MAX):
        require(name in rows, f"missing {name}")
        i = rows[name]
        require(i is not None, f"duplicate constraint name {name}")
        c = proto.constraints[i]
        require(c.HasField("linear") and not c.enforcement_literal, f"expected unconditional linear row {name}")
        t = c.linear
        require(len(t.vars) == len(terms), f"incorrect term count in {name}")
        actual = {proto.variables[v].name: coeff for v, coeff in zip(t.vars, t.coeffs, strict=True)}
        require(actual == terms and list(t.domain) == [lower, upper], f"incorrect row {name}")
        checked.add(i)

    def interval(flow, clock, choice):
        matches = []
        for idx, demand in zip(flow.intervals, flow.demands, strict=True):
            c = proto.constraints[idx]
            if not c.HasField("interval") or list(c.interval.start.vars) != [names[clock]]:
                continue
            x = c.interval
            if (
                list(c.enforcement_literal) == [~names[choice]]
                and list(x.start.coeffs) == [1]
                and x.start.offset == 0
                and not x.size.vars
                and not x.size.coeffs
                and x.size.offset == 1
                and list(x.end.vars) == [names[clock]]
                and list(x.end.coeffs) == [1]
                and x.end.offset == 1
                and not demand.vars
                and not demand.coeffs
                and demand.offset == 1
            ):
                matches.append(idx)
        require(len(matches) == 1, f"missing unique FLOW interval for {clock}")
        checked.add(matches[0])

    require("cumul_flow" in rows, "missing flow cumulative")
    require(rows["cumul_flow"] is not None, "duplicate flow cumulative")
    flow_row = proto.constraints[rows["cumul_flow"]]
    require(flow_row.HasField("cumulative") and not flow_row.enforcement_literal, "invalid flow cumulative")
    flow = flow_row.cumulative
    require(
        not flow.capacity.vars and not flow.capacity.coeffs and flow.capacity.offset == 1, "FLOW capacity is not one"
    )
    checked.add(rows["cumul_flow"])
    obj = proto.objective
    require(
        len(obj.vars) == 1
        and list(obj.coeffs) == [1]
        and obj.scaling_factor == 1
        and obj.offset == 0
        and obj.vars[0] == names["makespan"],
        "expected positive makespan objective",
    )
    for first, second, chain in CHAINS:
        require(len(chain) == 13, "expected twelve downstream edges")
        first_name, second_name = f"c{first}", f"c{second}"
        require(proto.variables[names[first_name]].domain[0] >= 37, f"{first_name} can issue before 37")
        require(proto.variables[names[second_name]].domain[0] >= 38, f"{second_name} can issue before 38")
        for op, nxt in [(first, second), (second, chain[0])]:
            choice = f"select_choice_{op}"
            extra = f"select_fma_extra_{op}_{nxt}"
            require(list(proto.variables[names[choice]].domain) == [0, 1], f"{choice} is not Boolean")
            linear(extra, {extra: 1, choice: -1}, 0, 0)
            linear(f"select_prec_{nxt}_dep_{op}_opt", {f"c{nxt}": 1, f"c{op}": -1, extra: -1}, 1)
        interval(flow, first_name, f"select_choice_{first}")
        interval(flow, second_name, f"select_choice_{second}")
        for source, dest in zip(chain[:-1], chain[1:], strict=True):
            name = f"prec_raw_{dest}_{source}"
            if name in rows:
                linear(name, {f"c{dest}": 1, f"c{source}": -1}, 1)
            else:
                linear(f"completion_ge_start_{source}", {f"completion_c{source}": 1, f"c{source}": -1}, 0)
                linear(f"consumer_after_completion_{dest}_{source}", {f"c{dest}": 1, f"completion_c{source}": -1}, 1)
        linear(f"makespan_ge_c_{chain[-1]}", {"makespan": 1, f"c{chain[-1]}": -1}, 1)
    return {
        "pairs": len(CHAINS),
        "flow_window": [37, 39],
        "flow_slots": 3,
        "minimum_flow_issues": 4,
        "checked_original_rows": len(checked),
        "first_tail": "M >= first_start + 15 + first_mode + second_mode",
        "second_tail": "M >= second_start + 14 + second_mode",
        "unconditional_pair_bound": "M - first_mode - second_mode >= 52",
        "unconditional_capacity_bound": "M + sum(eight_modes) >= 58",
    }


def main():
    raw = gzip.decompress((STUDY / "native-model.pb.gz").read_bytes())
    digest = hashlib.sha256(raw).hexdigest()
    if digest != DIGEST:
        raise ValueError(f"unexpected source model sha256 {digest}")
    result = check_model(cp_model_pb2.CpModelProto.FromString(raw))
    print(json.dumps({"source_sha256": digest, "cutoff": 53, **result}, indent=2))


if __name__ == "__main__":
    main()
