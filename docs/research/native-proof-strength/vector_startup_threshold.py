"""Decide whether the all-mode H882 width-seven projection admits 32 total VALUs."""

import argparse
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
import json
from pathlib import Path

from google.protobuf import text_format
import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_lags import add_choice_lags, strengthened_middle_issues
from endpoint import WEIGHT, objective_cap, read_model, require, tighten
from prefix import CAPACITY, project, task_list
from prefix_idle import calendar, check_assignment
from startup_choices import encoding_rows

HORIZON = 882
WIDTH = 7
CEILINGS = {4: 14, 5: 20, 6: 26}
THRESHOLD = 32
ARCHIVED = Path(__file__).with_name("vector-startup-bounds.jsonl")
OPTIONAL_CERTIFICATE = Path(__file__).with_name("startup-choice-cut.json")
VECTOR_SERVICE = Path(__file__).with_name("vector-service.json")


def prior_bounds(digest):
    raw = ARCHIVED.read_bytes()
    rows = [json.loads(line) for line in raw.splitlines()]
    certified = {}
    for row in rows:
        width = row["width"]
        if width not in CEILINGS:
            continue
        require(
            width not in certified
            and row["source_sha256"] == digest
            and row["horizon"] == HORIZON
            and row["status"] == "OPTIMAL"
            and row["bound"] == row["objective"] == CEILINGS[width],
            "archived ceiling differs",
        )
        certified[width] = {
            "width": width,
            "upper": row["bound"],
            "deterministic_time": row["deterministic_time"],
        }
    require(certified.keys() == CEILINGS.keys(), "missing archived ceiling")
    return certified, sha256(raw).hexdigest()


def source_shift_indices(source):
    rows = [row for row in source.constraints if row.name == "total_shifted_ops_definition"]
    require(
        len(rows) == 1 and rows[0].HasField("linear") and not rows[0].enforcement_literal,
        "expected unconditional native shift definition",
    )
    row = rows[0].linear
    terms = dict(zip(row.vars, row.coeffs, strict=True))
    counts = [i for i, var in enumerate(source.variables) if var.name == "total_shifted_ops"]
    require(
        len(counts) == 1 and terms.pop(counts[0], None) == -1 and list(row.domain) == [0, 0],
        "unexpected native shift total equation",
    )
    require(
        len(terms) == 3816
        and len(row.vars) == 3817
        and all(
            k == 1 and source.variables[i].name.startswith("shift_") and list(source.variables[i].domain) == [0, 1]
            for i, k in terms.items()
        ),
        "unexpected original shift literals",
    )
    return sorted(terms)


