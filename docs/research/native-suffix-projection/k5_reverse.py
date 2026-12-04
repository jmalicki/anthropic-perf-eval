"""Test a necessary reverse projection of the H882 five-option service branch."""

import argparse
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import sys

from google.protobuf import text_format
import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

HERE = Path(__file__).resolve().parent
STRENGTH = HERE.parent / "native-proof-strength"
sys.path.insert(0, str(STRENGTH))

from choice_lags import strengthened_middle_issues
from drain import store_paths
from endpoint import WEIGHT, read_model, require, tighten
from optimizer import interior_optional_work
from prefix import CAPACITY, task_list
from prefix_idle import check_assignment
from startup_choices import encoding_rows

HORIZON = 882
DRAIN_BEGIN = 879
PROOF = STRENGTH / "startup-choice-cut.json"
ANCHOR = STRENGTH / "joint-flow-witness.json.gz"

# Both study directories have a study.py. Keep the reverse projector under
# its own module name so shared native proof imports resolve to their study.
spec = spec_from_file_location("native_reverse_projection", HERE / "study.py")
require(spec is not None and spec.loader is not None, "missing native reverse projector")
reverse = module_from_spec(spec)
spec.loader.exec_module(reverse)


def audit(raw):
    digest = sha256(raw).hexdigest()
    cert_bytes = PROOF.read_bytes()
    cert = json.loads(cert_bytes)
    require(cert["source_sha256"] == digest and cert["horizon"] == HORIZON, "startup certificate differs")
    startup = cert["startup"][-1]
    require(
        startup["width"] == 3
        and startup["horizon"] == HORIZON
        and startup["source_sha256"] == digest
        and startup["status"] == "OPTIMAL"
        and startup["upper"] == 74,
        "expected exact startup bound",
    )
    source, issues, lags = strengthened_middle_issues(raw, HORIZON)
    _, _, bounds, ordinary, guarded, conditional = tighten(source)
    charged = interior_optional_work(issues, 3, DRAIN_BEGIN)
    charged_digest = sha256(json.dumps(sorted(charged.items())).encode()).hexdigest()
    require(
        charged_digest == cert["charged_literals_sha256"] and len(charged) == 323 and set(charged.values()) == {8},
        "charged source bits differ",
    )
    charged_issues = [i for i in issues if i.guard in charged and i.resource == "cumul_valu"]
    require(
        Counter(i.guard for i in charged_issues) == Counter({lit: 1 for lit in charged})
        and all(lit >= 0 for lit in charged)
        and all(3 <= i.release <= i.deadline < 872 for i in charged_issues),
        "expected each charged vector to be strictly before all investigated windows",
    )
    weights = Counter()
    for issue in issues:
        if issue.guard is not None:
            weights[issue.guard] += WEIGHT.get(issue.resource, 0)
    core = [i for i in issues if i.resource in WEIGHT and (i.guard is None or weights[i.guard] == weights[~i.guard])]
    workload = sum(WEIGHT[i.resource] for i in core if i.guard is None)
    workload += sum(w for g, w in weights.items() if g >= 0 and w == weights[~g])
    require(workload == cert["core_lanes"] == 52655, "unexpected compulsory workload")
    require(all(0 <= i.release and i.deadline < HORIZON - 1 for i in core), "core could issue on the final tick")
    terminal = [i for i in core if i.deadline >= DRAIN_BEGIN]
    stores = {i.start: i for i in issues if i.resource == "cumul_store"}
    require(all(i.guard is None and i.deadline < HORIZON for i in stores.values()), "expected mandatory stores")
    paths = store_paths(terminal, stores.values(), ordinary, guarded, HORIZON)
    vectors, scalars = Counter(), Counter()
    for issue in terminal:
        require(
            len(paths[issue.interval]) == 1 and issue.guard is not None,
            "terminal issue lacks a unique guarded owner",
        )
        ((owner, lag),) = paths[issue.interval].items()
        dates = range(max(stores[owner].release, max(issue.release, DRAIN_BEGIN) + lag), stores[owner].deadline + 1)
        if issue.resource == "cumul_alu":
            require(issue.guard >= 0, "expected positive native shift")
            scalars.update((owner, tick, issue.guard) for tick in dates)
        else:
            require(issue.guard < 0, "expected complementary vector mode")
            vectors.update((owner, tick, ~issue.guard) for tick in dates)
    require(
        vectors.keys() == scalars.keys() and set(vectors.values()) == {1} and set(scalars.values()) == {8},
        "terminal scalar/vector ownership differs",
    )
    calendar = Counter((owner, tick) for owner, tick, _ in vectors)
    owners = {owner for owner, _ in calendar}
    require(
        len(owners) == 32
        and len(vectors) == 128
        and all(calendar[owner, 880] == 1 and calendar[owner, 881] == 3 for owner in owners)
        and all((owner, 881, bit) in vectors for owner, tick, bit in vectors if tick == 880)
        and all(source.variables[bit].name.startswith("shift_") for _, _, bit in vectors),
        "unexpected owner/date/native-shift geometry",
    )
    report = {
        "source_sha256": digest,
        "startup_certificate_sha256": sha256(cert_bytes).hexdigest(),
        "horizon": HORIZON,
        "compulsory_lanes": workload,
        "startup_upper": startup["upper"],
        "charged_literals": len(charged),
        "charged_literals_sha256": charged_digest,
        "charged_release_deadlines": [min(i.release for i in charged_issues), max(i.deadline for i in charged_issues)],
        "projected_choice_lag_rows": lags,
        "owner_indices": sorted(owners),
        "terminal_core_intervals": dict(Counter(i.resource for i in terminal)),
        "terminal_owner_date_shift_triples": len(vectors),
    }
    return source, bounds, ordinary, guarded, conditional, sorted(charged), sorted(vectors), report


