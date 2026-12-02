"""Select two-bit packet-address bias forms under a shared setup charge."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import multiprocessing
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.emission_memory_choices import PACKET_ADDRESS_FULL_BIAS
from solver.count_bounds.providers import Port, Problem, Provider, Setup, Work, solve
from solver.emission_plan import expand_plan

ENGINES = ("alu", "valu", "load", "store", "flow")


def gather_addresses(schedule):
    """Identify full-group gather address definitions directly from lowered source SSA."""
    ops = {op["id"]: op for op in schedule["ssa_ops"]}
    direct = {op["id"]: op for op in schedule["ops"]}
    gathers = defaultdict(list)
    for op in ops.values():
        region = op.get("region") or {}
        if op["opcode"] == "vload" and region.get("group") is not None:
            gathers[region.get("round"), region["group"]].append(op)
    result = {}
    for key, loads in gathers.items():
        if len(loads) != 8 or any(len(op["dep_ids"]) != 1 for op in loads):
            continue
        parents = {op["dep_ids"][0] for op in loads}
        if len(parents) == 1:
            (parent,) = parents
            if ops[parent]["opcode"] == "multiply_add":
                result[key] = parent
    return ops, direct, result


def proposals(schedule):
    ops, direct, addresses = gather_addresses(schedule)
    counts = Counter(op["engine"] for op in direct.values())
    proofs, names, ports, providers, baseline, setups = {}, {}, [], [], [], {}
    users = Counter(i for op in ops.values() for i in op["dep_ids"])
    for site, last in sorted(addresses.items()):
        rnd, group = site
        top = ops[last]
        prior = [i for i in top["dep_ids"] if ops[i]["opcode"] == "multiply_add"]
        if len(prior) != 1 or users[prior[0]] != 1:
            continue
        prefix = prior[0]
        prefix_region, region = ops[prefix].get("region") or {}, top.get("region") or {}
        if prefix_region != region or (region.get("round"), region.get("group")) != site:
            continue
        carried = [i for i in ops[prefix]["dep_ids"] if ops[i]["opcode"] == "multiply_add"]
        bias = [i for i in ops[prefix]["dep_ids"] if ops[i]["opcode"] == "vselect"]
        if len(carried) != 1 or len(bias) != 1 or users[bias[0]] != 1:
            continue
        carried_region = ops[carried[0]].get("region") or {}
        if (
            carried_region.get("group") != group
            or carried_region.get("round") != rnd - 2
            or carried_region.get("depth") != region.get("depth", 0) - 2
        ):
            continue
        cover = (last, prefix, bias[0])
        if any(i not in direct or direct[i]["engine"] != ops[i]["engine"] for i in cover):
            continue
        counts.subtract(ops[i]["engine"] for i in cover)
        output = Port(f"packet-address:{rnd}:{group}", "index-backed-u32-vector")
        normal, full, setup = f"{rnd}:{group}/native", f"{rnd}:{group}/full", f"{rnd}/bias"
        ports.append(output)
        baseline.append(normal)
        providers.extend(
            (
                Provider(normal, (), (output,), Work(valu=2, flow=1)),
                Provider(full, (), (output,), Work(valu=1, flow=3), (setup,)),
            )
        )
        # Two extra offset operands use independent const materialization,
        # scalar rebasing and broadcasts. Existing base and product are shared.
        setups[setup] = Setup(setup, Work(alu=2, valu=2, load=2))
        proofs[site] = cover
        names[full] = site
    background = Work(**{e: counts[e] for e in ENGINES})
    return (
        Problem((), tuple(ports), tuple(providers), tuple(baseline), tuple(setups.values()), background),
        names,
        proofs,
    )


def pinned_flow(schedule, motifs, tie_limit, *, pin_valu=False):
    """Rank covers against the source FLOW calendar with biased operands free."""
    from ortools.sat.python import cp_model
    from problem import SLOT_LIMITS

    ops = {op["id"]: op for op in schedule["ssa_ops"]}
    definitions = {op["dest"]: op for op in ops.values() if op.get("dest")}
    lowered = schedule["ops"]
    deadlines = {}
    for op in ops.values():
        if op["opcode"] != "vload":
            continue
        for pred in op["dep_ids"]:
            deadlines[pred] = min(op["cycle"], deadlines.get(pred, op["cycle"]))
    old_cycles = {ops[select]["cycle"] for _, _, select in motifs.values()}
    pinned = {op["cycle"] for op in lowered if op["engine"] == "flow"} - old_cycles
    horizon = max(op["cycle"] for op in lowered)
    free = sorted(set(range(horizon + 1)) - pinned)

    def predicate(node):
        vid = node["srcs"][0]["VReg"]["id"]
        src = definitions[f"v{vid}_v"]
        shifted = schedule.get("shifted_alu_cycles", {}).get(str(src["id"]), ())
        return max(shifted, default=src["cycle"]) + 1

    model = cp_model.CpModel()
    demands, valu, released = defaultdict(list), defaultdict(list), defaultdict(list)
    valu_occupancy = Counter(op["cycle"] for op in lowered if op["engine"] == "valu")
    choose = {}
    for site, (last, prefix, select) in motifs.items():
        pick = choose[site] = model.new_bool_var("")
        demands[ops[select]["cycle"]].append(pick.Not())
        a, b = predicate(ops[select]), predicate(ops[last])
        end = deadlines[last] - 2  # one tick for the FMA and one before LOAD
        options = []
        if pin_valu:
            ready = predicate(ops[prefix])
            fma = {t: model.new_bool_var("") for t in range(max(ready, max(a, b) + 1), end + 2)}
            model.add(sum(fma.values()) == pick)
            for tick, issued in fma.items():
                valu[tick].append(issued)
            for i in (prefix, last):
                released[ops[i]["cycle"]].append(pick)
        # Both predicate orderings give an optimistic screen. The materializer
        # uses the normal low-bit-first tree and rebuilds the entire calendar.
        for early, late in ((a, b), (b, a)):
            for final in free:
                if not max(early + 2, late) <= final <= end:
                    continue
                earlier = [t for t in free if early <= t < final]
                for j, first in enumerate(earlier):
                    for second in earlier[j + 1 :]:
                        ready = model.new_bool_var("")
                        options.append(ready)
                        if pin_valu:
                            model.add(sum(issue for tick, issue in fma.items() if tick > final) >= ready)
                        for tick in (first, second, final):
                            demands[tick].append(ready)
        model.add(sum(options) == pick)
    for used in demands.values():
        model.add_at_most_one(used)
    for tick, issued in valu.items():
        model.add(valu_occupancy[tick] + sum(issued) - sum(released[tick]) <= SLOT_LIMITS["valu"])
    count = sum(choose.values())
    model.maximize(count)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 1
    status = solver.solve(model)
    result = {"status": solver.status_name(status), "sets": [], "bound": None}
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return result
    result["bound"] = solver.best_objective_bound
    result["count"] = int(solver.objective_value)
    if not result["count"]:
        return result
    if status == cp_model.OPTIMAL:
        model.add(count == result["count"])
        model.clear_objective()
    while status in (cp_model.OPTIMAL, cp_model.FEASIBLE) and len(result["sets"]) < tie_limit:
        active = tuple(sorted(site for site, pick in choose.items() if solver.value(pick)))
        result["sets"].append(active)
        model.add_bool_or([pick.Not() if site in active else pick for site, pick in choose.items()])
        if result["status"] != "OPTIMAL" or len(result["sets"]) == tie_limit:
            break
        status = solver.solve(model)
    return result


def verify_shape(schedule, expected):
    ops, _, addresses = gather_addresses(schedule)
    for site in expected:
        final = ops.get(addresses.get(tuple(site)), {})
        choices = [ops[p] for p in final.get("dep_ids", ()) if ops[p]["opcode"] == "vselect"]
        if len(choices) != 1 or sum(ops[i]["opcode"] == "vselect" for i in choices[0]["dep_ids"]) != 2:
            raise ValueError(f"full address bias did not materialize at {site}")


def search(plan, folder, tie_limit):
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import build_kernel_with_args
    from scheduler_rs import ScratchBudgetExceeded
    from solver.count_bounds.replay import ReplayFailure, simulate

    shape = {key: plan[key] for key in ("forest_height", "rounds", "groups")}
    rows = expand_plan(plan, shape["rounds"], shape["groups"], shape["forest_height"])
    options = plan["build_options"]
    if options.get(PACKET_ADDRESS_FULL_BIAS):
        raise ValueError("expected a seed without full bias")
    folder.mkdir(parents=True, exist_ok=True)

    def build(path, trial):
        instrs, stats = build_kernel_with_args(emission_plan=rows, verbose=False, output_json=str(path), **trial)
        if stats["budget_exceeded"]:
            raise ValueError("scratch budget exceeded")
        model = {k: shape[k] for k in ("forest_height", "rounds")} | {
            "instrs": instrs,
            "batch_size": 8 * shape["groups"],
            "values_only": trial.get("values_only", True),
        }
        score = simulate(model)
        return score, stats["peak_live"], instrs

    measured = []
    with TemporaryDirectory(dir=folder) as scratch:
        capture = Path(scratch) / "candidate.json"
        best, peak, _ = build(capture, options)
        winner = options
        source = json.loads(capture.read_text())
        measured.append({"cycles": best, "peak": peak, "sites": []})
        problem, names, motifs = proposals(source)
        with multiprocessing.get_context("spawn").Pool(1) as pool:
            result = pool.apply(solve, (problem,), {"tie_limit": tie_limit})
            window = pool.apply(pinned_flow, (source, motifs, tie_limit)) if motifs else {}
            anchored_window = pool.apply(pinned_flow, (source, motifs, tie_limit), {"pin_valu": True}) if motifs else {}
        coarse = [tuple(sorted(names[name] for name in cover if name in names)) for cover in result["covers"]]
        for sites in dict.fromkeys([*window.get("sets", []), *coarse]):
            if not sites:
                continue
            trial = options | {PACKET_ADDRESS_FULL_BIAS: sites}
            try:
                score, peak, _ = build(capture, trial)
                verify_shape(json.loads(capture.read_text()), sites)
            except (ValueError, ReplayFailure, ScratchBudgetExceeded) as exc:
                measured.append({"sites": sites, "refused": str(exc)})
                continue
            measured.append({"cycles": score, "peak": peak, "sites": sites})
            if score < best:
                best, winner = score, trial
    score, _, instrs = build(folder / "winner.ssa.json", winner)
    if score != best:
        raise RuntimeError("winning kernel did not reproduce")
    save_kernel_to_json(
        instrs, folder / "winner.kernel.json", shape["forest_height"], 8 * shape["groups"], shape["rounds"], 123
    )
    selected = winner.get(PACKET_ADDRESS_FULL_BIAS)
    (folder / "winner-plan.json").write_text(
        json.dumps(plan | {PACKET_ADDRESS_FULL_BIAS: selected, "build_options": winner}, indent=2) + "\n"
    )
    return result | {
        "recognized_sites": len(motifs),
        "pinned_flow": window,
        "pinned_flow_and_valu": anchored_window,
        "measured": measured,
        "winner": score,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--ties", type=int, default=4)
    args = parser.parse_args()
    if args.ties < 1:
        parser.error("--ties must be positive")
    report = search(json.loads(args.plan.read_text()), args.out, args.ties)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
