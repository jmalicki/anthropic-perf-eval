"""Audit the two four-tick service bounds for native shift_10 at H882."""

import argparse
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import runpy

R = runpy.run_path(str(Path(__file__).with_name("k5_repair.py")))
M = R["M"]
from endpoint import WEIGHT, require  # noqa: E402


def charges_and_clocks(issues):
    charge = Counter()
    clocks = defaultdict(list)
    for engine, clock, lit in issues:
        clocks[clock].append((engine, lit))
        if lit is not None:
            charge[lit] += WEIGHT.get(engine, 0)
    return charge, clocks


def binary_constant(encodings):
    if len(encodings) != 2:
        return False
    (flow_engine, flow_guard), (load_engine, load_guard) = sorted(encodings)
    return (
        (flow_engine, load_engine) == ("cumul_flow", "cumul_load")
        and flow_guard is not None
        and load_guard == ~flow_guard
    )


def audit_early_alu(source, groups, symbols, binary):
    original, bounds, ordinary, guarded, issues = source
    names = {var.name: i for i, var in enumerate(original.variables) if var.name}
    bit, next_bit, root = (names[name] for name in ("shift_10", "shift_11", "c1"))
    tasks = [
        (engine, original.variables[clock].name, bounds[clock], lit == bit)
        for engine, clock, lit in issues
        if lit in (bit, ~bit)
    ]
    require(
        list(original.variables[bit].domain) == [0, 1]
        and sorted(tasks)
        == [
            *(("cumul_alu", f"alu_c10_{lane}", 0, True) for lane in range(8)),
            ("cumul_valu", "c10", 0, False),
        ],
        "unexpected release-zero source choice",
    )
    charge, by_clock = charges_and_clocks(issues)
    next_lanes = []
    fixed = {}
    ternary = {names[f"c{site}"]: group for site, group in zip((28, 50, 2167), groups, strict=True)}
    blocked = {}
    require(by_clock[root] == [("cumul_load", None)] and bounds[root] == 0, "unexpected c1 root")
    for engine, clock, lit in issues:
        if engine != "cumul_alu" or bounds[clock] > 1 or lit == bit:
            continue
        if lit is not None and charge[lit] != charge[~lit]:
            continue
        if lit == next_bit:
            next_lanes.append(original.variables[clock].name)
            continue
        require(lit is None and bounds[clock] == 1, "unexpected compulsory tick-zero/one ALU")
        predecessors = {
            before
            for before, lag in ordinary[clock]
            if before < len(original.variables) and lag >= 1 and bounds[before] == 0
        }
        require(root in predecessors and len(predecessors) == 2, "unexpected address ALU prerequisites")
        (constant,) = predecessors - {root}
        clock_one = symbols["thresholds"][clock, 1].index
        for predecessor in predecessors:
            require(
                frozenset((~clock_one, symbols["thresholds"][predecessor, 0].index)) in binary,
                "missing projected address prerequisite",
            )
        encodings = by_clock[constant]
        if constant in ternary:
            require(
                sorted(encodings)
                == sorted(zip(("cumul_load", "cumul_flow", "cumul_alu"), ternary[constant], strict=True)),
                "unexpected ternary clock encodings",
            )
            alu_arm = ternary[constant][2]
            blockers = [
                before
                for before, lag in guarded[constant][alu_arm]
                if before < len(original.variables) and lag >= 1 and bounds[before] >= 0
            ]
            require(blockers, "ternary constant ALU arm must miss tick zero")
            require(
                frozenset((~symbols["thresholds"][constant, 0].index, ~symbols["guards"][alu_arm].index)) in binary,
                "missing projected tick-zero exclusion",
            )
            blocked[original.variables[constant].name] = original.variables[min(blockers)].name
        else:
            require(binary_constant(encodings), "unexpected binary constant issue modes")
        require(constant not in fixed, "address ALUs must charge distinct constants")
        fixed[constant] = clock
    require(sorted(next_lanes) == [f"alu_c11_{lane}" for lane in range(8)], "unexpected c11 scalar alternatives")
    return {
        "source_shift_index": bit,
        "source_shift_name": "shift_10",
        "tick_one_shift_11_lanes": len(next_lanes),
        "tick_one_address_alu_roots": {
            original.variables[clock].name: original.variables[constant].name for constant, clock in fixed.items()
        },
        "tick_zero_alu_arms_blocked_by": blocked,
    }