def translated_hint(source, raw, seed_values):
    if seed_values is None:
        return dict(zip(source.solution_hint.vars, source.solution_hint.values, strict=True)), 1
    with gzip.open(ANCHOR, "rt") as stream:
        archive = json.load(stream)
    require(
        archive["source_sha256"] == sha256(raw).hexdigest() and archive["target"] == HORIZON,
        "warm hint source differs",
    )
    (witness,) = [row for row in archive["witnesses"] if row["label"] == "advance-542"]
    hint = dict(enumerate(witness["assignment"][: len(source.variables)]))
    for key, value in json.loads(seed_values.read_bytes()).items():
        i = int(key)
        require(0 <= i < len(source.variables), "hint update leaves original source")
        domain = list(source.variables[i].domain)
        require(
            any(lo <= value <= hi for lo, hi in zip(domain[::2], domain[1::2], strict=True)),
            "hint update leaves an original domain",
        )
        hint[i] = value
    return hint, 0


def build(raw, width, seed_values=None):
    require(5 <= width <= 10, "expected investigated reverse width 5–10")
    source, bounds, ordinary, guarded, conditional, charged, groups, report = audit(raw)
    hint, shift = translated_hint(source, raw, seed_values)
    tasks = task_list(source)
    symbols = {}
    model, soft = reverse.projection(
        source,
        HORIZON,
        width,
        bounds,
        ordinary,
        guarded,
        conditional,
        tasks,
        translated=(hint, shift),
        artifacts=symbols,
    )
    model.clear_objective()
    mode = symbols["guards"]
    report["encoding_rows"] = encoding_rows(source, model, mode)
    require(set(charged) <= mode.keys(), "source Boolean rows omit a charged choice")
    model.add(sum(mode[i] for i in charged) == 5)

    owner_tasks = {
        clock: index for index, (resource, clock, lit) in enumerate(tasks) if resource == "cumul_store" and lit is None
    }
    owners = sorted({i for i, _, _ in groups})
    events = {(owner, tick): symbols["issues"][owner_tasks[owner], tick] for owner in owners for tick in (880, 881)}
    for tick in (880, 881):
        model.add(sum(events[owner, tick] for owner in owners) == 2)
    xs = {}
    for owner, tick, bit in groups:
        if bit not in mode:
            mode[bit] = model.new_bool_var("")
        first, second = events[owner, tick], mode[bit]
        joined = model.new_bool_var("")
        model.add_bool_or([~joined, first])
        model.add_bool_or([~joined, second])
        model.add_bool_or([joined, ~first, ~second])
        xs[owner, tick, bit] = joined
    x_total = sum(xs.values())
    model.add(x_total <= 3)

    core_at_tick = defaultdict(list)
    weights = Counter()
    for resource, _, literal in tasks:
        if literal is not None:
            weights[literal] += WEIGHT.get(resource, 0)
    for (task, tick), event in symbols["issues"].items():
        resource, _, lit = tasks[task]
        if resource in WEIGHT and (lit is None or weights[lit] == weights[~lit]):
            core_at_tick[resource, tick].append(event)
    mid = range(HORIZON - width, DRAIN_BEGIN)
    drain = range(DRAIN_BEGIN, HORIZON)
    for tick in mid:
        model.add(sum(core_at_tick["cumul_valu", tick]) == 6)
        model.add(sum(core_at_tick["cumul_alu", tick]) >= 9)
    mid_work = sum(v for tick in mid for v in symbols["work"][tick])
    actual_drain = sum(v for tick in drain for v in symbols["work"][tick])
    actual_drain_valu = sum(v for tick in drain for v in core_at_tick["cumul_valu", tick])
    actual_drain_alu = sum(v for tick in drain for v in core_at_tick["cumul_alu", tick])
    max_mid = 60 * len(mid)
    model.add(mid_work >= max_mid - 3)
    model.add_linear_constraint(actual_drain, 61, 64)
    model.add(mid_work + actual_drain >= max_mid + 61)
    # Owned early/late dates provide at most 8-X vector and 8X scalar opportunities.
    # Losing one such vector would reduce all drain work to at most 56.
    model.add(actual_drain_valu + x_total == 8)
    model.add(actual_drain_alu <= 8 * x_total)
    model.add(actual_drain_alu >= 8 * x_total - 3)

    for i, variable in mode.items():
        if i in hint:
            soft[variable.index] = hint[i]
    for (owner, tick, bit), joined in xs.items():
        soft[joined.index] = soft[events[owner, tick].index] * hint[bit]
    for i, variable in enumerate(model.proto.variables):
        domain = list(variable.domain)
        if i not in soft and len(domain) == 2 and domain[0] == domain[1]:
            soft[i] = domain[0]
    skip = {mode[i].index for i in charged} if sum(hint[i] for i in charged) != 5 else set()
    for i, value in sorted(soft.items()):
        if i not in skip:
            model.add_hint(model.get_bool_var_from_proto_index(i), value)
    report.update(
        width=width,
        middle_ticks=list(mid),
        minimum_middle_work=max_mid - 3,
        minimum_actual_drain=61,
        source_store_credit=64,
        minimum_combined_work=max_mid + 61,
        variables=len(model.proto.variables),
        constraints=len(model.proto.constraints),
    )
    wire = text_format.Parse(str(model.proto), cp_model_pb2.CpModelProto())
    wire.ClearField("solution_hint")
    report["model_sha256"] = sha256(wire.SerializeToString(deterministic=True)).hexdigest()
    return model, soft, symbols, charged, xs, core_at_tick, events, report


