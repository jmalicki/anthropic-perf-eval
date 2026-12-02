"""Partition the observed 861 and 895 paths and price unions of closed ports."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
from itertools import combinations
import json
from pathlib import Path

from scripts.research.broadcast_carriers import discover, scalar_witness
from scripts.research.d5_d9_slot_budget import GRADED_SHA, fixed_cut
from scripts.research.public_d5_d9_cone import PINS, closure, trace
from scripts.research.ssa_slot_cut import IssuedGraph, backward_reach, work
from scripts.research.two_region_dispatch import public_run, variants
from solver.count_bounds import affine_constant_views as affine

SEEDS = (1, 123, 9241, 0, 2, 7, 17, 42, 2026)
WOVEN_FILE_SHA = "327a879f67162661a59ef1ef322b42f35dba8dbacf5f92703ab77eb82163ca6f"
CORE_PREFIX = ("head ", "merged ", "tail FMA", "tail shift", "tail lazy XOR", "tail true from ")
REPAIR = {"tail C5 into e", "tail C5 into shift", "tail restore lazy"}
CONTROL = {"jump_indirect", "cond_jump", "cond_jump_rel", "jump", "pause", "halt"}
REGIONS = {
    "prefix012": (0, 1, 2),
    "prefix34": (3, 4),
    "deep5_9": (5, 6, 7, 8, 9),
    "terminal10": (10,),
    "wrap11_13": (11, 12, 13),
    "late14_15": (14, 15),
}


def physical(nodes):
    return {node[:3] for node in nodes}


def read(path, sha=None, *, file_sha=None):
    raw = path.read_bytes()
    if file_sha is not None and hashlib.sha256(raw).hexdigest() != file_sha:
        raise ValueError(f"wrong pinned image: {path}")
    code = json.loads(raw)["instrs"]
    digest = hashlib.sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest()
    if sha is not None and digest != sha:
        raise ValueError("wrong pinned donor")
    return code, digest


def root_for_round(capture, rnd):
    return {next(iter(hits)) for (r, _), hits in capture["heads"].items() if r == rnd}


def d10_starts(capture, parents, hash_outputs):
    by_item = {}
    for item, hits in capture["d10_nodes"].items():
        address = capture["memory"][4] + capture["reference"][10, item, "idx"]
        cone = closure(parents, hits, hash_outputs)
        sources = {
            row[1]
            for node in cone
            if (row := capture["load_address"].get(node)) and row[0] == address and row[4] is None
        }
        if len(sources) == 1 and None not in sources:
            by_item[item] = next(iter(sources))
    if len(by_item) != 256 or len(set(by_item.values())) != 256:
        raise ValueError("incomplete D10 address provenance")
    return by_item


@dataclass
class PathLedger:
    capture: dict
    replay: dict
    parents: dict
    hashes: set
    corrections: dict
    roots: dict
    round_roots: dict
    cones: dict
    ownership: dict
    d10: set


def observe(code, score, seed, layout=7, *, operand_words=False):
    capture = {}
    replay = trace(code, score, seed, capture=capture, ledger_only=True, layout=layout, operand_words=operand_words)
    parents = capture["parents"] | {
        node: tuple(p for p in operands if p is not None) for node, operands in capture["select_arms"].items()
    }
    hashes, corrections = set(), defaultdict(set)
    core_per_cell = Counter()
    for node, matches in capture["signatures"].items():
        core = {(rnd, item) for label, rnd, item in matches if label.startswith(CORE_PREFIX)}
        if core:
            if len(core) != 1:
                raise ValueError("hash word matches multiple logical cells")
            hashes.add(node)
            core_per_cell.update(core)
        for label, rnd, _ in matches:
            if label in REPAIR:
                corrections[rnd].add(node)
    if len(core_per_cell) != 4096 or set(core_per_cell.values()) != {10}:
        raise ValueError(f"incomplete common hash on {score=} {seed=}: {Counter(core_per_cell.values())}")
    if set().union(*corrections.values()) & hashes or work(physical(hashes))["arith"] != len(hashes):
        raise ValueError("common hash classification does not occupy complete slots")
    if physical(parents) != capture["slots"].keys():
        raise ValueError("a physical issue lacks a word or side effect in the execution graph")

    round_roots = {rnd: root_for_round(capture, rnd) for rnd in range(16)}
    hash_inputs = set().union(*round_roots.values())
    hash_outputs = set().union(*capture["tails"].values())
    repairs = set().union(*corrections.values())
    d10 = set(d10_starts(capture, parents, hash_outputs).values())
    value_start = capture["memory"][6]
    final = {capture["memory_versions"][address] for address in range(value_start, value_start + 256)}
    roots = {name: set().union(*(round_roots[rnd] for rnd in rounds)) for name, rounds in REGIONS.items()}
    roots["deep5_9"].update(d10)
    roots["final_values"] = final
    roots["control"] = {node for node in parents if capture["slots"][node[:3]][0] in CONTROL}
    internal_hash = hashes | repairs
    hash_family = internal_hash | hash_inputs
    roots["hash_constants"] = {
        parent for node in internal_hash for parent in parents[node] if parent not in hash_family
    }
    roots["frame_effects"] = {
        writer
        for address, writer in capture["memory_versions"].items()
        if address < capture["memory"][5] or address >= value_start + 256
    }

    cones = {
        label: closure(parents, demands, hashes | repairs | ((hash_inputs | d10) - demands))
        for label, demands in roots.items()
    }
    ownership = defaultdict(set)
    for label, cone in cones.items():
        for site in physical(cone):
            ownership[site].add(label)

    return PathLedger(
        capture, replay, parents, hashes, dict(corrections), roots, round_roots, cones, dict(ownership), d10
    )


def partitions(ledger):
    capture = ledger.capture
    hashes = physical(ledger.hashes)
    repairs = {site: rnd for rnd, nodes in ledger.corrections.items() for site in physical(nodes)}
    by_issue = defaultdict(list)
    for node in ledger.parents:
        by_issue[node[:3]].append(node)
    sets = defaultdict(set)
    for site, nodes in by_issue.items():
        owners = tuple(sorted(ledger.ownership.get(site, ())))
        if site in hashes:
            key = ("common hash",)
        elif site in repairs:
            key = ("hash correction", repairs[site])
        elif owners:
            cls = "input-dependent" if any(capture["dependent"][node] for node in nodes) else "setup"
            key = (cls, *owners)
        elif site[1] == "store":
            key = ("unclaimed store effect",)
        else:
            key = ("unclaimed issued work",)
        sets[key].add(site)
    if set().union(*sets.values()) != set(capture["slots"]) or sum(map(len, sets.values())) != len(capture["slots"]):
        raise ValueError("ownership is not a disjoint exhaustive partition")
    return sets


def summarize(ledger, export_issues=False):
    rows = []
    for labels, slots in sorted(partitions(ledger).items(), key=lambda row: str(row[0])):
        row = {
            "owners": labels,
            "work": work(slots),
            "opcodes": dict(sorted(Counter(ledger.capture["slots"][slot][0] for slot in slots).items())),
        }
        if export_issues:
            row["issues"] = sorted(slots)
        rows.append(row)
    result = {
        **ledger.replay,
        "total": work(ledger.capture["slots"]),
        "partition": rows,
        "ports": {name: len(roots) for name, roots in ledger.roots.items()},
        "gross_cones": {label: work(physical(nodes)) for label, nodes in ledger.cones.items()},
    }
    if export_issues:
        result["pc_by_tick"] = ledger.capture["pcs"]
    return result


def woven_origin_map(graph, kernel, recipe):
    """Bind unchanged issue order through the known compaction and two deletions."""
    source = graph.model.sched
    program = kernel["instrs"]
    facts, pool = affine.families(source)
    substitutions, retired = affine.cut(
        facts, max(pool.values(), key=len), affine.fixed_slots(source, program), program
    )
    striped, _ = affine.materialize(kernel, source, recipe=recipe)
    woven, edits = scalar_witness(striped, *discover(striped))
    first_order = defaultdict(list)
    for site in sorted(graph.slots.keys() - retired):
        first_order[site[:2]].append(site)
    for tick, index, _ in sorted(edits, reverse=True):
        retired.add(first_order[tick, "valu"].pop(index))
    mapped = {
        site: (tick, engine, pos) for (tick, engine), places in first_order.items() for pos, site in enumerate(places)
    }
    return mapped, retired, substitutions, woven


def rebound_deep(prefix, recipe=None):
    """Map the verified pre-weave deep exclusion into the executed woven path."""
    kernel = json.loads(Path(f"{prefix}.kernel.json").read_bytes())
    source = json.loads(Path(f"{prefix}.ssa.json").read_bytes())
    graph = IssuedGraph(kernel, source)
    cut = fixed_cut(graph)
    if recipe is None:
        return cut.replacement
    mapped, retired, substitutions, _ = woven_origin_map(graph, kernel, json.loads(recipe.read_bytes()))
    if cut.replacement & retired or substitutions.keys() & cut.replacement:
        raise ValueError("weave changed the semantic deep exclusion")
    deep = {mapped[site] for site in cut.replacement}
    if work(deep) != work(cut.replacement):
        raise ValueError("weave changed the priced deep work")
    # Guard operations are appended except the existing FLOW at the same index.
    if (3, "flow", 0) in deep:
        raise ValueError("coissued guard crosses the deep exclusion")
    return deep


EXTERIOR = ("prefix012", "prefix34", "terminal10", "wrap11_13", "late14_15", "final_values")


def demand_rows(ledger, names):
    roots = set().union(*(ledger.roots[name] for name in names))
    return roots


def own_nodes(ledger, names):
    return set().union(*(ledger.cones[name] for name in names))


def native_index(ledger):
    dependent = {
        site for labels, bucket in partitions(ledger).items() if labels[0] == "input-dependent" for site in bucket
    }
    users, hash_port_users = defaultdict(set), defaultdict(set)
    ports = set().union(*ledger.round_roots.values())
    for dest, sources in ledger.parents.items():
        for source in sources:
            if source in ports and dest in ledger.hashes:
                hash_port_users[source[:3]].add(source)
            else:
                users[source[:3]].add(dest[:3])
    return dependent, users, hash_port_users


def native_marginal(ledger, names, paid, indexed):
    """Displace only whole issues with no remaining non-port data reader."""
    roots = demand_rows(ledger, names)
    selected = set(names)
    charged = selected | {"deep5_9"}
    dependent, users, port_users = indexed
    candidates = {
        site for site, owners in ledger.ownership.items() if owners and owners <= charged and owners & selected
    } - paid
    # Initialization and setup remain owned by the existing exterior. This
    # avoids taking startup literal credit a second time.
    candidates &= dependent
    while True:
        outside = {site for site in candidates if (users[site] - candidates - paid) or port_users[site] - roots}
        if not outside:
            return candidates
        candidates -= outside


def deep_entry(ledger, base):
    """Find the actual donor operands donated by the earlier deep accounting."""
    active = ledger.capture["parents"]
    outputs = set().union(*ledger.capture["tails"].values())
    before = closure(active, set().union(*(ledger.round_roots[r] for r in range(5))), outputs)
    before.update(node for node, (_, r, _) in ledger.capture["branch_bits"].items() if r < 5)
    return {p for child, ps in active.items() if child[:3] in base for p in ps if p in before and p[:3] not in base}


def donor_demand(ledger, names, entry):
    """Return word-level demand and its incoming ports before issue rounding."""
    roots = demand_rows(ledger, names)
    if "prefix34" in names:
        roots.update(entry)
    repairs = set().union(*ledger.corrections.values())
    starts = set().union(*ledger.round_roots.values()) | ledger.d10
    return backward_reach(ledger.parents, roots, ledger.hashes | repairs | (starts - roots))


def donor_marginal(ledger, names, base, exact_late, entry):
    """Count a union of observed issue IDs, above the already paid deep set."""
    nodes, incoming = donor_demand(ledger, names, entry)
    slots = physical(nodes)
    if "late14_15" in names:
        slots |= exact_late
    return slots - base, {p for p, c in incoming if c[:3] not in base}


def port_kind(ledger, token):
    for name, rnd, _ in ledger.capture["signatures"].get(token, ()):
        if name in REPAIR:
            return f"hash correction R{rnd}"
        if name.startswith(CORE_PREFIX):
            return f"hash core R{rnd}"
    if token in ledger.d10:
        return "D10 address start"
    return "observed prehash word"


def site_digest(issues):
    return hashlib.sha256(json.dumps(sorted(issues), separators=(",", ":")).encode()).hexdigest()


def trial(ledger, donor, names, native_deep, donor_new, indexed, *, include_sites=False, original_words=None):
    old = native_marginal(ledger, names, native_deep, indexed)
    new, ports = donor_new
    before, after = work(old), work(new)
    credit = {key: before[key] - after[key] for key in before}
    effects = Counter()
    memory = donor.capture["memory"]
    for node, (addr, _, _) in donor.capture["stores"].items():
        if node[:3] in new:
            effects[
                "protected_write_words" if addr < memory[5] or addr >= memory[6] + 256 else "input_frame_write_words"
            ] += 1
    row = {
        "sections": names,
        "released_original": before,
        "required_donor": after,
        "credit": credit,
        "observed_store_effect_words": dict(effects),
        "incoming_ports": dict(sorted(Counter(port_kind(donor, p) for p in ports).items())),
        "released_sha256": site_digest(old),
        "donor_additional_sha256": site_digest(new),
    }
    if include_sites:
        row.update(released_issues=sorted(old), donor_additional_issues=sorted(new), donor_incoming_ports=sorted(ports))
    if original_words:
        row["same_original_tree_vectors"] = [
            {"donor": site, "retained_native": original_words[site]} for site in sorted(new & original_words.keys())
        ]
    late = "late14_15" in names
    # A whole-late choice replaces the provider component of the existing
    # two-group option. Its startup literal rebindings stay charged.
    replaces_late = {"arith": 160, "alu": -48, "valu": 26, "load": -16, "store": 0, "flow": 36}
    row["credit_vs_two_group_hybrid"] = {
        key: value + (replaces_late[key] if late else 0) for key, value in credit.items()
    }
    return row


def original_tree_matches(donor, coverage):
    """Match complete original eight-word windows independently of scratch location."""
    tree = donor.capture["memory"][4]
    sources = {tuple(row["tree_words"]): tuple(row["slot"]) for row in coverage["loads"] if len(row["tree_words"]) == 8}
    donor_words = defaultdict(list)
    for token, (address, _, opcode, _, _, fixed) in donor.capture["load_address"].items():
        if fixed and opcode == "vload" and tree <= address < tree + 31:
            donor_words[token[:3]].append(address - tree)
    return {key: sources[span] for key, words in donor_words.items() if (span := tuple(sorted(words))) in sources}


def encode_membership(trials, field):
    """Factor site IDs by the exact truth table of subsets in which they are charged."""
    by_issue = defaultdict(int)
    for index, row in enumerate(trials):
        for site in row.pop(field):
            by_issue[site] |= 1 << index
    groups = defaultdict(list)
    for site, mask in sorted(by_issue.items()):
        groups[mask].append(site)
    return [{"mask": f"{mask:x}", "issues": sites, "work": work(sites)} for mask, sites in sorted(groups.items())]


def paired_ports(native, donor):
    """Bind canonical observed output cells to both tapes without publishing contents."""
    heads = native.capture["heads"]
    return [
        {
            "round": rnd,
            "item": item,
            "kind": "u32 prehash word",
            "native": next(iter(heads[rnd, item])),
            "donor": next(iter(words)),
        }
        for (rnd, item), words in sorted(donor.capture["heads"].items())
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public", type=Path)
    parser.add_argument("portable", type=Path)
    parser.add_argument("--woven", type=Path)
    parser.add_argument("--seeds", type=int, nargs="+", default=SEEDS)
    parser.add_argument("--export-issues", action="store_true")
    parser.add_argument("--arms", type=Path, help="fixed SSA/kernels used by the woven image")
    parser.add_argument("--woven-recipes", type=Path)
    parser.add_argument("--joint", action="store_true", help="price marginal exterior cuts")
    parser.add_argument("--budget", type=Path, help="existing D5–D9 budget receipt")
    parser.add_argument("--export-ports", action="store_true")
    parser.add_argument("--export-membership", action="store_true", help="factor exact issue membership by trial mask")
    parser.add_argument(
        "--setup-coverage",
        type=Path,
        nargs=2,
        metavar=("HEADER7", "HEADER8"),
        help="per-arm original tree setup receipts from compare_d5_setup_loads",
    )
    parser.add_argument("--cut", action="append", default=[], help="report just these comma-separated sections")
    args = parser.parse_args()
    if len(set(args.seeds)) != len(args.seeds):
        parser.error("seeds must be unique")
    public, donor_sha = read(args.public, PINS[861])
    portable, portable_sha = read(args.portable, file_sha=GRADED_SHA)
    cases = {"public_861": (public, 861, 7, donor_sha), "portable_895": (portable, 895, 7, portable_sha)}
    if args.woven:
        woven, woven_sha = read(args.woven, file_sha=WOVEN_FILE_SHA)
        for layout in (7, 8):
            cases[f"woven_895_{layout}"] = (woven, 895, layout, woven_sha)
    if args.joint and not (args.woven and args.arms and args.woven_recipes):
        parser.error("--joint requires --woven, --arms and --woven-recipes")
    if args.joint:
        budget = json.loads(args.budget.read_bytes()) if args.budget else None
        if budget and budget["horizon"] != 860:
            raise ValueError("whole-tape hybrid pricing requires the 860-cycle budget")
        coverage = {}
        for header in (7, 8):
            capture = {
                f"{kind}_sha256": hashlib.sha256((args.arms / f"{header}.{kind}.json").read_bytes()).hexdigest()
                for kind in ("kernel", "ssa")
            }
            if budget and any(budget["guarded"][str(header)][key] != value for key, value in capture.items()):
                raise ValueError("budget receipt belongs to a different native arm capture")
            if args.setup_coverage:
                verified = json.loads(args.setup_coverage[header - 7].read_bytes())
                native = verified["native"]
                if (
                    verified["instruction_sha256"] != donor_sha
                    or native["header"] != header
                    or any(native[key] != value for key, value in capture.items())
                ):
                    raise ValueError("setup receipt belongs to a different donor or native arm capture")
                coverage[header] = native
        if args.cut:
            selections = [set(row.split(",")) for row in args.cut]
            if any(names - set(EXTERIOR) for names in selections):
                parser.error(f"expected cut sections from {', '.join(EXTERIOR)}")
            subsets = [tuple(name for name in EXTERIOR if name in names) for names in selections]
        else:
            subsets = [names for width in range(1, len(EXTERIOR) + 1) for names in combinations(EXTERIOR, width)]
        choices = variants(public)
        reads = {
            pc: set().union(*(set(range(base, base + 8)) for bases in fields.values() for base in bases))
            for pc, fields in choices.items()
        }
        deep = {h: rebound_deep(args.arms / str(h), args.woven_recipes / f"header-{h}.json") for h in (7, 8)}
        trials = {}
        for seed in args.seeds:
            donor = observe(public, 861, seed)
            ownership = {}
            public_run(public, seed, choices, reads, ownership=ownership)
            entry = deep_entry(donor, ownership["deep"])
            donor_sets = {
                names: donor_marginal(donor, names, ownership["deep"], ownership["late"], entry) for names in subsets
            }
            trials[seed] = {}
            for layout in (7, 8):
                incumbent = observe(woven, 895, seed, layout)
                indexed = native_index(incumbent)
                matches = original_tree_matches(donor, coverage[layout]) if coverage else None
                rows = [
                    trial(
                        incumbent,
                        donor,
                        names,
                        deep[layout],
                        donor_sets[names],
                        indexed,
                        include_sites=args.export_issues or args.export_membership,
                        original_words=matches,
                    )
                    for names in subsets
                ]
                row = {
                    "trials": rows,
                    "priced_deep": work(ownership["deep"]),
                    "public_deep_sha256": site_digest(ownership["deep"]),
                    "native_deep_sha256": site_digest(deep[layout]),
                    "public_pre_d5_imports": len(entry),
                }
                if args.export_issues or args.export_membership:
                    row.update(
                        native_deep_issues=sorted(deep[layout]),
                        public_deep_issues=sorted(ownership["deep"]),
                        public_late_issues=sorted(ownership["late"]),
                        native_pc_by_tick=incumbent.capture["pcs"],
                        public_pc_by_tick=donor.capture["pcs"],
                    )
                if args.export_membership:
                    row["membership"] = {
                        "released_original": encode_membership(rows, "released_issues"),
                        "required_donor": encode_membership(rows, "donor_additional_issues"),
                    }
                    if not args.export_issues:
                        for result in rows:
                            result.pop("donor_incoming_ports")
                if args.export_ports:
                    row["prehash_ports"] = paired_ports(incumbent, donor)
                if budget:
                    capacity = budget["guarded"][str(layout)]["woven_guarded_budget"]
                    # Relative to the woven tape, the prior alternative uses
                    # 27 fewer LOAD, 33 extra FLOW and 174 extra arithmetic.
                    prices = {"arith": 174 + 512, "load": -27 - (3 if layout == 7 else 0), "flow": 33, "store": 0}
                    row["initial_hybrid_slack_860"] = {
                        key: capacity[key] - row["priced_deep"][key] - add for key, add in prices.items()
                    }
                    for result in rows:
                        slack = {
                            key: amount + result["credit_vs_two_group_hybrid"][key]
                            for key, amount in row["initial_hybrid_slack_860"].items()
                        }
                        result["hybrid_slack_860"] = slack
                        if coverage:
                            granted = len(result.get("same_original_tree_vectors", ()))
                            result["hybrid_slack_with_original_tree_reuse"] = slack | {
                                "load": slack["load"] + granted,
                            }
                trials[seed][layout] = row
        print(
            json.dumps(
                {
                    "schema": "sampled-whole-tape-exterior/v1",
                    "seeds": args.seeds,
                    "public_sha256": donor_sha,
                    "woven_sha256": woven_sha,
                    "trials": trials,
                },
                indent=2,
            )
        )
        return
    report = {
        "seeds": args.seeds,
        "paths": {
            name: {
                "instruction_sha256": sha,
                "runs": [
                    {"seed": seed, **summarize(observe(code, cycles, seed, layout), args.export_issues)}
                    for seed in args.seeds
                ],
            }
            for name, (code, cycles, layout, sha) in cases.items()
        },
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
