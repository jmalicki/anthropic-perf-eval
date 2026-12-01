"""Compare materialized raw and C5-adjusted gather representations for one heap level."""
import argparse
import json
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.address_forms_producer import implements, match_sites, materialise
from solver.count_bounds.replay import replay
from solver.emission_plan import expand_plan


def _packet_sites(data):
    result = {}
    for site in match_sites(data):
        key = (site["region"]["round"], site["region"]["group"])
        if key in result:
            raise ValueError(f"ambiguous packet address identity {key}")
        result[key] = site
    return result


def search(rows, options, depth, work, forest_height):
    """Hold every other choice fixed, rediscover packet identities, and score the feasible forks."""
    import scheduler_rs
    if not 0 < depth <= forest_height or 1 << depth < 8:
        raise ValueError("comparison needs a complete nonroot heap level with at least one vector")
    if options.get("encoded_gather_depth") is not None:
        raise ValueError("encoded gather comparison starts from a raw seed")
    batch = 8 * len(rows[0])
    rounds = len(rows)
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    forms = {int(k):v for k,v in (options.get("address_forms") or {}).items()}
    original = {}
    results = []
    best_score = None
    winner = None
    for name, extra in (("raw", {}), ("values", {"encoded_gather_depth": depth}),
                        ("tree", {"encoded_gather_depth": depth, "encoded_gather_in_place": True})):
        # Packed-address VRegs identify a single graph. Reattach each seed choice
        # to the uniquely matched round/group on the new graph.
        if name == "values" and 1 << depth > batch:
            results.append({"encoding": name, "refused": "adjusted table exceeds the values allocation"})
            continue
        trial = dict(options, **extra)
        args = dict(trial, batch_size=batch, forest_height=forest_height, rounds=rounds,
                    emission_plan=rows, verbose=False)
        if forms:
            discovery = work / f"{name}.discovery.ssa.json"
            # A relaxed schedule here serializes pre-address SSA for structural
            # discovery only. The scored build below uses the original cap.
            discovery_args = dict(args, address_forms={}, scratch_budget_override=8192)
            try:
                build_kernel_with_args(output_json=str(discovery), **discovery_args)
            except ValueError as exc:
                if name == "raw" or "encoded_gather_depth" not in str(exc):
                    raise
                results.append({"encoding": name, "refused": str(exc)})
                continue
            data = json.loads(discovery.read_text())
            sites = _packet_sites(data)
            if name == "raw":
                original = {k:forms[s["dest"]] for k,s in sites.items() if s["dest"] in forms}
                if len(original) != len(forms):
                    raise ValueError("seed address map does not fit its pre-address graph")
            if not original.keys() <= sites.keys():
                results.append({"encoding":name, "refused":"seed packet addresses unavailable"})
                continue
            encoding = {str(sites[k]["address"]):v for k,v in original.items()}
            mapped = materialise(encoding, data)
            trial.update(mapped)
            args.update(mapped)
        ssa = work / f"{name}.ssa.json"
        try:
            ins, stats = build_kernel_with_args(output_json=str(ssa), **args)
        except scheduler_rs.ScratchBudgetExceeded as exc:
            if name == "raw":
                raise
            results.append({"encoding":name, "refused":"scratch budget exceeded", "details":str(exc)})
            continue
        except ValueError as exc:
            if name == "raw" or "encoded_gather_depth" not in str(exc):
                raise
            results.append({"encoding": name, "refused": str(exc)})
            continue
        if forms:
            implements(ssa, encoding, data)
        kernel = work / f"{name}.kernel.json"
        save_kernel_to_json(ins, str(kernel), forest_height, batch, rounds, 123,
                            values_only=json.loads(ssa.read_text())["run_options"]["values_only"])
        record = {"encoding":name, **replay(kernel, ssa), "peak":stats["peak_live"],
                  "slots":{e:sum(len(b.get(e, ())) for b in ins)
                           for e in ("alu","valu","load","store","flow")},
                  "packet_banks":dict(stats["transform_sites"]).get("packet-grandchild-bank",0)}
        results.append(record)
        if best_score is None or record["cycles"] < best_score:
            best_score, winner = record["cycles"], trial
    return winner, {"depth":depth, "seed_cycles":results[0]["cycles"], "best_cycles":best_score,
                    "encodings":results}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plan", required=True, type=Path)
    ap.add_argument("--depth", required=True, type=int)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--address-seed", type=Path,
                    help="use an independently graded seed's address map and execution contract")
    args = ap.parse_args()
    plan = json.loads(args.plan.read_text())
    options = dict(plan["build_options"])
    if args.address_seed:
        run = json.loads(args.address_seed.read_text())["run_options"]
        options.update(address_forms=run["address_forms"], execution_contract=run["execution_contract"])
    rows = expand_plan(plan, plan["rounds"], plan["groups"], plan["forest_height"])
    winner, report = search(rows, options, args.depth, args.out, plan["forest_height"])
    (args.out / "result.json").write_text(json.dumps(report,indent=2)+"\n")
    saved = dict(plan, build_options=winner)
    for field in ("address_forms", "encoded_gather_depth", "encoded_gather_in_place", "execution_contract"):
        if field in winner:
            saved[field] = winner[field]
    (args.out / "winner-plan.json").write_text(json.dumps(saved, indent=2)+"\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
