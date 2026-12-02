"""Price witnessed native scalarizations on the exact all-six exterior selection."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import gzip
import hashlib
import json
from pathlib import Path

from ortools.sat.python import cp_model

from problem import SCRATCH_SIZE, VLEN
from scripts.research.broadcast_carriers import discover, scalar_witness
from scripts.research.pinned_native_hash_rebinding import vector_slot
from scripts.research.shallow_scratch_credit import load_cut
from scripts.research.ssa_slot_cut import CAPACITY, work
from solver.count_bounds import affine_constant_views as affine


SECTIONS = {"prefix012", "prefix34", "terminal10", "wrap11_13", "late14_15", "final_values"}
OPS = {"^", ">>"}
HASH_ROUNDS = {0, 1, 2, 3, 4, 11, 12, 13}
RECEIPT_HORIZON = 860


def read(path):
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)


def digest(obj):
    return hashlib.sha256(json.dumps(obj, separators=(",", ":")).encode()).hexdigest()


def all_six(rows):
    (index,) = (i for i, row in enumerate(rows) if set(row["sections"]) == SECTIONS)
    return index, rows[index]


def member_sites(groups, trial):
    sites = set()
    for row in groups:
        if (int(row["mask"], 16) >> trial) & 1:
            owned = set(map(tuple, row["issues"]))
            if sites & owned or len(owned) != len(row["issues"]) or work(owned) != row["work"]:
                raise ValueError("ambiguous or mispriced physical membership bucket")
            sites |= owned
    return sites


def published_counts(ownership, startup, authority, tape, header, seeds):
    """Reconstruct the observed hybrid's engine counts from exact issue sets."""
    totals = {}
    excluded_all = set()
    paths = []
    literal = authority["scratch_two_anchor_authority"]["literal_delta"]
    adapters = authority["restoration"]
    if sum(row["arith"] for row in adapters.values()) != 512 or authority["header"] != header:
        raise ValueError("expected the two priced, header-bound C5 restorations")
    anchors = {tuple(row["site"]): row["slot"] for row in authority["scratch_two_anchor_authority"]["literal_sites"]}
    for seed in seeds:
        seed = str(seed)
        original = ownership["trials"][seed][str(header)]
        dce = startup["trials"][seed][str(header)]
        index, trial = all_six(original["trials"])
        dce_index, dce_trial = all_six(dce["trials"])
        released = member_sites(original["membership"]["released_original"], index)
        donor_new = member_sites(original["membership"]["required_donor"], index)
        dead = member_sites(dce["membership"], dce_index)
        if (
            digest(sorted(released)) != trial["released_sha256"]
            or digest(sorted(donor_new)) != trial["donor_additional_sha256"]
        ):
            raise ValueError("all-six physical membership does not match the pinned union")
        if (
            work(released) != trial["released_original"]
            or work(donor_new) != trial["required_donor"]
            or work(dead) != dce_trial["startup_credit"]
        ):
            raise ValueError("all-six issue membership is mispriced")

        native_deep = set(map(tuple, original["native_deep_issues"]))
        public_deep = set(map(tuple, original["public_deep_issues"]))
        if (
            digest(sorted(native_deep)) != original["native_deep_sha256"]
            or digest(sorted(public_deep)) != original["public_deep_sha256"]
            or work(public_deep) != original["priced_deep"]
        ):
            raise ValueError("deep issues do not match the pinned cut")
        if len(released | native_deep | dead) != len(released) + len(native_deep) + len(dead):
            raise ValueError("native release and startup retirements overlap")
        if donor_new & public_deep:
            raise ValueError("donor incremental issue already charged by deep")

        pc_by_tick = original["native_pc_by_tick"]
        pcs = [pc_by_tick[str(tick)] for tick in range(len(pc_by_tick))]
        paths.append(pcs)
        actual = {
            (tick, engine, index): slot
            for tick, pc in enumerate(pcs)
            for engine, row in tape[pc].items()
            for index, slot in enumerate(row)
            if engine in CAPACITY
        }
        excluded = native_deep | released | dead
        if excluded - actual.keys():
            raise ValueError("native removal a site outside the witnessed tape")
        remaining = actual.keys() - excluded
        deep_sources = set(map(tuple, dce["held_deep_raw_sources"]))
        shallow = trial["same_original_tree_vectors"]
        shallow_sources = {tuple(row["retained_native"]) for row in shallow}
        reserved = (
            deep_sources
            | shallow_sources
            | anchors.keys()
            | set(map(tuple, dce["held_adapter_producers"]))
            | set(map(tuple, dce["held_control"]))
            | set(map(tuple, dce["literal_binding_reservations"]))
        )
        raw_authority = authority["raw_origin_and_public_carry"][seed]
        if (
            deep_sources & shallow_sources
            or len(deep_sources) != raw_authority["deep_raw_reuse"]
            or len(shallow) != raw_authority["late_raw_reuse"]
            or any(tuple(row["donor"]) not in donor_new for row in shallow)
            or reserved - remaining
            or any(actual[key] != slot for key, slot in anchors.items())
        ):
            raise ValueError("native raw, literal or adapter source no longer retained")

        native = work(remaining)
        donor = work(public_deep | donor_new)
        counts = {
            key: native[key] + donor[key] + literal[key] + sum(row[key] for row in adapters.values())
            for key in CAPACITY
        }
        counts["load"] -= len(deep_sources) + len(shallow)
        counts["arith"] = counts["alu"] + VLEN * counts["valu"]
        caps = CAPACITY | {"arith": CAPACITY["alu"] + VLEN * CAPACITY["valu"]}
        if any(RECEIPT_HORIZON * caps[key] - counts[key] != budget for key, budget in dce_trial["remaining"].items()):
            raise ValueError("reconstructed totals disagree with the DCE budget")
        totals[seed] = counts
        excluded_all.update(excluded | reserved)
    if any(path != paths[0] for path in paths[1:]):
        raise ValueError("native path PC mapping varies across inputs")
    return totals, excluded_all, paths[0]