def replay(model, data, values):
    symbols, charged, xs, core_at_tick, events, report = data
    check_assignment(model, values)
    x_groups = [{"owner": i, "tick": d, "shift_bit": b} for (i, d, b), v in xs.items() if values[v.index]]
    x = len(x_groups)
    k_modes = [i for i in charged if values[symbols["guards"][i].index]]
    require(len(k_modes) == 5, "projected charged mode count differs")
    for (owner, tick, bit), symbol in xs.items():
        require(
            values[symbol.index] == values[events[owner, tick].index] * values[symbols["guards"][bit].index],
            "terminal shift channel replay differs",
        )
    calendar = []
    for tick in range(HORIZON - report["width"], HORIZON):
        engines = {resource: sum(values[v.index] for v in symbols["bins"][resource, tick]) for resource in CAPACITY}
        valu = sum(values[v.index] for v in core_at_tick["cumul_valu", tick])
        alu = sum(values[v.index] for v in core_at_tick["cumul_alu", tick])
        calendar.append(
            {
                "tick": tick,
                "engines": engines,
                "core_valu": valu,
                "core_alu": alu,
                "weight": alu + 8 * valu,
            }
        )
    drain = sum(row["weight"] for row in calendar if row["tick"] >= DRAIN_BEGIN)
    mid = sum(row["weight"] for row in calendar if row["tick"] < DRAIN_BEGIN)
    require(
        mid >= report["minimum_middle_work"] and 61 <= drain <= 64 and mid + drain >= report["minimum_combined_work"],
        "weighted service differs",
    )
    return {
        "calendar": calendar,
        "X": x,
        "selected_charged_mode_ids": k_modes,
        "terminal_shift_groups": x_groups,
        "actual_drain_weight": drain,
        "actual_middle_weight": mid,
        "selected_store_owners": [{"clock": i, "tick": t} for (i, t), ev in sorted(events.items()) if values[ev.index]],
        "every_projected_row_verified": True,
    }


