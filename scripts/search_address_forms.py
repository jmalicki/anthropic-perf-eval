"""Choose address forms under the recorded consumer deadlines and issue pressure."""

import argparse
import json
import math
import multiprocessing
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from problem import SLOT_LIMITS
from scripts.address_forms_producer import (
    _templates,
    full_offset_template,
    address_forms_by_dest,
    implements,
    match_sites,
    materialise,
)


def project(schedule):
    """Keep non-cover instructions fixed, including actual lowered scalar lanes."""
    ops = {op["id"]: op for op in schedule["ssa_ops"]}
    lowered = schedule["ops"]
    direct = {op["id"]: op for op in lowered}
    outside = Counter((o["engine"], o["cycle"]) for o in lowered)
    start = {i: op["cycle"] for i, op in ops.items()}
    ready = {i: tick + 1 for i, tick in start.items()}
    for i, cycles in schedule.get("shifted_alu_cycles", {}).items():
        start[int(i)], ready[int(i)] = min(cycles), max(cycles) + 1
    for op in lowered:
        for key in ("from_select_choice", "from_const_choice"):
            if (i := op.get(key)) is not None:
                start[i] = min(start[i], op["cycle"])
                ready[i] = max(ready[i], op["cycle"] + 1)

    readers = {}
    for i, op in ops.items():
        for pred in op["dep_ids"]:
            readers.setdefault(pred, []).append(start[i])

    sites = {}
    for site in match_sites(schedule):
        address = site["address"]
        cover = {*site["cone"], address}
        if any(
            i not in direct
            or (direct[i]["engine"], direct[i]["opcode"], direct[i]["cycle"])
            != (ops[i]["engine"], ops[i]["opcode"], ops[i]["cycle"])
            for i in cover
        ):
            continue
        if not readers.get(address):
            continue
        # Pin this producer at the first external reader's source readiness.
        deadline = min(readers[address]) - 1
        baseline = [{"id": i, "engine": ops[i]["engine"], "preds": ops[i]["dep_ids"]} for i in sorted(cover)]
        alternatives = {"a": (baseline, address)}
        refs = {"bits": site["bits"], "stride": site["stride_op"], "two": site["two"], "off": site["offsets"]}
        for form, alt in zip(("b", "c"), _templates(refs), strict=True):
            if all(pred is not None for op in alt["ops"] for pred in op["preds"]):
                alternatives[form] = alt["ops"], alt["out"]
        if all(op_id in direct for op_id in (*site["offsets"].values(), *site["odd_offsets"].values())):
            full = full_offset_template(site["bits"], site["offsets"], site["odd_offsets"])
            alternatives["d"] = full["ops"], full["out"]
        if len(alternatives) == 1:
            continue
        if any(
            op["engine"] not in SLOT_LIMITS or any(isinstance(pred, int) and pred not in ready for pred in op["preds"])
            for form, _ in alternatives.values()
            for op in form
        ):
            continue
        for i in cover:
            outside[ops[i]["engine"], ops[i]["cycle"]] -= 1
        sites[address] = cover, alternatives, deadline

    # Another opened producer would invalidate readiness pins. Keep both sites
    # fixed if the covers share work or one reads a definition opened by the other.
    rejected = set()
    owners = {i: address for address, (cover, _, _) in sites.items() for i in cover}
    for address, (cover, alternatives, _) in sites.items():
        for i in cover:
            if owners[i] != address:
                rejected.update((address, owners[i]))
        for form, _ in alternatives.values():
            for op in form:
                for pred in op["preds"]:
                    owner = owners.get(pred)
                    if owner is not None and owner != address:
                        rejected.update((address, owner))
    for address in rejected:
        cover, _, _ = sites.pop(address)
        for i in cover:
            outside[ops[i]["engine"], ops[i]["cycle"]] += 1

    return {
        "sites": sites,
        "ready": ready,
        "source_times": {i: o["cycle"] for i, o in ops.items()},
        "outside": dict(outside),
    }