def woven_projection(graph, recipe):
    """Bind pre-weave SSA issue identities to the actual compacted linear slots."""
    source = graph.model.sched
    kernel = {"instrs": graph.model.instrs}
    facts, pool = affine.families(source)
    _, removed = affine.cut(
        facts, max(pool.values(), key=len), affine.fixed_slots(source, kernel["instrs"]), kernel["instrs"]
    )
    striped, _ = affine.materialize(kernel, source, recipe=recipe)
    woven, edits = scalar_witness(striped, *discover(striped))
    order = defaultdict(list)
    for issue in sorted(graph.slots.keys() - removed):
        order[issue[:2]].append(issue)
    for tick, index, _ in sorted(edits, reverse=True):
        order[tick, "valu"].pop(index)
    projection = {
        issue: (tick, engine, index) for (tick, engine), issues in order.items() for index, issue in enumerate(issues)
    }
    return projection, woven["instrs"]


def scalarize(slot):
    """Use the simulator's lane addresses and allow independently scheduled lanes."""
    if len(slot) != 4 or slot[0] not in OPS:
        return None
    opcode, dest, *inputs = slot
    bases = [dest, *inputs]
    if any(not 0 <= base <= SCRATCH_SIZE - VLEN for base in bases):
        return None
    if any(0 < abs(dest - source) < VLEN for source in inputs):
        return None
    return [[opcode, *(base + lane for base in bases)] for lane in range(VLEN)]


def alternatives(arms, alt_prefix, recipe_path, chosen_tape, pcs, excluded, header):
    control, control_retained = load_cut(arms / str(header))
    alternate, alt_retained = load_cut(alt_prefix)
    projection, linear = woven_projection(control, read(recipe_path))
    candidates = {}
    for owner, old in control.by_owner.items():
        row = control.model.ssa[owner]
        tag = row.get("region") or {}
        new = alternate.by_owner.get(owner, ())
        if (
            row["engine"] != "valu"
            or row["opcode"] not in OPS
            or tag.get("kind") != "hash"
            or tag.get("round") not in HASH_ROUNDS
            or len(old) != 1
            or old[0][1] != "valu"
            or old[0] not in control_retained
            or len(new) != VLEN
            or any(key[1] != "alu" or key not in alt_retained for key in new)
        ):
            continue
        other = alternate.model.ssa[owner]
        identity = "opcode", "engine", "srcs", "dest", "region"
        if any(row[k] != other[k] for k in identity):
            continue
        scalar_issues = {(t, e, tuple(alternate.slots[t, e, i])) for t, e, i in new}
        scalar_view = vector_slot(scalar_issues)
        if scalar_view is None or scalar_view[0] != row["opcode"] or old[0] not in projection:
            continue
        site = projection[old[0]]
        if site in excluded:
            continue
        tick, engine, index = site
        physical = chosen_tape[pcs[tick]][engine][index]
        if physical != linear[tick][engine][index] or physical[0] != row["opcode"]:
            continue
        scalars = scalarize(physical)
        if scalars:
            candidates[owner] = {
                "op": row["opcode"],
                "round": tag["round"],
                "group": tag["group"],
                "inputs": row["srcs"],
                "result": row["dest"],
                "site": site,
                "pc": pcs[tick],
                "valu": physical,
                "alu": scalars,
                "cost_delta": {"alu": VLEN, "valu": -1, "load": 0, "store": 0, "flow": 0},
                "witnessed_alu_issue_sites": sorted(scalar_issues),
            }
    return candidates