def implies(edges, start, end):
    pending = [start]
    seen = set(pending)
    while pending:
        before = pending.pop()
        if before == end:
            return True
        for after in edges[before] - seen:
            pending.append(after)
            seen.add(after)
    return False


def audit_early_valu(source, audit, symbols, binary):
    original, bounds, ordinary, _, issues = source
    names = {var.name: i for i, var in enumerate(original.variables) if var.name}
    _, clocks = charges_and_clocks(issues)
    root, chain = names["c1"], {names[f"c{i}"] for i in range(10, 15)}
    vectors = [clock for engine, clock, _ in issues if engine == "cumul_valu" and bounds[clock] <= 3]
    require(
        sorted(bounds[clock] for clock in chain) == [0, 1, 2, 3, 3]
        and chain <= set(vectors)
        and len(vectors) == len(set(vectors)),
        "unexpected startup shift chain",
    )
    edges = defaultdict(set)
    for a, b in binary:
        if a >= 0 > b:
            edges[~b].add(a)
        elif b >= 0 > a:
            edges[~a].add(b)

    def check_lag(clock, gate, latest, lag):
        threshold = symbols["thresholds"]
        require(
            implies(edges, threshold[clock, latest].index, threshold[gate, latest - lag].index),
            "missing projected vector prerequisite",
        )

    n = len(original.variables)
    helpers = {"c875": ("c24", 1), "c2164": ("c2162", 2), "c7132": ("c28", 2)}
    direct = {}
    late = []
    for clock in sorted(set(vectors) - chain):
        name = original.variables[clock].name
        if name in helpers:
            gate, lag = helpers[name]
            check_lag(clock, root, 3, 2)
            require(bounds[clock] == 2, "unexpected helper release")
        elif bounds[clock] > 2:
            check_lag(clock, root, 3, 3)
            late.append(name)
            continue
        else:
            require(bounds[clock] == 1, "unexpected broadcast release")
            (gate_index,) = {
                before for before, lag in ordinary[clock] if before < n and lag >= 1 and bounds[before] == 0
            }
            require(binary_constant(clocks[gate_index]), "unexpected broadcast constant encoding")
            gate = original.variables[gate_index].name
            lag = 1
        check_lag(clock, names[gate], 2, lag)
        check_lag(clock, names[gate], 3, lag)
        require(gate not in direct.values(), "vector issues must charge distinct early gates")
        direct[name] = gate
    require(
        set(helpers) <= direct.keys()
        and len(direct) == 14
        and len(late) == 23
        and clocks[names["c24"]] == [("cumul_load", None)]
        and binary_constant(clocks[names["c2162"]])
        and "c28" in audit["tick_zero_alu_arms_blocked_by"]
        and "c1" not in direct.values(),
        "unexpected startup vector cohort",
    )
    return {"early_vector_gates": direct, "tick_three_vectors_requiring_c1_at_zero": late}


def endpoint_requirements():
    endpoints = {}
    for shifts in (910, 914):
        candidates = []
        for terminal_shifts in range(3):
            # The terminal ancestry relation is S - X = 924 - V4.
            vectors = 924 - shifts + terminal_shifts
            if 0 <= vectors <= 14 and 42 + 8 * vectors >= 131:
                candidates.append((vectors, terminal_shifts))
        ((vectors, terminal_shifts),) = candidates
        (arm,) = [bit for bit in (0, 1) if vectors <= 14 - bit and 34 + 8 * bit + 8 * vectors >= 131]
        drain_vectors = 6177 - shifts + 5 - 875 * 6 - vectors
        require(drain_vectors == 8 - terminal_shifts, "terminal vector count differs from source demand")
        drain_alu_maximum = 64 - 8 * drain_vectors
        endpoints[vectors] = {
            "shifts": shifts,
            "terminal_shifts": terminal_shifts,
            "shift_10": arm,
            "base_total_alu_minimum": 3239 + 8 * shifts - 875 * 12 - drain_alu_maximum,
        }
    return endpoints