def threshold_model(raw, shift_class=False):
    digest = sha256(raw).hexdigest()
    certified, archive_sha = prior_bounds(digest)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    booleans = {i for i, var in enumerate(source.variables) if list(var.domain) == [0, 1]}
    lags = add_choice_lags(source, booleans)
    objective_cap(source, HORIZON)
    _, _, bounds, ordinary, guarded, _ = tighten(source)
    tasks = task_list(source)
    source_parts = source, bounds, ordinary, guarded, tasks
    symbols = {}
    model = project(*source_parts, WIDTH, {}, artifacts=symbols)
    encoding = encoding_rows(source, model, symbols["guards"])
    charges = Counter()
    for engine, _, lit in tasks:
        if lit is not None:
            charges[lit] += WEIGHT.get(engine, 0)
    core, noncore = defaultdict(list), defaultdict(list)
    compulsory_alu = []
    for (index, tick), issue in symbols["issues"].items():
        engine, _, lit = tasks[index]
        if engine == "cumul_valu":
            bins = core if lit is None or charges[lit] == charges[~lit] else noncore
            bins[tick].append((issue, lit))
        elif engine == "cumul_alu" and (lit is None or charges[lit] == charges[~lit]):
            compulsory_alu.append(issue)

    _, bounded, _ = strengthened_middle_issues(raw, HORIZON)
    optional = [
        issue
        for issue in bounded
        if issue.resource == "cumul_valu" and issue.guard is not None and charges[issue.guard] != charges[~issue.guard]
    ]
    optional_guards = sorted({issue.guard for issue in optional})
    require(
        len(optional_guards) == len(optional) == 323 and all(i >= 0 for i in optional_guards),
        "expected 323 distinct positive optional guards",
    )
    require(set(optional_guards) <= symbols["guards"].keys(), "projection omits a source optional mode")
    require(all(issue.release >= 4 for issue in optional), "uncertified optional vector in first four ticks")
    earliest = {issue.guard: issue.release for issue in optional}
    for tick, issues in noncore.items():
        for event, lit in issues:
            if tick < earliest[lit]:
                model.add(event == 0)
    total = {tick: core[tick] + noncore[tick] for tick in range(WIDTH)}
    cap = CAPACITY["cumul_valu"]
    require(CEILINGS[4] + (WIDTH - 4) * cap == THRESHOLD, "threshold does not imply exact saturation")
    model.clear_objective()
    for width, upper in CEILINGS.items():
        model.add(sum(x for tick in range(width) for x, _ in core[tick]) <= upper)
    model.add(sum(x for tick in range(WIDTH) for x, _ in total[tick]) >= THRESHOLD)
    model.add(sum(x for tick in range(4) for x, _ in core[tick]) == CEILINGS[4])
    for tick in range(4, WIDTH):
        model.add(sum(x for x, _ in total[tick]) == cap)
    optional_raw = OPTIONAL_CERTIFICATE.read_bytes()
    optional_certificate = json.loads(optional_raw)
    require(
        optional_certificate["source_sha256"] == digest
        and optional_certificate["horizon"] == HORIZON
        and optional_certificate["optional_count_upper"] == 5
        and optional_certificate["charged_literals"] == len(optional_guards),
        "unexpected H882 optional mode certificate",
    )
    class_facts = {}
    if shift_class:
        service_raw = VECTOR_SERVICE.read_bytes()
        service = json.loads(service_raw)
        require(
            service["source_sha256"] == digest and service["credit_upper"] == 64, "unexpected vector service evidence"
        )
        workload = optional_certificate["core_lanes"]
        base_shifts = 905
        middle_ticks = HORIZON - WIDTH - 3
        middle_vector_slots = middle_ticks * CAPACITY["cumul_valu"]
        exact_drain_vectors = (
            service["core_vector_issues_before_shifts"] - base_shifts - THRESHOLD - middle_vector_slots
        )
        require(
            exact_drain_vectors == 8 and exact_drain_vectors * WEIGHT["cumul_valu"] == service["credit_upper"],
            "tested shift class does not saturate drain",
        )
        alu_middle_slots = middle_ticks * CAPACITY["cumul_alu"]
        alu_floor = (
            workload
            - WEIGHT["cumul_valu"] * (service["core_vector_issues_before_shifts"] - base_shifts)
            - alu_middle_slots
        )
        require(alu_floor == 15, "unexpected initial ALU requirement")
        choices = sum(symbols["guards"][i] for i in optional_guards)
        model.add(choices <= optional_certificate["optional_count_upper"])
        model.add(sum(compulsory_alu) >= alu_floor + WEIGHT["cumul_valu"] * choices)
        shifts = source_shift_indices(source)
        present = sum(i in symbols["guards"] for i in shifts)
        class_facts = {
            "original_shift_bits": len(shifts),
            "projected_shift_bits": present,
            "absent_shift_bits": len(shifts) - present,
            "shifts_minus_optional_choices": base_shifts,
            "limits": {"optional_choices": 5, "initial_alu_constant": alu_floor, "initial_alu_per_choice": 8},
            "core_weighted_workload": workload,
            "middle_alu_slots": alu_middle_slots,
            "required_drain_vector_count": exact_drain_vectors,
            "vector_service_sha256": sha256(service_raw).hexdigest(),
        }
    proto = text_format.Parse(str(model.proto), cp_model_pb2.CpModelProto())
    report = {
        "scope": "startup_relaxation",
        "horizon": HORIZON,
        "width": WIDTH,
        "threshold": THRESHOLD,
        "source_sha256": digest,
        "model_sha256": sha256(proto.SerializeToString(deterministic=True)).hexdigest(),
        "bounds_receipt_sha256": archive_sha,
        "certified_ceilings": [certified[width] for width in CEILINGS],
        "saturation": {"first_four": CEILINGS[4], "ticks_4_5_6_each": cap},
        "variables": len(model.proto.variables),
        "rows": len(model.proto.constraints),
        "mode_symbols": len(symbols["guards"]),
        "source_optional_vector_modes": len(optional_guards),
        "source_k_certificate_sha256": sha256(optional_raw).hexdigest(),
        "minimum_optional_vector_release": min(earliest.values()),
        "optional_modes_eligible_before_tick_7": [
            {"index": i, "name": source.variables[i].name, "release": earliest[i]}
            for i in optional_guards
            if earliest[i] < WIDTH
        ],
        "encoding": encoding,
        "choice_lags": lags,
    }
    if shift_class:
        report["tested_shift_class"] = class_facts
    else:
        report["source_k_ceiling_not_imposed"] = optional_certificate["optional_count_upper"]
    return model, source_parts, symbols, (core, noncore, optional_guards), report


