"""Compare materialized raw and C5-adjusted gather representations for one heap level."""

import argparse
import json
import multiprocessing
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import args_to_build_kwargs, build_kernel_with_args, address_form_key
from scripts.address_forms_producer import implements, rematch_packet_addresses
from solver.count_bounds.replay import ReplayFailure, replay
from solver.emission_plan import expand_plan
from verification.ssa_equivalence import EquivalenceError, check_temporal_equivalence


def unplaced_graph(args, path):
    from scheduler_rs import build_tick_tock_kernel_ssa

    kwargs = args_to_build_kwargs(**dict(args, output_json=str(path)))
    build_tick_tock_kernel_ssa(**dict(kwargs, emit_only=True, verbose=False))
    return json.loads(path.read_text())


def search(rows, options, depth, work, forest_height, budget=2):
    """Hold every other choice fixed, rediscover packet identities, and score the feasible forks."""
    import scheduler_rs

    if not 0 < depth <= forest_height or 1 << depth < 8:
        raise ValueError("comparison needs a complete nonroot heap level with at least one vector")
    batch = 8 * len(rows[0])
    rounds = len(rows)
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    forms = {address_form_key(k): v for k, v in (options.get("address_forms") or {}).items()}
    original = {}
    seed_ssa = None
    results = []
    best_score = None
    winner = None
    bound_options = ("pure_cse_signature", "route_lane_site", "route_lane_sites", "shared_route")
    common = dict(options)
    source_depth = common.pop("encoded_gather_depth", None)
    source_tree = common.pop("encoded_gather_in_place", False)
    choices = {
        "raw": {},
        "values": {"encoded_gather_depth": depth},
        "tree": {"encoded_gather_depth": depth, "encoded_gather_in_place": True},
    }
    if source_depth is None:
        seed_label = "raw"
    elif source_depth == depth:
        seed_label = "tree" if source_tree else "values"
    else:
        seed_label = "seed"
        choices[seed_label] = {"encoded_gather_depth": source_depth, "encoded_gather_in_place": source_tree}
    if type(budget) is not int or budget < 0:
        raise ValueError("encoded gather proposal budget must be nonnegative")
    queue = [seed_label]
    selection = {}
    while queue:
        name = queue.pop(0)
        is_seed = name == seed_label
        # Packed-address VRegs identify a single graph. Reattach each seed choice
        # to the uniquely matched round/group on the new graph.
        if not is_seed and any(options.get(key) is not None for key in bound_options):
            results.append({"encoding": name, "unresolved": "graph-bound selection has no correspondence proof"})
            continue
        if not is_seed and name == "values" and 1 << depth > batch:
            results.append({"encoding": name, "refused": "adjusted table exceeds the values allocation"})
            continue
        trial = dict(common, **choices[name])
        args = dict(
            trial, batch_size=batch, forest_height=forest_height, rounds=rounds, emission_plan=rows, verbose=False
        )
        if forms:
            discovery = work / f"{name}.discovery.ssa.json"
            discovery_args = dict(args, address_forms={})
            try:
                data = unplaced_graph(discovery_args, discovery)
                original, encoding, mapped = rematch_packet_addresses(data, forms if is_seed else None, original)
            except (scheduler_rs.ScratchBudgetExceeded, ValueError) as exc:
                if is_seed:
                    raise
                results.append({"encoding": name, "unresolved": str(exc)})
                continue
            trial.update(mapped)
            args.update(mapped)
        ssa = work / f"{name}.ssa.json"
        try:
            ins, stats = build_kernel_with_args(output_json=str(ssa), **args)
        except scheduler_rs.ScratchBudgetExceeded as exc:
            if is_seed:
                raise
            results.append({"encoding": name, "refused": "scratch budget exceeded", "details": str(exc)})
            continue
        except ValueError as exc:
            if is_seed:
                raise
            results.append({"encoding": name, "refused": str(exc)})
            continue
        if forms:
            try:
                implements(ssa, encoding, data)
            except ValueError as exc:
                if is_seed:
                    raise
                results.append({"encoding": name, "unresolved": str(exc)})
                continue
        graph = json.loads(ssa.read_text())
        values_only = graph["run_options"]["values_only"]
        kernel = work / f"{name}.kernel.json"
        save_kernel_to_json(ins, str(kernel), forest_height, batch, rounds, 123, values_only=values_only)
        try:
            score = replay(kernel, ssa)
            if is_seed:
                seed_ssa = graph
                from scripts.encoded_gather_providers import discover, rank

                unplaced = unplaced_graph(args, work / "seed.unplaced.json")
                problem, selection = discover(unplaced, unplaced["raw_gather_consumers"], depth, batch, seed_label)
                if problem is None:
                    selection["pending"] = [key for key in choices if key != seed_label]
                else:
                    # Native and Python OR-Tools binaries need separate processes.
                    with multiprocessing.get_context("spawn").Pool(1) as pool:
                        selection.update(pool.apply(rank, (problem, seed_label, budget)))
                    queue.extend(selection["selected"])
            else:
                comparisons = check_temporal_equivalence(
                    seed_ssa, graph, values_only=values_only, shape=(rounds, batch, forest_height)
                )
                frame = [comparison.verdict for comparison in comparisons]
                if any(not comparison.ok for comparison in comparisons):
                    results.append({"encoding": name, "temporal_frame": frame})
                    continue
                score["temporal_frame"] = frame
        except (EquivalenceError, ReplayFailure) as exc:
            if is_seed:
                raise
            results.append({"encoding": name, "unresolved": str(exc)})
            continue
        record = {
            "encoding": name,
            **score,
            "peak": stats["peak_live"],
            "slots": {
                e: sum(len(bundle.get(e, ())) for bundle in ins) for e in ("alu", "valu", "load", "store", "flow")
            },
            "packet_banks": dict(stats["transform_sites"]).get("packet-grandchild-bank", 0),
        }
        results.append(record)
        if best_score is None or record["cycles"] < best_score:
            best_score, winner = record["cycles"], trial
    return winner, {
        "depth": depth,
        "seed_cycles": results[0]["cycles"],
        "best_cycles": best_score,
        "encodings": results,
        "provider_model": selection,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plan", required=True, type=Path)
    ap.add_argument("--depth", required=True, type=int)
    ap.add_argument("--budget", type=int, default=2, help="maximum nonseed covers to materialize")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument(
        "--address-seed", type=Path, help="use an independently graded seed's address map and execution contract"
    )
    args = ap.parse_args()
    plan = json.loads(args.plan.read_text())
    options = dict(plan["build_options"])
    if args.address_seed:
        run = json.loads(args.address_seed.read_text())["run_options"]
        options.update(address_forms=run["address_forms"], execution_contract=run["execution_contract"])
    rows = expand_plan(plan, plan["rounds"], plan["groups"], plan["forest_height"])
    winner, report = search(rows, options, args.depth, args.out, plan["forest_height"], args.budget)
    (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    saved = dict(plan, build_options=winner)
    for field in ("address_forms", "encoded_gather_depth", "encoded_gather_in_place", "execution_contract"):
        if field in winner:
            saved[field] = winner[field]
        else:
            saved.pop(field, None)
    (args.out / "winner-plan.json").write_text(json.dumps(saved, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
