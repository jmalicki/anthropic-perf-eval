"""Choose address forms under the recorded consumer deadlines and issue pressure."""

import argparse
import json
import math
import multiprocessing
import tempfile
from collections import Counter
from pathlib import Path

from problem import SLOT_LIMITS
from scripts.address_forms_producer import _templates, implements, match_sites, materialise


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
        baseline = [
            {"id": i, "engine": ops[i]["engine"], "preds": ops[i]["dep_ids"]}
            for i in sorted(cover)
        ]
        alternatives = {"a": (baseline, address)}
        refs = {"bits": site["bits"], "stride": site["stride_op"], "two": site["two"], "off": site["offsets"]}
        for form, alt in zip(("b", "c"), _templates(refs), strict=True):
            if all(pred is not None for op in alt["ops"] for pred in op["preds"]):
                alternatives[form] = alt["ops"], alt["out"]
        if len(alternatives) == 1:
            continue
        if any(
            op["engine"] not in SLOT_LIMITS or any(isinstance(pred, int) and pred not in ready for pred in op["preds"])
            for form, _ in alternatives.values() for op in form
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
        "sites": sites, "ready": ready,
        "source_times": {i: o["cycle"] for i, o in ops.items()},
        "outside": dict(outside),
    }


def check_projection(projection, placements):
    occupancy = Counter(projection["outside"])
    for site, (cover, alternatives, deadline) in projection["sites"].items():
        form, timing = placements[site]
        ops, end = alternatives[form]
        if set(timing) != {op["id"] for op in ops} or timing[end] > deadline:
            raise ValueError("invalid placement or violated source deadline")
        for op in ops:
            tick = timing[op["id"]]
            if tick < 0 or any(
                tick < (timing[pred] + 1 if pred in timing else projection["ready"][pred])
                for pred in op["preds"]
            ):
                raise ValueError("source operand is unavailable at the selected tick")
            occupancy[op["engine"], tick] += 1
    if any(count < 0 or count > SLOT_LIMITS[engine] for (engine, _), count in occupancy.items()):
        raise ValueError("projected issue slots exceed capacity")


def solve_projection(projection, objective, limit):
    from ortools.sat.python import cp_model

    sites, outside = projection["sites"], projection["outside"]
    source = {a: ("a", {i: projection["source_times"][i] for i in cover}) for a, (cover, _, _) in sites.items()}
    check_projection(projection, source)
    if not sites:
        return {"status": "NO_OPEN_SITES", "choices": {}}
    model = cp_model.CpModel()
    intervals = {}
    valu, times_sum, choices, starts = [], [], {}, {}
    for address, (_, alternatives, deadline) in sites.items():
        choice = {form: model.new_bool_var(f"{address}/{form}") for form in alternatives}
        choices[address] = choice
        model.add_exactly_one(choice.values())
        for form, (ops, end) in alternatives.items():
            timing = {op["id"]: model.new_int_var(0, deadline, "") for op in ops}
            starts[address, form] = timing
            for op in ops:
                tick = timing[op["id"]]
                engine = op["engine"]
                intervals.setdefault(engine, []).append(
                    (model.new_optional_fixed_size_interval_var(tick, 1, choice[form], ""), 1)
                )
                for pred in op["preds"]:
                    ready = timing[pred] + 1 if pred in timing else projection["ready"][pred]
                    model.add(tick >= ready).only_enforce_if(choice[form])
                if engine == "valu":
                    valu.append(choice[form])
                if form == "a":
                    model.add_hint(tick, projection["source_times"][op["id"]])
            model.add_hint(choice[form], int(form == "a"))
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
        addr: (form, {i: solver.value(var) for i, var in starts[addr, form].items()})
        for addr, form in picks.items()
    }
    check_projection(projection, placements)
    return {
        "status": solver.status_name(status), "choices": picks,
        "objective": solver.objective_value, "objective_lower": solver.best_objective_bound,
    }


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
    parser.add_argument("--execution-contract", default="graded", choices=("graded", "per-yield-wrapped"))
    args = parser.parse_args()
    if not math.isfinite(args.deterministic_time) or args.deterministic_time < 0:
        parser.error("--deterministic-time must be finite and nonnegative")
    args.out.mkdir(parents=True, exist_ok=True)
    plan = json.loads(args.plan.read_text())
    rounds, groups, height = (plan[key] for key in ("rounds", "groups", "forest_height"))
    access = expand_plan(plan, rounds, groups, height)
    options = plan["build_options"] | {"execution_contract": args.execution_contract}
    if options.get("address_forms"):
        parser.error("expected a baseline without preselected address forms")

    def build(opts, path):
        instrs, stats = build_kernel_with_args(
            emission_plan=access, output_json=str(path), verbose=False, **opts
        )
        if stats["budget_exceeded"]:
            raise ValueError("measured kernel exceeds scratch")
        params = {
            "instrs": instrs, "forest_height": height, "batch_size": groups * 8,
            "rounds": rounds, "values_only": opts.get("values_only", True),
        }
        return simulate(params), stats, instrs

    with tempfile.TemporaryDirectory(dir=args.out) as tmp:
        baseline_path = Path(tmp) / "baseline.ssa.json"
        baseline = build(options, baseline_path)
        source = json.loads(baseline_path.read_text())
    measured = [dict(source="baseline", cycles=baseline[0], peak=baseline[1]["peak_live"])]
    projection = project(source)
    winner = options
    winner_score = baseline[0]
    scored = {}
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        for objective in ("valu", "earliest"):
            selected = pool.apply(solve_projection, (projection, objective, args.deterministic_time))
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
            if cycles < winner_score:
                winner, winner_score = opts, cycles
    verified, _, instrs = build(winner, args.out / "winner.ssa.json")
    if verified != winner_score:
        raise RuntimeError("winning measured score did not reproduce")
    save_kernel_to_json(instrs, args.out / "winner.kernel.json", height, groups * 8, rounds, 123,
                        values_only=winner.get("values_only", True))
    (args.out / "winner-plan.json").write_text(json.dumps(plan | {
        "address_forms": winner.get("address_forms"), "build_options": winner,
    }, indent=2) + "\n")
    result = dict(open_sites=len(projection["sites"]), baseline=baseline[0], winner=verified, trials=measured)
    (args.out / "search.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"{len(projection['sites'])} address sites, verified {baseline[0]} to {verified} simulator cycles.")


if __name__ == "__main__":
    main()