def report(raw, witnesses):
    _, optional, _, _, base, source, symbols, terms, groups = R["prepare"](raw)
    binary = {
        frozenset(row.bool_or.literals)
        for row in base.proto.constraints
        if row.has_bool_or() and not row.enforcement_literal and len(set(row.bool_or.literals)) == 2
    }
    audit = audit_early_alu(source, groups, symbols, binary)
    audit.update(audit_early_valu(source, audit, symbols, binary))
    repaired = [json.loads(line) for line in gzip.decompress(witnesses).splitlines()]
    header, rows = repaired[0], repaired[1:]
    require(
        (header.get("source_sha256"), header.get("horizon"), header.get("width")) == (M["SHA"], 882, 4)
        and (header.get("projected_k"), header.get("minimum_compulsory_lanes")) == (5, 131),
        "unexpected witness source or service thresholds",
    )
    expected = set(product((12, 13, 14), product(range(3), repeat=3)))
    require(
        len(rows) == len(expected) and {(r["v4"], tuple(r["modes"])) for r in rows} == expected,
        "missing or duplicated ternary cases",
    )
    base.add(sum(symbols["guards"][i] for i in optional) == 5)
    shift = symbols["guards"][audit["source_shift_index"]].index
    endpoints = endpoint_requirements()
    proto, bounds, _, _, tasks = source
    ternary_alu = {group[2] for group in groups}
    sites = {}
    deadlines = {}
    for engine, clock, guard in tasks:
        if guard in ternary_alu:
            require(engine == "cumul_alu" and guard not in sites, "unexpected ternary ALU issue")
            require(-bounds[len(proto.variables) + clock] < 879, "ternary ALU can enter the drain")
            sites[guard] = proto.variables[clock].name
            deadlines[sites[guard]] = -bounds[len(proto.variables) + clock]
    require(sites.keys() == ternary_alu, "missing source ternary ALU issues")
    core_indices = {symbol.index for symbol in terms["cumul_alu"]}
    early_ternary = {}
    for (task, tick), symbol in symbols["issues"].items():
        engine, _, guard = tasks[task]
        if engine == "cumul_alu" and symbol.index not in core_indices:
            require(guard in ternary_alu, "unexpected noncompulsory ALU issue")
            early_ternary[symbol.index] = (guard, tick)
    patterns = Counter()
    selected_outside = Counter()
    selected_examples = []
    for row in rows:
        values = list(bytes.fromhex(row["assignment_hex"]))
        model = M["case_model"](base, symbols, terms, groups, row["v4"], row["modes"])
        M["check_assignment"](model, values)
        vector_count = row["v4"]
        alu = sum(values[v.index] for v in terms["cumul_alu"])
        shift_value = values[shift]
        require(alu == row["alu"] and alu <= 34 + 8 * shift_value, "unexpected scalar service")
        require(vector_count <= 14 - shift_value, "unexpected vector service")
        alu_modes = {guard for guard in ternary_alu if values[symbols["guards"][guard].index]}
        issued_early = {guard: tick for i, (guard, tick) in early_ternary.items() if values[i]}
        require(issued_early.keys() <= alu_modes, "inactive ternary ALU issued")
        selected_outside.update(sites[guard] for guard in alu_modes - issued_early.keys())
        if vector_count in endpoints:
            endpoint = endpoints[vector_count]
            total_alu = alu + len(issued_early)
            required_total_alu = endpoint["base_total_alu_minimum"] + len(alu_modes)
            eligible = total_alu >= required_total_alu
            if eligible:
                patterns["endpoint_total_alu_requirement", vector_count, shift_value] += 1
            if row["modes"] == [0, 2, 0]:
                selected_examples.append(
                    {
                        "modes": row["modes"],
                        "v4": vector_count,
                        "shift_10": shift_value,
                        "compulsory_alu": alu,
                        "early_ternary_alu": {sites[guard]: tick for guard, tick in issued_early.items()},
                        "total_alu": total_alu,
                        "required_total_alu": required_total_alu,
                        "eligible": eligible,
                    }
                )
        patterns["projection", vector_count, shift_value] += 1
    return {
        "source_sha256": M["SHA"],
        "witnesses_sha256": sha256(witnesses).hexdigest(),
        "horizon": 882,
        "width": 4,
        "minimum_compulsory_lanes": 131,
        "projected_k": 5,
        **audit,
        "endpoint_requirements_by_v4": {str(vectors): endpoint for vectors, endpoint in endpoints.items()},
        "ternary_alu_deadlines": dict(sorted(deadlines.items())),
        "selected_ternary_alu_outside_startup": dict(sorted(selected_outside.items())),
        "endpoint_examples": selected_examples,
        "witness_counts": [
            {"scope": scope, "v4": vector_count, "shift_10": shift_value, "count": count}
            for (scope, vector_count, shift_value), count in sorted(patterns.items())
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("witnesses", type=Path)
    args = parser.parse_args()
    raw = gzip.decompress(args.source.read_bytes())
    print(json.dumps(report(raw, args.witnesses.read_bytes()), indent=2))


if __name__ == "__main__":
    main()
