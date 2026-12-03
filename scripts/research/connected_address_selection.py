"""Pick native two-bit packet address forms with typed Stage 1 providers."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
from itertools import product
import hashlib
import json
from pathlib import Path

from problem import SLOT_LIMITS
from scripts.compose_packet_choices import write
from solver.count_bounds.providers import (
    PathEnvelope,
    Port,
    Problem,
    Provider,
    Scenario,
    SelectionBound,
    SelectionCost,
    Work,
)

ENGINES = ("alu", "valu", "load", "store", "flow")
CAPACITY = (SLOT_LIMITS["alu"] + 8 * SLOT_LIMITS["valu"], *(SLOT_LIMITS[e] for e in ENGINES[2:]))
BASIC = Work(valu=2, flow=1)
FULL = Work(valu=1, flow=3)
SITE_OPTION = "packet_address_full_bias_sites"
WINDOW = 32


def fingerprint(seed):
    return hashlib.sha256(json.dumps(seed, sort_keys=True).encode()).hexdigest()


def with_sites(seed, sites):
    options = sorted([list(site) for site in sites])
    plan = seed | {SITE_OPTION: options, "build_options": seed["build_options"] | {SITE_OPTION: options}}
    plan.pop("incumbent", None)
    return plan


def kwargs(plan):
    from solver.emission_plan import expand_plan

    height, batch, rounds = plan["forest_height"], plan["groups"] * 8, plan["rounds"]
    options = plan["build_options"] | {"forest_height": height, "batch_size": batch, "rounds": rounds}
    return options | {"emission_plan": expand_plan(plan, rounds, batch // 8, height)}


def resolve_seed(seed, out):
    """Freeze the older three-bit choices before fitting two-bit forms."""
    from scripts.research.greedy_neighbourhood import resolve_address_encoding

    pin = seed.get("incumbent") or {}
    if not pin.get("address_encoding") or seed["build_options"].get("address_forms"):
        return seed
    options = kwargs(seed)
    emission = options.pop("emission_plan")
    forms, requested = resolve_address_encoding(
        emission, options, out / "seed-address-baseline.ssa.json", pin["address_encoding"]
    )
    mapping = forms.get("address_forms", {})
    if sum(form != "a" for form in mapping.values()) != requested:
        raise ValueError("the seed's three-bit address forms did not all resolve")
    options = seed["build_options"] | {"address_forms": {str(key): form for key, form in mapping.items()}}
    return seed | {"build_options": options}


def check_pin(seed, control):
    if pin := seed.get("incumbent"):
        if control["cycles"] != pin["cycles"] or control["instr_sha256"] != pin["instr_sha256"]:
            raise ValueError(f"paired control missed the seed pin: {control['cycles']}, {control['instr_sha256']}")


def build(plan, out, tag, *, verify=False):
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import build_kernel_with_args
    from solver.count_bounds.replay import simulate_samples
    from verification.kernel_dataflow import check

    ssa_path = out / f"{tag}.ssa.json"
    args = kwargs(plan)
    instrs, stats = build_kernel_with_args(**args, verbose=False, output_json=str(ssa_path))
    if stats["budget_exceeded"]:
        raise ValueError(f"{tag}: native allocation exceeded the scratch budget")
    counts = Work(**{e: sum(len(b.get(e, ())) for b in instrs) for e in ENGINES})
    row = {"issues": asdict(counts), "scratch_peak": stats["peak_live"]}
    if verify:
        schedule = json.loads(ssa_path.read_text())
        if sorted(schedule["run_options"].get(SITE_OPTION) or []) != sorted(args.get(SITE_OPTION) or []):
            raise ValueError(f"{tag}: emitted address-form sites differ from the requested plan")
        report = check({"instrs": instrs}, schedule)
        if not report.ok:
            raise ValueError(f"{tag}: dataflow replay failed: {report}")
        shape = args["forest_height"], args["batch_size"], args["rounds"]
        sample = simulate_samples(
            dict(zip(("forest_height", "batch_size", "rounds"), shape))
            | {
                "instrs": instrs,
                "values_only": args["values_only"],
            }
        )
        save_kernel_to_json(instrs, str(out / f"{tag}.kernel.json"), *shape, 123, values_only=args["values_only"])
        listing = json.dumps(instrs, separators=(",", ":"), ensure_ascii=True).encode()
        row |= {
            "cycles": sample["cycles"],
            "samples": sample["samples"],
            "dataflow_proved": True,
            "instr_sha256": hashlib.sha256(listing).hexdigest(),
        }
    return row


def work_counts(total, basic_count, full_count):
    return Work(**{e: total[e] - basic_count * getattr(BASIC, e) - full_count * getattr(FULL, e) for e in ENGINES})


def mode(count, available):
    if not count:
        return "off"
    return "all" if count == available else "some"


def by_round(sites):
    groups = defaultdict(list)
    for site in sorted(map(tuple, sites)):
        groups[site[0]].append(site)
    return dict(groups)


def mode_id(round_, name):
    return f"setup:{round_}:{name}"


def site_id(site, full):
    return f"address:{site[0]}:{site[1]}:{'full' if full else 'basic'}"


def local_flow(schedule, sites):
    """Estimate issue pressure using the BASIC schedule's packet-load windows."""
    windows = {}
    flow = Counter(op["cycle"] // WINDOW for op in schedule["ops"] if op["engine"] == "flow")
    eligible = set(sites)
    for op in schedule["ssa_ops"]:
        location = op.get("source_info") or {}
        key = location.get("round"), location.get("group")
        if key in eligible and op["opcode"] == "vload" and op["cycle"] >= 0:
            windows[key] = min(windows.get(key, op["cycle"]), op["cycle"])
    if windows.keys() != eligible:
        raise ValueError(f"eligible sites missing native packet loads: {sorted(eligible - windows.keys())}")
    return [
        {"site": site, "window": cycle // WINDOW, "flow": flow[cycle // WINDOW]}
        for site, cycle in sorted(windows.items())
    ]


def collect(seed, out):
    from scripts.emission_encoded_gather_choices import unplaced_graph

    seed_hash = fingerprint(seed)
    seed = resolve_seed(seed, out)
    check_pin(seed, build(seed, out, "collect-control", verify=True))
    write(out / "resolved-seed.json", seed)
    basic = with_sites(seed, ())
    graph = unplaced_graph(kwargs(basic), out / "basic-unplaced.ssa.json")
    groups = by_round(graph["packet_address_full_bias_candidates"])
    sites = [site for batch in groups.values() for site in batch]
    if not sites:
        raise ValueError("the compiler discovered no legal connected two-bit carry sites")
    off = build(basic, out, "basic")
    schedule = json.loads((out / "basic.ssa.json").read_text())
    flow_rows = local_flow(schedule, sites)
    probes = []
    modes = [
        (("off", []), ("all", batch)) if len(batch) == 1 else (("off", []), ("some", batch[:1]), ("all", batch))
        for batch in groups.values()
    ]
    for pattern in product(*modes):
        names = [name for name, _ in pattern]
        selected = [site for _, batch in pattern for site in batch]
        row = build(with_sites(seed, selected), out, "setup-" + "-".join(names)) if selected else off
        work = work_counts(row["issues"], len(sites) - len(selected), len(selected))
        if any(v < 0 for v in asdict(work).values()):
            raise ValueError(f"negative residual work for activation {names}")
        probes.append({"modes": names, "probe_sites": selected, "issues": row["issues"], "residual": asdict(work)})
    reduced = [site for batch in groups.values() for site in dict.fromkeys((batch[0], batch[-1]))]
    oracle = []
    for i, choices in enumerate(product((False, True), repeat=len(reduced))):
        selected = [site for site, full in zip(reduced, choices) if full]
        row = build(with_sites(seed, selected), out, f"oracle-{i}") if selected else off
        oracle.append({"sites": selected, "issues": row["issues"]})
    write(
        out / "profile.json",
        {
            "sites": sites,
            "probes": probes,
            "local_flow": flow_rows,
            "reduced": reduced,
            "oracle": oracle,
            "seed_sha256": seed_hash,
            "resolved_seed_sha256": fingerprint(seed),
            "compiler_revision": schedule["git_sha"],
        },
    )


def model_from_profile(profile):
    groups = by_round(profile["sites"])
    ports, providers, baseline, bounds = [], [], [], []
    for round_, sites in groups.items():
        for site in sites:
            port = Port(f"address:{site[0]}:{site[1]}", "v8:u32:packet-address")
            ports.append(port)
            baseline.append(site_id(site, False))
            providers.extend(
                (Provider(site_id(site, False), (), (port,), BASIC), Provider(site_id(site, True), (), (port,), FULL))
            )
        port = Port(f"setup:{round_}", "native:round-setup-state")
        ports.append(port)
        baseline.append(mode_id(round_, "off"))
        weights = tuple((site_id(site, True), 1) for site in sites)
        spans = [("off", 0, 0), ("all", len(sites), len(sites))]
        if len(sites) > 1:
            spans.append(("some", 1, len(sites) - 1))
        for name, lo, hi in spans:
            ident = mode_id(round_, name)
            providers.append(Provider(ident, (), (port,), Work()))
            bounds.append(SelectionBound(ident, weights, minimum=lo, maximum=hi, when=(ident,)))
    charges = tuple((provider.id, provider.work) for provider in providers)
    scenarios = tuple(
        Scenario(
            "/".join(row["modes"]),
            charges,
            background=Work(**row["residual"]),
            requires=tuple(mode_id(round_, name) for round_, name in zip(groups, row["modes"], strict=True)),
        )
        for row in profile["probes"]
    )
    pressure = defaultdict(list)
    flow = {}
    for row in profile["local_flow"]:
        pressure[row["window"]].append((site_id(row["site"], True), FULL.flow - BASIC.flow))
        flow[row["window"]] = row["flow"]
    costs = tuple(SelectionCost(str(w), tuple(members), flow[w]) for w, members in sorted(pressure.items()))
    return (
        Problem((), tuple(ports), tuple(providers), tuple(baseline)),
        PathEnvelope(scenarios, True),
        tuple(bounds),
        costs,
    )


def chosen_sites(cover, profile):
    return [site for site in profile["sites"] if site_id(site, True) in cover]


def floor(issues):
    work = Work(**issues).resources()
    return max((n + cap - 1) // cap for n, cap in zip(work, CAPACITY, strict=True))


def projected_counts(profile, sites):
    groups = by_round(profile["sites"])
    selected = Counter(round_ for round_, _ in sites)
    modes = [mode(selected[round_], len(group)) for round_, group in groups.items()]
    residual = next(row["residual"] for row in profile["probes"] if row["modes"] == modes)
    n_full = len(sites)
    n_basic = len(profile["sites"]) - n_full
    return {e: residual[e] + n_basic * getattr(BASIC, e) + n_full * getattr(FULL, e) for e in ENGINES}


def run_solver(seed, out, dtime, top):
    from solver.count_bounds.providers import solve

    profile = json.loads((out / "profile.json").read_text())
    if fingerprint(seed) != profile["seed_sha256"]:
        raise ValueError("the profiled seed differs from --seed")
    problem, paths, bounds, costs = model_from_profile(profile)
    reduced = set(map(tuple, profile["reduced"]))
    fix = SelectionBound(
        "oracle", tuple((site_id(site, True), 1) for site in profile["sites"] if tuple(site) not in reduced), maximum=0
    )
    check = solve(problem, paths=paths, selection_bounds=(*bounds, fix), tie_limit=1, deterministic_time=dtime)
    expected = min(floor(row["issues"]) for row in profile["oracle"])
    chosen = [
        row
        for row in profile["oracle"]
        if check["covers"] and row["sites"] == chosen_sites(check["covers"][0], profile)
    ]
    if (
        check["status"] != "OPTIMAL"
        or not check["path_coverage_complete"]
        or check["objective"] != expected
        or not chosen
        or floor(chosen[0]["issues"]) != expected
    ):
        raise ValueError(
            f"reduced Stage 1 optimum did not replay against exhaustive native covers: {check['status']}, {expected}"
        )
    reduced_profile_errors = [
        row["sites"]
        for row in profile["oracle"]
        if Work(**row["issues"]).resources() != Work(**projected_counts(profile, row["sites"])).resources()
    ]
    rankings, candidates = {}, []
    for ranking in ("pooled", "window"):
        result = solve(
            problem,
            paths=paths,
            selection_bounds=bounds,
            selection_costs=costs,
            cost_first=ranking == "window",
            tie_limit=top,
            deterministic_time=dtime,
        )
        if result["status"] != "OPTIMAL" or not result["path_coverage_complete"]:
            raise ValueError(f"{ranking} Stage 1 optimum or setup coverage is unresolved: {result['status']}")
        rankings[ranking] = result
        for cover in result["covers"]:
            sites = chosen_sites(cover, profile)
            if not any(candidate["sites"] == sites for candidate in candidates):
                candidates.append({"ranking": ranking, "sites": sites})
    write(
        out / "decision.json",
        {
            "rankings": rankings,
            "reduced_solver": check,
            "reduced_native_floor": expected,
            "reduced_profile_mismatches": reduced_profile_errors,
            "seed_sha256": profile["seed_sha256"],
            "deterministic_budget_per_solve": dtime,
            "candidates": candidates,
        },
    )


def evaluate(seed, out):
    decision = json.loads((out / "decision.json").read_text())
    if fingerprint(seed) != decision["seed_sha256"]:
        raise ValueError("the selected plan was solved against a different seed")
    profile = json.loads((out / "profile.json").read_text())
    seed = json.loads((out / "resolved-seed.json").read_text())
    if fingerprint(seed) != profile["resolved_seed_sha256"]:
        raise ValueError("the resolved seed differs from the profiled native options")
    control = build(seed, out, "control", verify=True)
    check_pin(seed, control)
    fixed_options = json.loads((out / "control.ssa.json").read_text())["run_options"]
    fixed_options.pop(SITE_OPTION, None)
    rows = []
    for i, candidate in enumerate(decision["candidates"]):
        sites = candidate["sites"]
        tag = f"pick-{i}"
        plan = with_sites(seed, sites)
        write(out / f"{tag}-plan.json", plan)
        row = build(plan, out, tag, verify=True)
        options = json.loads((out / f"{tag}.ssa.json").read_text())["run_options"]
        options.pop(SITE_OPTION, None)
        if options != fixed_options:
            different = {
                key for key in options.keys() | fixed_options.keys() if options.get(key) != fixed_options.get(key)
            }
            raise ValueError(f"{tag}: fixed native settings differ from control: {sorted(different)}")
        projected = projected_counts(profile, sites)
        rows.append(
            row
            | {
                "tag": tag,
                "sites": sites,
                "ranking": candidate["ranking"],
                "native_work_floor": floor(row["issues"]),
                "projected_issues": projected,
                "projected_work_floor": floor(projected),
            }
        )
    write(out / "measurements.json", {"control": control, "picks": rows})
    print(json.dumps({"control": control["cycles"], "picks": [row["cycles"] for row in rows]}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("collect", "solve", "evaluate"))
    parser.add_argument("--seed", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--deterministic-time", type=float, default=10.0)
    parser.add_argument("--top", type=int, default=4)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    seed = json.loads(args.seed.read_text())
    if args.phase == "solve":
        run_solver(seed, args.out, args.deterministic_time, args.top)
    elif args.phase == "collect":
        collect(seed, args.out)
    else:
        evaluate(seed, args.out)


if __name__ == "__main__":
    main()