def validate(model, source_parts, symbols, vector_terms, values, shift_class=False):
    check_assignment(model, values)
    resources, lanes = calendar(source_parts, symbols, WIDTH, values)
    core, noncore, optional_guards = vector_terms
    core_counts = [sum(values[var.index] for var, _ in core[tick]) for tick in range(WIDTH)]
    optional_counts = [sum(values[var.index] for var, _ in noncore[tick]) for tick in range(WIDTH)]
    total = [a + b for a, b in zip(core_counts, optional_counts, strict=True)]
    require(sum(total) == THRESHOLD and sum(core_counts[:4]) == CEILINGS[4], "wrong vector count")
    require(total[4:] == [CAPACITY["cumul_valu"]] * 3, "late ticks failed to saturate")
    require(total == [row["cumul_valu"] for row in resources], "vector split does not match engine counts")
    source = source_parts[0]
    active_optional = sum(values[symbols["guards"][i].index] for i in optional_guards)
    report = {
        "all_projected_rows_and_boolean_domains_verified": True,
        "original_schedule_extension_checked": False,
        "compulsory_vectors_by_tick": core_counts,
        "optional_vectors_by_tick": optional_counts,
        "total_vectors_by_tick": total,
        "early_active_optional_modes": [
            {"tick": tick, "index": lit, "name": source.variables[lit].name}
            for tick in range(WIDTH)
            for var, lit in noncore[tick]
            if values[var.index]
        ],
        "active_optional_source_literals": active_optional,
        "satisfies_source_k_ceiling": active_optional <= 5,
        "weighted_core_by_tick": lanes,
        "engines": resources,
    }
    if shift_class:
        a7 = sum(lanes) - WEIGHT["cumul_valu"] * sum(core_counts)
        require(active_optional <= 5 and a7 >= 15 + 8 * active_optional, "wrong shift-class ALU total")
        report["compulsory_alu_first_seven"] = a7
        report["required_compulsory_alu"] = 15 + 8 * active_optional
        bits = source_shift_indices(source)
        present_true = sum(values[symbols["guards"][i].index] for i in bits if i in symbols["guards"])
        absent = [i for i in bits if i not in symbols["guards"]]
        shifts = 905 + active_optional
        needed = shifts - present_true
        compatible = 0 <= needed <= len(absent)
        report["projected_shift_total_extension"] = {
            "target": shifts,
            "present_true": present_true,
            "absent_count": len(absent),
            "possible_shift_total_interval": [present_true, present_true + len(absent)],
            "needed_absent_true": needed,
            "compatible": compatible,
            "completion_rule": "Set the first needed absent source indices in ascending order true and the rest false."
            if compatible
            else None,
            "chosen_absent_true_index_sha256": sha256(json.dumps(absent[:needed]).encode()).hexdigest()
            if compatible
            else None,
        }
    return report