def open_consumers(schedule, feedback=None, *, release_consumers=True):
    """Open pure shared setup and optionally the address's unique direct consumers."""
    projection = project(schedule)
    ops = {op["id"]: op for op in schedule["ssa_ops"]}
    direct = {op["id"]: op for op in schedule["ops"]}
    readers = defaultdict(set)
    memory_predecessors = defaultdict(list)
    memory_successors = defaultdict(list)
    for i, op in ops.items():
        for pred in op["dep_ids"]:
            readers[pred].add(i)
        for edge in op.get("mem_deps", ()):
            pred, latency = edge["source"], edge["latency"]
            memory_predecessors[i].append((pred, latency))
            memory_successors[pred].append((i, latency))
    sites = projection["sites"]
    owners = {i: a for a, (cover, _, _) in sites.items() for i in cover}
    claimed = Counter(i for a in sites for i in readers[a])
    movable = owners.keys() | claimed.keys()
    used_as_form_operand = {
        pred for _, alts, _ in sites.values() for form, _ in alts.values() for op in form for pred in op["preds"]
    }
    source_times = projection["source_times"]
    lowered_start = dict(source_times)
    for raw_i, ticks in schedule.get("shifted_alu_cycles", {}).items():
        lowered_start[int(raw_i)] = min(ticks)
    for op in schedule["ops"]:
        for key in ("from_select_choice", "from_const_choice"):
            if (i := op.get(key)) is not None:
                lowered_start[i] = min(lowered_start[i], op["cycle"])
    horizon = max(source_times.values(), default=0)
    feedback_ops = {op["dest"]: op for op in (feedback or {}).get("ssa_ops", ()) if op["dest"]}
    projection["deadlines"] = {}
    projection["earliest_ticks"] = {}
    projection["pressure"] = {}
    projection["boundary_targets"] = {}
    consumer_count = 0
    for a, (cover, forms, _) in sites.items():
        if not release_consumers:
            break
        opened = {
            i
            for i in readers[a]
            if i not in owners
            and claimed[i] == 1
            and i in direct
            and all(ops[i][key] == direct[i][key] for key in ("engine", "opcode", "cycle"))
            and ops[i]["engine"] in SLOT_LIMITS
            and all(pred not in owners or owners[pred] == a for pred in ops[i]["dep_ids"])
            and not (readers[i] & owners.keys())
        }
        # Another site must never depend on a supposedly fixed readiness pin.
        for i in tuple(opened):
            for j in sites:
                if j != a and (readers[i] & readers[j]):
                    opened.remove(i)
                    break
        if not opened:
            continue

        # Do not open opaque/effect-only operations. Also leave consumers used
        # as form operands fixed unless they are jointly internal to this site.
        opened = {i for i in opened if ops[i]["dest"] and i not in used_as_form_operand}
        # Keep consumers with another potentially moving memory endpoint fixed.
        # Edges to fixed endpoints instead bound the consumer's timing.
        opened = {i for i in opened if not any(j in movable for j, _ in memory_predecessors[i] + memory_successors[i])}
        if not opened:
            continue
        frozen_readers = readers[a] - opened
        address_deadline = min((lowered_start[i] - 1 for i in frozen_readers), default=horizon)
        deadlines = {
            i: min(
                [horizon]
                + [lowered_start[r] - 1 for r in readers[i] - opened]
                + [lowered_start[r] - latency for r, latency in memory_successors[i]]
            )
            for i in opened
        }
        projection["earliest_ticks"][a] = {
            i: max((projection["ready"][p] - 1 + latency for p, latency in memory_predecessors[i]), default=0)
            for i in opened
        }
        for i in opened:
            op = ops[i]
            projection["outside"][op["engine"], op["cycle"]] -= 1
            actual = feedback_ops.get(op["dest"])
            displacement = 0
            if actual and (actual["engine"], actual["opcode"], actual.get("region")) == (
                op["engine"],
                op["opcode"],
                op.get("region"),
            ):
                displacement = actual["cycle"] - op["cycle"]
            projection["pressure"][a, i] = 1 + max(0, displacement)
            projection["boundary_targets"][a, i] = op["cycle"]
        common = [
            {
                "id": i,
                "engine": ops[i]["engine"],
                "preds": ops[i]["dep_ids"],
            }
            for i in sorted(opened)
        ]
        sites[a] = (
            cover | opened,
            {
                label: (
                    form + [op | {"preds": [end if pred == a else pred for pred in op["preds"]]} for op in common],
                    end,
                )
                for label, (form, end) in forms.items()
            },
            address_deadline,
        )
        projection["deadlines"][a] = deadlines
        consumer_count += len(opened)
    owned = {i for cover, _, _ in sites.values() for i in cover}
    alternative_operands = {
        pred
        for _, alternatives, _ in sites.values()
        for label, (form, _) in alternatives.items()
        if label != "a"
        for op in form
        for pred in op["preds"]
        if isinstance(pred, int)
    }
    setup = {}
    for i in sorted(alternative_operands - owned):
        op = ops[i]
        if (
            op["opcode"] != "vbroadcast"
            or i not in direct
            or any(op[key] != direct[i][key] for key in ("opcode", "cycle", "engine"))
            or any(pred in owned for pred in op["dep_ids"])
        ):
            continue
        lo = max((projection["ready"][pred] for pred in op["dep_ids"]), default=0)
        # Moving the existing definition earlier preserves fixed consumers.
        hi = op["cycle"]
        if lo < hi:
            setup[i] = (op["engine"], lo, hi)
            projection["outside"][op["engine"], hi] -= 1
    projection["setup"] = setup
    projection["consumer_count"] = consumer_count
    return projection