def write_witness(path, report, assignment, calendar):
    payload = {"construction": report, "calendar": calendar, "assignment": assignment}
    packed = gzip.compress(json.dumps(payload, separators=(",", ":")).encode(), mtime=0)
    with path.open("xb") as stream:
        stream.write(packed)
    return sha256(packed).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--width", type=int, default=5)
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument("--wall-seconds", type=float, default=600)
    parser.add_argument("--witness", type=Path)
    parser.add_argument("--seed-values", type=Path, help="JSON original-clock overrides on archived H882 advance-542")
    parser.add_argument("--replay", type=Path)
    parser.add_argument("--direct-seed", action="store_true", help="check the projected seed without solving")
    args = parser.parse_args()
    require(args.budget > 0 and args.wall_seconds > 0, "expected positive solver limits")
    model, seed, *data = build(read_model(args.source), args.width, args.seed_values)
    report = data[-1]
    print(json.dumps({"construction": report}), flush=True)
    if args.replay:
        with gzip.open(args.replay, "rt") as stream:
            saved = json.load(stream)
        require(saved["construction"] == report, "saved projection differs")
        require(replay(model, data, saved["assignment"]) == saved["calendar"], "saved witness differs")
        print(json.dumps({"replayed": saved["calendar"]}), flush=True)
        return
    if args.direct_seed:
        assignment = [seed[i] for i in range(len(model.proto.variables))]
        calendar = replay(model, data, assignment)
        result = {"status": "FEASIBLE_DIRECT_REPLAY", "calendar": calendar}
        if args.seed_values is not None:
            result["seed_override_sha256"] = sha256(args.seed_values.read_bytes()).hexdigest()
        if args.witness:
            result["witness_sha256"] = write_witness(args.witness, report, assignment, calendar)
        print(json.dumps({"decision": result}), flush=True)
        return
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.linearization_level = 2
    p.max_deterministic_time = args.budget
    p.max_time_in_seconds = args.wall_seconds
    status = solver.solve(model)
    response = solver.response_proto
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    result = {
        "status": solver.status_name(status),
        "ortools_version": ortools.__version__,
        "num_workers": 1,
        "random_seed": 0,
        "linearization_level": 2,
        "deterministic_budget": args.budget,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
    }
    if args.seed_values is not None:
        result["seed_override_sha256"] = sha256(args.seed_values.read_bytes()).hexdigest()
    if status == cp_model.UNKNOWN and response.wall_time >= args.wall_seconds:
        result["status"] = "INCOMPLETE_WALL_BACKSTOP"
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        assignment = list(response.solution)
        result["calendar"] = replay(model, data, assignment)
        if args.witness:
            result["witness_sha256"] = write_witness(args.witness, report, assignment, result["calendar"])
    print(json.dumps({"decision": result}), flush=True)


if __name__ == "__main__":
    main()