@dataclass(frozen=True)
class Arm:
    totals: dict
    alternatives: dict


def envelope(choices, arms, horizon, *, maximize=False):
    model = cp_model.CpModel()
    select = {owner: model.new_bool_var(f"scalarize SSA {owner}") for owner in choices}
    count = sum(select.values())
    for arm in arms:
        for work_row in arm.totals.values():
            for engine, cap in CAPACITY.items():
                delta = sum(select[site] * arm.alternatives[site]["cost_delta"][engine] for site in choices)
                model.add(work_row[engine] + delta <= horizon * cap)
    if maximize:
        model.maximize(count)
    else:
        model.minimize(count)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    status = solver.solve(model)
    if status != cp_model.OPTIMAL:
        return {"status": solver.status_name(status)}
    sites = [owner for owner, decision in select.items() if solver.boolean_value(decision)]
    peak = []
    for arm in arms:
        vectors = {
            seed: {
                engine: row[engine] + sum(arm.alternatives[site]["cost_delta"][engine] for site in sites)
                for engine in CAPACITY
            }
            for seed, row in arm.totals.items()
        }
        peak.append({engine: max(row[engine] for row in vectors.values()) for engine in CAPACITY})
    return {"status": solver.status_name(status), "sites": sites, "count": len(sites), "peak": peak}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ownership", type=Path, required=True)
    parser.add_argument("--startup", type=Path, required=True)
    parser.add_argument("--woven", type=Path, required=True)
    parser.add_argument("--arms", type=Path, required=True)
    parser.add_argument("--alternative-captures", type=Path, required=True)
    parser.add_argument("--boundary-receipts", type=Path, required=True)
    parser.add_argument("--recipes", type=Path, default=Path("docs/studies/native-woven-recipes"))
    parser.add_argument("--horizon", type=int, default=RECEIPT_HORIZON)
    args = parser.parse_args()
    original = read(args.ownership)
    startup = read(args.startup)
    program = read(args.woven)["instrs"]
    if digest(program) != original["woven_sha256"]:
        raise ValueError("expected the source-bound woven guarded tape")

    arms = {}
    for header in (7, 8):
        authority = read(args.boundary_receipts / f"boundary-choice-woven{header}-dce.json")
        anchor = authority["anchored_retained_setup"]["authority"]
        if anchor["native_tape"] != original["woven_sha256"] or anchor["donor_tape"] != original["public_sha256"]:
            raise ValueError("Stage 1 recipe and all-six membership describe different tapes")
        totals, excluded, pcs = published_counts(
            original, startup, authority["authority"], program, header, original["seeds"]
        )
        candidates = alternatives(
            args.arms,
            args.alternative_captures / f"{header}-0,1-fma0-alu-first",
            args.recipes / f"header-{header}.json",
            program,
            pcs,
            excluded,
            header,
        )
        arms[header] = Arm(totals, candidates)
    a, b = arms[7].alternatives, arms[8].alternatives
    common = [
        owner
        for owner in sorted(a.keys() & b.keys())
        if all(a[owner][key] == b[owner][key] for key in ("op", "round", "group", "inputs", "result"))
    ]
    print(
        json.dumps(
            {
                "sections": sorted(SECTIONS),
                "horizon": args.horizon,
                "source_sha256": original["woven_sha256"],
                "donor_sha256": original["public_sha256"],
                "arms": {
                    header: {
                        "fixed": arm.totals,
                        "alternative_count": len(arm.alternatives),
                        "opcodes": Counter(row["op"] for row in arm.alternatives.values()),
                        "minimum": envelope(sorted(arm.alternatives), [arm], args.horizon),
                        "maximum": envelope(sorted(arm.alternatives), [arm], args.horizon, maximize=True),
                        "alternatives": arm.alternatives,
                    }
                    for header, arm in arms.items()
                },
                "both_layouts": {
                    "alternative_count": len(common),
                    "common_sites": common,
                    "minimum": envelope(common, list(arms.values()), args.horizon),
                    "maximum": envelope(common, list(arms.values()), args.horizon, maximize=True),
                },
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