def check_projection(projection, placements, setup_times=None):
    occupancy = Counter(projection["outside"])
    ready = dict(projection["ready"])
    for i, (engine, lo, hi) in projection.get("setup", {}).items():
        tick = hi if setup_times is None else setup_times[i]
        if not lo <= tick <= hi:
            raise ValueError("shared setup placement exceeds its legal window")
        ready[i] = tick + 1
        occupancy[engine, tick] += 1
    for site, (cover, alternatives, deadline) in projection["sites"].items():
        form, timing = placements[site]
        ops, end = alternatives[form]
        if set(timing) != {op["id"] for op in ops} or timing[end] > deadline:
            raise ValueError("invalid placement or violated source deadline")
        for op in ops:
            tick = timing[op["id"]]
            limit = projection.get("deadlines", {}).get(site, {}).get(op["id"], deadline)
            earliest = projection.get("earliest_ticks", {}).get(site, {}).get(op["id"], 0)
            if not earliest <= tick <= limit or any(
                tick < (timing[pred] + 1 if pred in timing else ready[pred]) for pred in op["preds"]
            ):
                raise ValueError("source operand is unavailable at the selected tick")
            occupancy[op["engine"], tick] += 1
    if any(count < 0 or count > SLOT_LIMITS[engine] for (engine, _), count in occupancy.items()):
        raise ValueError("projected issue slots exceed capacity")


def placement_domains(ops, ready, deadlines, deadline, earliest_ticks):
    """Propagate the cut's precedence constraints across one selected form."""
    by_id = {op["id"]: op for op in ops}
    lo = {}

    def earliest(i):
        if i not in lo:
            lo[i] = max(
                earliest_ticks.get(i, 0),
                max((earliest(p) + 1 if p in by_id else ready[p] for p in by_id[i]["preds"]), default=0),
            )
        return lo[i]

    hi = {i: deadlines.get(i, deadline) for i in by_id}
    children = defaultdict(list)
    for i, op in by_id.items():
        for pred in op["preds"]:
            if pred in by_id:
                children[pred].append(i)
    for i in by_id:
        earliest(i)
    for i in sorted(lo, key=lo.get, reverse=True):
        if children[i]:
            hi[i] = min(hi[i], min(hi[j] - 1 for j in children[i]))
    return {i: (lo[i], hi[i]) for i in by_id}


