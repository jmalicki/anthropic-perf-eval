"""Research ablation for scalar readiness in connected packet address selection."""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import replace
from functools import lru_cache
import json
from pathlib import Path
from statistics import median

from problem import SLOT_LIMITS
from scripts.research.connected_address_selection import (
    BASIC,
    CAPACITY,
    ENGINES,
    FULL,
    WINDOW,
    SITE_OPTION,
    build,
    chosen_sites,
    evaluate,
    mode_id,
    model_from_profile,
    site_id,
    with_sites,
)
from scripts.static_bounds import static_makespan_bound
from solver.count_bounds.providers import Port, Provider, SelectionBound, SelectionCost, Work, solve

ARITHMETIC_LANES = CAPACITY[0]


def jread(p):
    return json.loads(p.read_text())


def save(p, obj):
    temp = p.with_suffix(".tmp")
    temp.write_text(json.dumps(obj, indent=2) + "\n")
    temp.replace(p)


def metrics(data):
    counts = Counter((r["cycle"], r["engine"]) for r in data["ops"])
    actual_cycles = data["total_cycles"]
    floors = static_makespan_bound(data, "run")
    bins = Counter()
    for c in range(actual_cycles):
        if counts[c, "valu"] == SLOT_LIMITS["valu"]:
            bins[c // WINDOW] += SLOT_LIMITS["alu"] - counts[c, "alu"]
    flow = floors["rows"]["flow"]
    work = {e: sum(v for (_, eng), v in counts.items() if eng == e) for e in ENGINES}
    return {
        "issues": work,
        "cycles": actual_cycles,
        "flow_reserve": flow["best"]["bound"] - flow["work"],
        "lane_slack": sum(bins.values()),
        "lane_slack_bins": dict(bins),
        "static_bests": {e: row["best"]["bound"] for e, row in floors["rows"].items()},
    }


def probe(plan, out, tag, sites, basic_options):
    """Collect the scheduled resources of one exact graph twin."""
    measured = build(with_sites(plan, sites), out, tag)
    schedule = jread(out / f"{tag}.ssa.json")
    options = schedule["run_options"]
    if options.get(SITE_OPTION) != sites:
        raise ValueError(f"unexpected native sites {sites}")
    if {k: v for k, v in options.items() if k != SITE_OPTION} != basic_options:
        raise ValueError(f"native probe changed an option outside {SITE_OPTION}")
    row = metrics(schedule)
    if row["issues"] != measured["issues"]:
        raise ValueError(f"native issue counts disagree {sites}")
    return row


def holdout_interpolation(sites):
    """Audit the tempting site-timing surrogate before using any group equivalence."""
    by_round = defaultdict(list)
    for row in sites.values():
        by_round[row["site"][0]].append(row)
    rows = []
    for items in by_round.values():
        training = sorted((r for r in items if r["role"] == "training"), key=lambda r: r["packet_issue"])
        times = [r["packet_issue"] for r in training]
        for r in items:
            if r["role"] != "holdout" or "native" not in r:
                continue
            i = bisect_right(times, r["packet_issue"])
            if i == len(times) or times[i] == times[i - 1]:
                continue
            w = (r["packet_issue"] - times[i - 1]) / (times[i] - times[i - 1])
            estimated = round(
                (1 - w) * training[i - 1]["native"]["lane_slack"] + w * training[i]["native"]["lane_slack"]
            )
            actual = r["native"]["lane_slack"]
            rows.append(
                {"site": r["site"], "estimated": estimated, "actual": actual, "abs_error": abs(estimated - actual)}
            )
    return rows


def collect_singletons(prior, out):
    resolved = with_sites(jread(prior / "resolved-seed.json"), ())
    base_ssa = jread(prior / "basic.ssa.json")
    basic_options = {k: v for k, v in base_ssa["run_options"].items() if k != SITE_OPTION}
    site_issues = {}
    for row in base_ssa["ssa_ops"]:
        src = row.get("source_info") or {}
        key = src.get("round"), src.get("group")
        if row["opcode"] == "vload" and row["cycle"] >= 0:
            site_issues[key] = min(site_issues.get(key, row["cycle"]), row["cycle"])
    profile = jread(prior / "profile.json")
    rounds = defaultdict(list)
    for raw in profile["sites"]:
        site = tuple(raw)
        rounds[site[0]].append((site_issues[site], site))
    tab = {}
    for rows in rounds.values():
        rows.sort()
        anchors = sorted({i * (len(rows) - 1) // 4 for i in range(5)})
        checks = [(a + b) // 2 for a, b in zip(anchors, anchors[1:]) if b - a > 1]
        for i, (cy, site) in enumerate(rows):
            tab[",".join(map(str, site))] = {
                "site": list(site),
                "packet_issue": cy,
                "role": "training" if i in anchors else "holdout" if i in checks else "predicted",
            }
    outfile = out / "pilot.json"
    signature = profile["resolved_seed_sha256"]
    output = (
        jread(outfile)
        if outfile.exists()
        else {
            "basic": metrics(base_ssa),
            "sites": tab,
            "native_builds": 0,
            "resolved_seed_sha256": signature,
        }
    )
    if output["resolved_seed_sha256"] != signature:
        raise ValueError("singleton journal belongs to a different resolved plan")
    for row in output["sites"].values():
        if row["role"] == "predicted" or "native" in row:
            continue
        row["native"] = probe(resolved, out, "latest", [row["site"]], basic_options)
        output["native_builds"] += 1
        save(outfile, output)
        print(row["site"], row["role"], row["native"]["cycles"], row["native"]["lane_slack"], flush=True)
    output["heldout_interpolation"] = holdout_interpolation(output["sites"])
    save(outfile, output)


def calibration_cohorts(ssa, profile):
    c = Counter((r["cycle"], r["engine"]) for r in ssa["ops"])
    all_full = False
    gaps = ()
    for lo in range(0, ssa["total_cycles"] - WINDOW + 1, WINDOW):
        window = range(lo, lo + WINDOW)
        if any(c[t, "valu"] != SLOT_LIMITS["valu"] for t in window):
            continue
        idle = tuple(t for t in window if c[t, "alu"] < SLOT_LIMITS["alu"])
        if all_full and idle:
            gaps = idle
            break
        all_full |= not idle
    if not gaps:
        raise ValueError("no ALU readiness gap followed a fully packed window")
    rounds = defaultdict(list)
    for row in profile["sites"].values():
        rounds[row["site"][0]].append((row["packet_issue"], row["site"]))
    choices = []
    for rnd, pairs in rounds.items():
        pairs.sort()
        site_count = len(pairs)
        for n in sorted({sum(t <= gap for t, _ in pairs) for gap in gaps}):
            if not 0 < n < site_count:
                continue
            for label, selected in (
                ("early-clustered", pairs[:n]),
                ("distributed", [pairs[i * (site_count - 1) // max(1, n - 1)] for i in range(n)]),
                ("late-clustered", pairs[-n:]),
            ):
                chosen = [site for _, site in selected]
                if any(chosen == row["sites"] for row in choices):
                    continue
                choices.append({"label": label, "round": rnd, "count": n, "sites": chosen})
    return gaps, choices


def collect_twins(prior, out):
    basic = jread(prior / "basic.ssa.json")
    basic_options = {k: v for k, v in basic["run_options"].items() if k != SITE_OPTION}
    seed = with_sites(jread(prior / "resolved-seed.json"), ())
    profile = jread(out / "pilot.json")
    gaps, choices = calibration_cohorts(basic, profile)
    target = out / "cohorts.json"
    signature = profile["resolved_seed_sha256"]
    result = (
        jread(target)
        if target.exists()
        else {
            "gaps": gaps,
            "native_builds": 0,
            "choices": choices,
            "resolved_seed_sha256": signature,
        }
    )
    if result["resolved_seed_sha256"] != signature:
        raise ValueError("cohort journal belongs to a different resolved plan")
    for row in result["choices"]:
        if "native" in row:
            continue
        sites = sorted(row["sites"])
        row["native"] = probe(seed, out, "cohort-latest", sites, basic_options)
        result["native_builds"] += 1
        save(target, result)
        print(
            row["round"], row["count"], row["label"], row["native"]["cycles"], row["native"]["lane_slack"], flush=True
        )


def launch_handoffs(schedule, early):
    ops = {op["id"]: op for op in schedule["ssa_ops"] if op["cycle"] >= 0 and op["engine"] != "barrier"}
    site_load = {}
    available = {tuple(s) for sites in early.values() for s in sites}
    for op in ops.values():
        si = op.get("source_info") or {}
        site = si.get("round"), si.get("group")
        if site not in available or op["opcode"] != "vload":
            continue
        if site not in site_load or ops[site_load[site]]["cycle"] > op["cycle"]:
            site_load[site] = op["id"]

    @lru_cache(None)
    def ancestors(i):
        found = set()
        for p in ops[i]["dep_ids"]:
            if p in ops:
                found.add(p)
                found.update(ancestors(p))
        return found

    return [
        [left, right]
        for left, i in sorted(site_load.items())
        for right, j in sorted(site_load.items())
        if left[0] != right[0] and i in ancestors(j)
    ]


def costs_from_native(profile, baseline, calibration, choices, schedule, rounded):
    boot_tail = (
        ARITHMETIC_LANES * baseline["cycles"]
        - baseline["lane_slack"]
        - baseline["issues"]["alu"]
        - 8 * baseline["issues"]["valu"]
    )
    room = defaultdict(dict)
    rounds = sorted({s[0] for s in profile["sites"]})
    for grp in choices:
        if grp["label"] == "early-clustered":
            room[grp["round"]][grp["count"]] = grp["sites"]
    if any(not room[r] for r in rounds):
        raise ValueError("the first pressure window must intersect each modeled packet round")
    early = {r: max(room[r].values(), key=len) for r in rounds}
    handoffs = launch_handoffs(schedule, early)
    feeds_next = set(rounds) if rounded else {left[0] for left, _ in handoffs}
    median_slack = {
        r: max(
            1,
            round(
                median(
                    max(0, item["native"]["lane_slack"] - baseline["lane_slack"])
                    for item in calibration["sites"].values()
                    if item["site"][0] == r and item["role"] == "training"
                )
            ),
        )
        for r in rounds
    }
    problem, paths, existing, _ = model_from_profile(profile)
    providers = list(problem.providers)
    port = Port("calibrated joint setup", "native:joint-setup-state")
    ports = [port]
    bounds = list(existing)
    hints = list(problem.baseline)
    arith, flow, scalar = [], [], []
    for index, state in enumerate(profile["probes"]):
        tag = f"native setup:{index}"
        providers.append(Provider(tag, (), (port,), Work()))
        pairing = tuple((mode_id(r, name), 1) for r, name in zip(rounds, state["modes"], strict=True))
        bounds.append(SelectionBound(tag, pairing, minimum=len(pairing), when=(tag,)))
        if set(state["modes"]) == {"off"}:
            hints.append(tag)
        residual = state["residual"]
        arith.append((tag, residual["alu"] + 8 * residual["valu"]))
        flow.append((tag, residual["flow"]))
    covered = []
    for r in rounds:
        items = [s for s in profile["sites"] if s[0] == r]
        early_set = set(map(tuple, early[r]))
        port = Port(f"calibrated early region:{r}", "native:readiness-state")
        ports.append(port)
        total = tuple((site_id(s, True), 1) for s in items)
        local = tuple((site_id(s, True), 1) for s in early[r])
        tags = {name: f"readiness:{r}:{name}" for name in ("off", "partial", "covered")}
        for tag in tags.values():
            providers.append(Provider(tag, (), (port,), Work()))
        hints.append(tags["off"])
        if r in feeds_next:
            covered.append((tags["covered"], 1))
        else:
            scalar.append((tags["covered"], median_slack[r]))
        bounds.extend(
            (
                SelectionBound(tags["off"], total, maximum=0, when=(tags["off"],)),
                SelectionBound(tags["partial"], total, minimum=1, when=(tags["partial"],)),
                SelectionBound(tags["partial"] + ":gap", local, maximum=len(local) - 1, when=(tags["partial"],)),
                SelectionBound(tags["covered"], local, minimum=len(local), when=(tags["covered"],)),
            )
        )
        scalar.append((tags["partial"], median_slack[r]))
        penalty = max(BASIC.resources()[0] - FULL.resources()[0], median_slack[r])
        for s in items:
            flow.extend(((site_id(s, False), BASIC.flow), (site_id(s, True), FULL.flow)))
            arith.extend(((site_id(s, False), BASIC.resources()[0]), (site_id(s, True), FULL.resources()[0])))
            if tuple(s) not in early_set:
                scalar.append((site_id(s, True), penalty))
    port = Port("calibrated shared gap", "native:readiness-state")
    ports.append(port)
    for tag in ("relieved gap", "unrelieved gap"):
        providers.append(Provider(tag, (), (port,), Work()))
    hints.append("unrelieved gap")
    bounds.extend(
        (
            SelectionBound("gap unrelieved", tuple(covered), maximum=0, when=("unrelieved gap",)),
            SelectionBound("gap relieved", tuple(covered), minimum=1, when=("relieved gap",)),
        )
    )
    flow_scale = 1 if rounded else ARITHMETIC_LANES
    arith_divisor = ARITHMETIC_LANES if rounded else 1
    costs = [
        SelectionCost(
            "flow with readiness reserve",
            tuple((tag, flow_scale * work) for tag, work in flow),
            flow_scale * baseline["flow_reserve"],
        ),
        SelectionCost("arithmetic with launch/tail", tuple(arith), boot_tail, arith_divisor),
    ]
    clustered = Counter()
    for tag, weight in arith + scalar:
        clustered[tag] += weight
    clustered = tuple(clustered.items())
    return (
        replace(problem, providers=tuple(providers), demanded=problem.demanded + tuple(ports), baseline=tuple(hints)),
        paths,
        tuple(bounds),
        costs,
        clustered,
        early,
        median_slack,
        boot_tail,
        handoffs,
    )


def rank(prior, out, dt, top, rank_model):
    rounded = rank_model == "rounded"
    profile = jread(prior / "profile.json")
    calibration = jread(out / "pilot.json")
    if calibration["resolved_seed_sha256"] != profile["resolved_seed_sha256"]:
        raise ValueError("the singleton calibration differs from the profiled plan")
    basic = calibration["basic"]
    schedule = jread(prior / "basic.ssa.json")
    gaps, choices = calibration_cohorts(schedule, calibration)
    slots = sum(
        amount
        for bucket, amount in basic["lane_slack_bins"].items()
        if int(bucket) > 0 and int(bucket) <= max(gaps) // WINDOW + 1
    )
    model, paths, bounds, costs, cluster, early, median_slack, boot_tail, handoffs = costs_from_native(
        profile, basic, calibration, choices, schedule, rounded
    )
    scored = {}
    for mode in ("flow-and-ramp", "with-readiness"):
        if mode == "with-readiness":
            costs.append(
                SelectionCost(
                    "arithmetic with branch readiness",
                    cluster + (("unrelieved gap", slots),),
                    boot_tail + max(0, basic["lane_slack"] - slots),
                    ARITHMETIC_LANES if rounded else 1,
                )
            )
        selected = []
        excludes = []
        for _ in range(top):
            result = solve(
                model,
                paths=paths,
                selection_bounds=bounds + tuple(excludes),
                selection_costs=tuple(costs),
                cost_first=True,
                tie_limit=1,
                deterministic_time=dt,
            )
            if result["status"] != "OPTIMAL" or not result["path_coverage_complete"]:
                raise ValueError(f"{mode} optimum unresolved: {result['status']}")
            cover = result["covers"][0]
            sites = chosen_sites(cover, profile)
            row = {key: result[key] for key in ("objective", "status", "selection_score", "deterministic_time")}
            row |= {"sites": sites, "chosen_providers": cover}
            selected.append(row)
            active = set(map(tuple, sites))
            literals = tuple((site_id(s, tuple(s) in active), 1) for s in profile["sites"])
            excludes.append(SelectionBound(f"next-{len(excludes)}", literals, maximum=len(literals) - 1))
        scored[mode] = selected
    save(
        out / f"{rank_model}-ranking.json",
        {
            "gaps": gaps,
            "gap_slots": slots,
            "boot_tail": boot_tail,
            "early": early,
            "positive_singleton_median": median_slack,
            "launch_handoffs": handoffs,
            "rankings": scored,
        },
    )


def replay(seed_path, prior, out, rank_model):
    """Replay every unique ranked cover, keeping the original incumbent separate."""
    seed = jread(seed_path)
    profile = jread(prior / "profile.json")
    ranking = jread(out / f"{rank_model}-ranking.json")
    choices = [{"sites": row["sites"], "ranking": name} for name, rows in ranking["rankings"].items() for row in rows]
    if rank_model == "rounded":
        twins = jread(out / "cohorts.json")
        choices.extend({"sites": row["sites"], "ranking": f"{row['label']}-twin"} for row in twins["choices"])
    covers = {}
    for row in choices:
        key = tuple(map(tuple, sorted(row["sites"])))
        covers.setdefault(key, row | {"sites": sorted(row["sites"])})
    replay_dir = out / f"replay-{rank_model}"
    replay_dir.mkdir(exist_ok=True)
    for name in ("profile.json", "resolved-seed.json"):
        save(replay_dir / name, jread(prior / name))
    save(replay_dir / "decision.json", {"seed_sha256": profile["seed_sha256"], "candidates": list(covers.values())})
    evaluate(seed, replay_dir)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("phase", choices=("calibrate", "twins", "rank", "evaluate"))
    ap.add_argument("--prior", type=Path, required=True, help="output directory from connected_address_selection")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seed", type=Path, default=Path("docs/studies/stage1-graded-884-plan.json"))
    ap.add_argument("--rank-model", choices=("rounded", "handoff"), default="handoff")
    ap.add_argument("--deterministic-time", type=float, default=10)
    ap.add_argument("--top", type=int, default=4)
    args = ap.parse_args()
    if args.top < 1:
        ap.error("--top must be positive")
    args.out.mkdir(parents=True, exist_ok=True)
    if args.phase == "calibrate":
        collect_singletons(args.prior, args.out)
    elif args.phase == "twins":
        collect_twins(args.prior, args.out)
    elif args.phase == "rank":
        rank(args.prior, args.out, args.deterministic_time, args.top, args.rank_model)
    else:
        replay(args.seed, args.prior, args.out, args.rank_model)


if __name__ == "__main__":
    main()