def check_early_export(parts, symbols, construction, values, calendar_data, directory):
    source, _, _, _, tasks = parts
    clocks, presence = {}, {}
    for (index, tick), event in symbols["issues"].items():
        if values[event.index]:
            _, clock, literal = tasks[index]
            require(clock not in clocks or clocks[clock] == tick, "one source clock has two issue dates")
            clocks[clock] = tick
            if literal is not None:
                presence[max(literal, ~literal)] = int(literal >= 0)
    wanted = {
        "source_sha256": construction["source_sha256"],
        "target": HORIZON,
        "fixed_original": clocks | presence,
        "early_issue_clocks": clocks,
        "early_issue_guards": presence,
    }
    fixture = json.loads((directory / "vector-startup-w7-early-fixture.json").read_text())
    require(json.loads(json.dumps(wanted)) == fixture, "early source coordinate export differs")
    modes = json.loads(gzip.decompress((directory / "vector-startup-w7-original-modes.json.gz").read_bytes()))
    original_guards = {str(i): values[v.index] for i, v in symbols["guards"].items()}
    require(modes["projected_original_guards"] == original_guards, "source guard export differs")
    absent = [i for i in source_shift_indices(source) if i not in symbols["guards"]]
    selected = calendar_data["projected_shift_total_extension"]["needed_absent_true"]
    require(
        modes["absent_source_shift_ids"] == absent and modes["suggested_absent_shift_true_ids"] == absent[:selected],
        "shift completion export differs",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--budget", type=float, default=32)
    parser.add_argument("--shift-class", action="store_true", help="also enforce necessary S-K=905 class bounds")
    parser.add_argument("--wall-seconds", type=float, default=600)
    parser.add_argument("--witness-output", type=Path)
    parser.add_argument("--replay", type=Path)
    parser.add_argument(
        "--check-export", action="store_true", help="check the original-coordinate exports for the class witness"
    )
    args = parser.parse_args()
    model, parts, symbols, vector_terms, construction = threshold_model(read_model(args.source), args.shift_class)
    print(json.dumps({"construction": construction}), flush=True)
    if args.replay:
        with gzip.open(args.replay, "rt") as stream:
            witness = json.load(stream)
        require(witness["construction"] == construction, "witness projection differs")
        result = validate(model, parts, symbols, vector_terms, witness["assignment"], args.shift_class)
        require(result == witness["calendar"], "witness calendar differs")
        if args.check_export:
            require(args.shift_class, "the coordinate export belongs to the shift-class witness")
            check_early_export(parts, symbols, construction, witness["assignment"], result, Path(__file__).parent)
        print(json.dumps({"replayed": result}), flush=True)
        return

    solver = cp_model.CpSolver()
    parameters = {
        "num_workers": 1,
        "random_seed": 0,
        "linearization_level": 2,
        "max_deterministic_time": args.budget,
        "max_time_in_seconds": args.wall_seconds,
    }
    for name, value in parameters.items():
        setattr(solver.parameters, name, value)
    status = solver.solve(model)
    response = solver.response_proto
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    result = {
        "status": solver.status_name(status),
        "ortools_version": ortools.__version__,
        "parameters": parameters,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
    }
    if status == cp_model.UNKNOWN and response.wall_time >= args.wall_seconds:
        result["status"] = "INCOMPLETE_WALL_BACKSTOP"
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        values = list(response.solution)
        result["calendar"] = validate(model, parts, symbols, vector_terms, values, args.shift_class)
        if args.witness_output:
            witness = {"construction": construction, "assignment": values, "calendar": result["calendar"]}
            packed = gzip.compress(json.dumps(witness, separators=(",", ":")).encode(), mtime=0)
            with args.witness_output.open("xb") as stream:
                stream.write(packed)
            result["witness_sha256"] = sha256(packed).hexdigest()
    print(json.dumps({"decision": result}), flush=True)


if __name__ == "__main__":
    main()