def solve_projection(projection, objective, limit, *, hint=None, keep_witness=False):
    from ortools.sat.python import cp_model

    sites, outside = projection["sites"], projection["outside"]
    source = {a: ("a", {i: projection["source_times"][i] for i in cover}) for a, (cover, _, _) in sites.items()}
    check_projection(projection, source)
    hinted_placements, hinted_setup = hint or (source, {})
    if hint is not None:
        check_projection(projection, hinted_placements, hinted_setup)
    if not sites:
        return {"status": "NO_OPEN_SITES", "choices": {}}
    model = cp_model.CpModel()
    intervals = {}
    setup_ticks = {}
    earliest_ready = dict(projection["ready"])
    for i, (engine, lo, hi) in projection.get("setup", {}).items():
        tick = model.new_int_var(lo, hi, f"shared/{i}")
        intervals.setdefault(engine, []).append((model.new_fixed_size_interval_var(tick, 1, ""), 1))
        model.add_hint(tick, hinted_setup.get(i, hi))
        setup_ticks[i] = tick
        earliest_ready[i] = lo + 1
    valu, times_sum, choices, starts, pressure_costs = [], [], {}, {}, []
    for address, (_, alternatives, deadline) in sites.items():
        choice = {form: model.new_bool_var(f"{address}/{form}") for form in alternatives}
        choices[address] = choice
        model.add_exactly_one(choice.values())
        deadlines = projection.get("deadlines", {}).get(address, {})
        earliest_ticks = projection.get("earliest_ticks", {}).get(address, {})
        hinted_form, hinted_times = hinted_placements[address]
        common = {}
        for op in alternatives["a"][0]:
            i, engine = op["id"], op["engine"]
            if i not in deadlines:
                continue
            tick = model.new_int_var(earliest_ticks.get(i, 0), deadlines[i], "")
            common[i] = tick
            model.add_hint(tick, hinted_times[i])
            intervals.setdefault(engine, []).append((model.new_fixed_size_interval_var(tick, 1, ""), 1))
            if objective.startswith("feedback"):
                target = projection["boundary_targets"][address, i]
                pressure_costs.append(projection["pressure"][address, i] * (tick - target))
        for form, (ops, end) in alternatives.items():
            domains = placement_domains(ops, earliest_ready, deadlines, deadline, earliest_ticks)
            if any(lo > hi for lo, hi in domains.values()):
                model.add(choice[form] == 0)
                continue
            timing = common | {i: model.new_int_var(lo, hi, "") for i, (lo, hi) in domains.items() if i not in common}
            starts[address, form] = timing
            for op in ops:
                tick = timing[op["id"]]
                engine = op["engine"]
                if op["id"] not in common:
                    intervals.setdefault(engine, []).append(
                        (model.new_optional_fixed_size_interval_var(tick, 1, choice[form], ""), 1)
                    )
                for pred in op["preds"]:
                    if pred in timing:
                        ready = timing[pred] + 1
                    elif pred in setup_ticks:
                        ready = setup_ticks[pred] + 1
                    else:
                        ready = projection["ready"][pred]
                    model.add(tick >= ready).only_enforce_if(choice[form])
                if engine == "valu" and op["id"] not in deadlines:
                    valu.append(choice[form])
                if form == hinted_form and op["id"] not in common:
                    model.add_hint(tick, hinted_times[op["id"]])
            model.add_hint(choice[form], int(form == hinted_form))
            finish = model.new_int_var(0, deadline, "")
            model.add(finish == timing[end]).only_enforce_if(choice[form])
            model.add(finish == 0).only_enforce_if(choice[form].Not())
            times_sum.append(finish)
    for engine, resource in intervals.items():
        for (kind, tick), use in outside.items():
            if kind == engine and use:
                resource.append((model.new_fixed_size_interval_var(tick, 1, ""), use))
        slots, use = zip(*resource)
        model.add_cumulative(slots, use, SLOT_LIMITS[engine])
    # Two distinct rankings over the same complete model and inclusive source scope.
    if objective == "valu":
        model.minimize((1 + sum(site[2] for site in sites.values())) * sum(valu) + sum(times_sum))
    elif objective == "feedback" and pressure_costs:
        model.minimize(sum(pressure_costs))
    elif objective == "feedback-valu" and pressure_costs:
        pressure_span = sum(weight * projection["deadlines"][a][i] for (a, i), weight in projection["pressure"].items())
        model.minimize((1 + pressure_span) * sum(valu) + sum(pressure_costs))
    else:
        model.minimize((1 + len(valu)) * sum(times_sum) + sum(valu))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = limit
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return {"status": solver.status_name(status), "choices": {}}
    picks = {
        addr: next(form for form, literal in alternatives.items() if solver.value(literal))
        for addr, alternatives in choices.items()
    }
    placements = {
        addr: (form, {i: solver.value(var) for i, var in starts[addr, form].items()}) for addr, form in picks.items()
    }
    used_setup = {i: solver.value(v) for i, v in setup_ticks.items()}
    check_projection(projection, placements, used_setup)
    result = {
        "status": solver.status_name(status),
        "choices": picks,
        "objective": solver.objective_value,
        "objective_lower": solver.best_objective_bound,
    }
    if keep_witness:
        result["witness"] = (placements, used_setup)
    return result


def lift_setup_witness(projection, witness):
    """Pin each newly opened direct consumer at its witnessed source tick."""
    placements, setup = witness
    lifted = {
        a: (form, timing | {i: projection["source_times"][i] for i in projection["deadlines"].get(a, {})})
        for a, (form, timing) in placements.items()
    }
    setup = {i: setup.get(i, hi) for i, (_, _, hi) in projection["setup"].items()}
    check_projection(projection, lifted, setup)
    return lifted, setup


def main():
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import build_kernel_with_args
    from solver.count_bounds.replay import ReplayFailure, simulate
    from solver.emission_plan import expand_plan
    import scheduler_rs

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--deterministic-time", type=float, default=10.0)
    parser.add_argument("--feedback-schedule", type=Path)
    parser.add_argument("--incumbent-plan", type=Path)
    parser.add_argument("--open-boundary", choices=("setup", "successors"))
    parser.add_argument("--prefer-lower-peak-on-tie", action="store_true")
    parser.add_argument("--feedback-objective", choices=("feedback-valu", "feedback"), default="feedback-valu")
    parser.add_argument("--execution-contract", default="graded", choices=("graded", "per-yield-wrapped"))
    args = parser.parse_args()
    if not math.isfinite(args.deterministic_time) or args.deterministic_time < 0:
        parser.error("--deterministic-time must be finite and nonnegative")
    if args.feedback_schedule and args.open_boundary != "successors":
        parser.error("--feedback-schedule requires --open-boundary successors")
    args.out.mkdir(parents=True, exist_ok=True)
    plan = json.loads(args.plan.read_text())
    rounds, groups, height = (plan[key] for key in ("rounds", "groups", "forest_height"))
    access = expand_plan(plan, rounds, groups, height)
    options = plan["build_options"] | {"execution_contract": args.execution_contract}
    if options.get("address_forms"):
        parser.error("expected a baseline without preselected address forms")

    def build(opts, path):
        instrs, stats = build_kernel_with_args(emission_plan=access, output_json=str(path), verbose=False, **opts)
        if stats["budget_exceeded"]:
            raise ValueError("measured kernel exceeds scratch")
        params = {
            "instrs": instrs,
            "forest_height": height,
            "batch_size": groups * 8,
            "rounds": rounds,
            "values_only": opts.get("values_only", True),
        }
        return simulate(params), stats, instrs

    with tempfile.TemporaryDirectory(dir=args.out) as tmp:
        baseline_path = Path(tmp) / "baseline.ssa.json"
        baseline = build(options, baseline_path)
        source = json.loads(baseline_path.read_text())
    measured = [dict(source="baseline", cycles=baseline[0], peak=baseline[1]["peak_live"])]
    projection = project(source)
    winner = options

    def score(cycles, peak):
        return cycles, peak if args.prefer_lower_peak_on_tie else 0

    winner_score = score(baseline[0], baseline[1]["peak_live"])
    feedback = None
    scored = {}
    if args.incumbent_plan:
        incumbent = json.loads(args.incumbent_plan.read_text())
        incumbent_options = incumbent["build_options"]
        incumbent_choices = incumbent_options.get("address_forms", {})
        if {k: v for k, v in incumbent_options.items() if k != "address_forms"} != options or expand_plan(
            incumbent, rounds, groups, height
        ) != access:
            parser.error("--incumbent-plan must match the source apart from address forms")
        with tempfile.TemporaryDirectory(dir=args.out) as tmp:
            incumbent_path = Path(tmp) / "incumbent.ssa.json"
            cycles, stats, _ = build(incumbent_options, incumbent_path)
            sites = match_sites(source)
            by_dest = address_forms_by_dest(incumbent_choices, sites)
            picks = {site["address"]: by_dest[site["dest"]] for site in sites if site["dest"] in by_dest}
            implements(incumbent_path, picks, source)
            if args.open_boundary == "successors":
                feedback = json.loads(incumbent_path.read_text())
        measured.append(dict(source="incumbent", cycles=cycles, peak=stats["peak_live"]))
        if (rank := score(cycles, stats["peak_live"])) < winner_score:
            winner, winner_score = incumbent_options, rank
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        studies = [(projection, "valu"), (projection, "earliest")]
        if args.open_boundary:
            if args.feedback_schedule:
                feedback = json.loads(args.feedback_schedule.read_text())
            release_consumers = args.open_boundary == "successors"
            setup_projection = open_consumers(source, release_consumers=False)
            studies = [(setup_projection, "valu")]
            if release_consumers:
                studies.append((open_consumers(source, feedback), args.feedback_objective))
        setup_witness = None
        for instance, objective in studies:
            kwargs = {}
            if args.open_boundary == "successors":
                if objective == "valu":
                    kwargs["keep_witness"] = True
                elif setup_witness is not None:
                    try:
                        kwargs["hint"] = lift_setup_witness(instance, setup_witness)
                    except ValueError:
                        # The wider cut still has its original legal source hint.
                        pass
            selected = pool.apply(solve_projection, (instance, objective, args.deterministic_time), kwargs)
            setup_witness = selected.pop("witness", None)
            if "consumer_count" in instance:
                selected["open_consumers"] = instance["consumer_count"]
                selected["shared_setup"] = len(instance["setup"])
            row = dict(selected, source=objective)
            measured.append(row)
            if not selected["choices"] or set(selected["choices"].values()) == {"a"}:
                continue
            key = tuple(sorted(selected["choices"].items()))
            if key in scored:
                row.update(scored[key])
                continue
            opts = options | materialise(selected["choices"], source)
            try:
                with tempfile.TemporaryDirectory(dir=args.out) as tmp:
                    candidate = Path(tmp) / "candidate.ssa.json"
                    cycles, stats, _ = build(opts, candidate)
                    implements(candidate, selected["choices"], source)
            except (scheduler_rs.ScratchBudgetExceeded, ReplayFailure, ValueError) as error:
                scored[key] = {"refused": str(error)}
                row.update(scored[key])
                continue
            scored[key] = {"cycles": cycles, "peak": stats["peak_live"]}
            row.update(scored[key])
            print(f"{objective}: {selected['status']}, {cycles} simulator cycles", flush=True)
            if (rank := score(cycles, stats["peak_live"])) < winner_score:
                winner, winner_score = opts, rank
    verified, stats, instrs = build(winner, args.out / "winner.ssa.json")
    if score(verified, stats["peak_live"]) != winner_score:
        raise RuntimeError("winning measured score did not reproduce")
    save_kernel_to_json(
        instrs,
        args.out / "winner.kernel.json",
        height,
        groups * 8,
        rounds,
        123,
        values_only=winner.get("values_only", True),
    )
    (args.out / "winner-plan.json").write_text(
        json.dumps(
            plan
            | {
                "address_forms": winner.get("address_forms"),
                "build_options": winner,
            },
            indent=2,
        )
        + "\n"
    )
    result = dict(
        open_sites=len(projection["sites"]),
        baseline=baseline[0],
        winner=verified,
        peak=stats["peak_live"],
        trials=measured,
    )
    (args.out / "search.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"{len(projection['sites'])} address sites, verified {baseline[0]} to {verified} simulator cycles.")


if __name__ == "__main__":
    main()
