"""Build the Stage 1 boundary menu from issued native and sampled public cuts."""

import argparse
from collections import defaultdict
from dataclasses import replace
import gzip
import hashlib
import json
from pathlib import Path

from scripts.research.broadcast_carriers import discover, scalar_witness
from scripts.research.compare_d5_setup_loads import compare
from scripts.research.d5_d9_boundary import port_state_cost
from scripts.research.d5_d9_slot_budget import fixed_cut, read, select
from scripts.research.public_d5_d9_cone import PINS
from scripts.research.ssa_slot_cut import IssuedGraph, backward_reach, work
from scripts.research.two_region_budget import shallow_matches
from scripts.research.two_region_dispatch import native_cut
from solver.count_bounds.boundary_choice import (
    BoundaryProblem,
    ENGINES,
    IssueCharge,
    IssuePath,
    RegionChoice,
    minimum_extra_issues,
    minimum_horizon,
    solve_boundary,
)
from solver.count_bounds.providers import Port, Work
from solver.count_bounds import affine_constant_views as affine


PREFIX = ("D5", "D6", "D7")
SUFFIX = ("D8", "D9")
DEEP = PREFIX + SUFFIX
ENDPOINT = "D10-payload"
BINDING = "retained-hash-binding"
KIET_SHA = "c7b31c595738d19b3e0e8ba1b91f7d226afcecd667f617615c807ab2c5401ea3"


def evidence(path):
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)


def physical(row):
    return row["tick"], row["engine"], row["issue"]


def as_work(row):
    return Work(**{engine: row.get(engine, 0) for engine in ENGINES})


def change(row, *changes):
    return {engine: row.get(engine, 0) + sum(ch.get(engine, 0) for ch in changes) for engine in ENGINES}


def drop(row):
    return {engine: -row.get(engine, 0) for engine in ENGINES}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def native_regions(graph, state_report):
    """Bind the C5 adapters, endpoint and native D7 carry to physical versions."""
    cut = fixed_cut(graph)
    by_seed = {}
    for path in state_report["runs"]:
        restores, words = defaultdict(set), defaultdict(set)
        endpoint = set()
        for tail in path["tails"]:
            round_ = tail["round"]
            if round_ not in (8, 9):
                continue
            (restore,) = tail["restore"]
            slot = physical(restore)
            if (
                tail["encoding"] != "lazy"
                or graph.slots[slot] != restore["slot"]
                or graph.owner[slot] != restore["ssa"]
                or graph.slots[slot][0] != "^"
            ):
                raise ValueError("restoration does not match the native XOR and its owner")
            if not all(physical(source) in cut.retained for source in restore["constant_source"]):
                raise ValueError("C5 setup must be retained")
            restores[round_].add(slot)
            words[round_].add((slot, restore["word"]))
        for tap in path["d10"]:
            for part in ("load", "consumer"):
                point = tap[part]
                slot = physical(point)
                if slot not in cut.retained or graph.slots[slot] != point["slot"]:
                    raise ValueError("terminal payload consumer does not match the base tape")
                endpoint.add(slot)
        if any(len(words[rnd]) != 256 or work(restores[rnd])["arith"] != 256 for rnd in (8, 9)) or len(endpoint) != 512:
            raise ValueError("unexpected adapter or D10 payload extent")
        if not restores[8] <= cut.replacement:
            raise ValueError("D8 adapter is not owned by the native deep cut")
        if not (restores[9] <= cut.replacement or restores[9] <= cut.retained):
            raise ValueError("mixed D9 adapter ownership requires a separate interface")
        edit = path["load_edit"]
        if any(
            edit[key] for key in ("new_load_issues", "new_constant_issues", "new_consumer_issues", "new_scratch_words")
        ):
            raise ValueError("cannot use the zero-marginal endpoint receipt")
        by_seed[path["seed"]] = (restores, endpoint)
    for row in by_seed.values():
        if row != next(iter(by_seed.values())):
            raise ValueError("native adapter issue ownership differs by sample")
    restores, endpoint = next(iter(by_seed.values()))
    body = cut.replacement - restores[8] - restores[9]
    prefix, _ = backward_reach(graph.parents, select(graph, range(5, 8)) & body, graph.slots.keys() - body)
    suffix = body - prefix
    if not suffix or prefix & select(graph, (8, 9)):
        raise ValueError("native prefix is not closed at the requested D7 handoff")
    carry = sorted(
        (p, c, sorted(graph.scratch.get((p, c), ())), (p, c) in graph.memory)
        for c in suffix
        for p in graph.parents[c]
        if p in prefix
    )
    if not carry:
        raise ValueError("native deep cut has no D7 handoff")
    return cut, restores, endpoint, prefix, suffix, carry


def group_issue_sets(ownership, cover):
    """Group the very same physical issues by their alternative users."""
    buckets = defaultdict(dict)
    for path, choices in ownership.items():
        by_site = defaultdict(list)
        for name, sites in choices.items():
            for site in sites:
                by_site[site].append(name)
        grouped = defaultdict(list)
        for site, names in by_site.items():
            key = (site[0], tuple(sorted(names)))
            if not set(names) <= set(cover):
                raise ValueError("ownership names an unregistered provider")
            grouped[key].append(site[1:])
        for key, sites in grouped.items():
            buckets[key][path] = sorted(sites)
    return buckets


def woven_issue_binding(graph, kernel, source, recipe, checked_sites):
    """Rebuild the pinned zero-gap weave and rebind unaffected source issues."""
    facts, pool = affine.families(source)
    program = kernel["instrs"]
    substitutions, retired = affine.cut(
        facts, max(pool.values(), key=len), affine.fixed_slots(source, program), program
    )
    striped, receipt = affine.materialize(kernel, source, recipe=recipe)
    if receipt["additional_bundles"]:
        raise ValueError("woven evidence assumes the original issue ticks")
    original_by_bundle = defaultdict(list)
    for site in sorted(graph.slots.keys() - retired):
        original_by_bundle[site[:2]].append(site)
    discoveries, spare = discover(striped)
    woven, edits = scalar_witness(striped, discoveries, spare)
    edited = set(substitutions)
    for site, _ in zip((s for s in discoveries if s["scalar_eligible"]), spare):
        for coordinate in (site["producer"], *(use[0] for use in site["reads"])):
            tick, engine, index = coordinate
            edited.add(original_by_bundle[tick, engine][index])
    for tick, ordinal, _ in sorted(edits, reverse=True):
        retired.add(original_by_bundle[tick, "valu"].pop(ordinal))
    if checked_sites & (retired | edited):
        raise ValueError("weave changes an anchored original owner")
    binding = {
        old: {"site": (tick, engine, index), "slot": woven["instrs"][tick][engine][index]}
        for (tick, engine), originals in original_by_bundle.items()
        for index, old in enumerate(originals)
        if old in checked_sites
    }
    if binding.keys() != checked_sites:
        raise ValueError("weave did not rebind every anchored source issue")
    return binding


def assemble(
    prefix,
    deep,
    native_report,
    public_report,
    overlap,
    *,
    woven,
    late_receipt=None,
    late_ownership=None,
    timed_binding=None,
    kiet=None,
    woven_recipe=None,
):
    kernel, native_sha = read(Path(f"{prefix}.kernel.json"))
    source, ssa_sha = read(Path(f"{prefix}.ssa.json"))
    if (
        native_sha != native_report["tape_sha256"]
        or ssa_sha != native_report["ssa_sha256"]
        or native_sha != overlap["native"]["kernel_sha256"]
        or native_sha != deep["kernel_sha256"]
        or native_report["donor_sha256"] != PINS[861]
        or public_report["public_tape_sha256"] != PINS[861]
    ):
        raise ValueError("the compared artifacts do not refer to the pinned tapes and SSA")
    header = overlap["native"]["header"]
    if {row["header"] for row in native_report["runs"]} != {header}:
        raise ValueError("typed boundary receipt uses different header geometry")
    graph = IssuedGraph(kernel, source)
    cut, restores, endpoint_sites, head, tail, carry = native_regions(graph, native_report)
    if as_work(work(cut.replacement)) != as_work(deep["replaced"]):
        raise ValueError("native cut fails issue conservation")
    field_groups = public_report["public"][0]["groups"]
    if sum(x is not None for x in (late_receipt, late_ownership, timed_binding)) not in (0, 3):
        raise ValueError("scratch options need the scoped, literal and timed-binding receipts")
    scratch_rows = late_receipt["arms"][str(header)] if late_receipt else None
    literal_variants = {}
    literal_sites = set()
    if scratch_rows:
        if late_ownership["header"] != header:
            raise ValueError("literal ownership receipt is for another header")
        for evidence in late_ownership["audit"].values():
            cohort = tuple(evidence["groups"])
            restore_flows = {
                (tick, engine) for tick, engine, _ in evidence.get("restored_literal_loads", {}).get("from_flow", ())
            }
            changes = {}
            for identity, before, after in evidence["literal_bindings"]:
                before = tuple(before)
                op = graph.model.ssa[graph.owner[before]]
                region = op.get("source_info") or {}
                key = (region.get("round"), region.get("group"), region.get("phase"), op["srcs"][0]["Imm"])
                if op["opcode"] != "const_choice" or tuple(identity) != key or before not in cut.retained:
                    raise ValueError("retained literal identity is not bound to the native tape")
                changes[before] = "load" if tuple(after[:2]) in restore_flows else after[1]
            literal_sites.update(changes)
            literal_variants[cohort] = (changes, evidence)
    scratch_groups = {g for row in scratch_rows["choices"] for g in row["groups"]} if scratch_rows else set()
    if scratch_groups.intersection(field_groups):
        raise ValueError("scratch-table replacement overlaps the packed public cohort")
    groups = sorted(scratch_groups | set(field_groups))
    by_group = native_cut(graph, groups)
    late_slots = set().union(*(full for full, _ in by_group.values()))
    binding_slots = set()
    timed_count = 0
    if scratch_rows:
        timed_rows = timed_binding["rebound_sites"]
        timed_count = len(timed_rows)
        compact = {row["ssa_op"]: row["final_valu_slot"] for row in scratch_rows["timed_control_rebindings"]}
        if compact != {row["owner"]: row["final_valu_slot"] for row in timed_rows}:
            raise ValueError("compact and detailed timed binding evidence differ")
        for row in timed_rows:
            op = row["owner"]
            tag = graph.model.ssa[op].get("region") or {}
            sites = graph.by_owner[op]
            if (
                tag.get("kind") != "hash"
                or tag.get("round") not in (0, 1, 2, 3, 4, 11, 12, 13)
                or len(sites) != 8
                or any(s[1] != "alu" for s in sites)
                or sorted((s[1], graph.slots[s]) for s in sites) != sorted(tuple(s[1:]) for s in row["scalar_slots"])
                or graph.slots[sites[0]][0] != row["final_valu_slot"][1][0]
                or set(sites) - cut.retained
            ):
                raise ValueError("timed vector rebinding does not match eight native ALU issues")
            binding_slots.update(sites)
        if len(binding_slots) != 8 * timed_count or binding_slots & late_slots:
            raise ValueError("rebinding overlaps original late issues or another binding")
    retained_restore = (restores[8] | restores[9]) & cut.retained
    removed_parts = (endpoint_sites, late_slots, binding_slots, retained_restore, literal_sites)
    exterior_removed = set().union(*removed_parts)
    if len(exterior_removed) != sum(map(len, removed_parts)):
        raise ValueError("exterior physical cuts are not disjoint")
    retained = deep["woven_guarded_retained" if woven else "retained"]
    exterior = change(retained, drop(work(exterior_removed)))

    d4, d5, d6, d7, l8, l9 = (Port(f"D{d}:hash-state", "lazy-C5") for d in range(4, 10))
    t8, t9 = (Port(f"D{d}:hash-state", "true") for d in (8, 9))
    const = Port("hash:C5", "retained-constant")
    mixes = {cell: Port(f"{cell}:prehash", "256-canonical-words") for cell in DEEP}
    native_carry = Port("D7:D8-carrier-bank", "native-scratch-and-memory-versions")
    public_carry = Port("D7:D8-carrier-bank", "861-scratch-and-memory-versions")
    native_addr = Port("D10:leaf-address", f"native-header-{header}-window")
    donor_addr = Port("D10:leaf-address", "raw-frozen-coordinate")
    d10_mix = Port("D10:prehash", "256-canonical-words")
    late_cell = {g: f"R14+R15:group-{g}" for g in groups}

    def group_ports(group):
        return tuple(Port(f"R{r}:group-{group}:prehash", "8-canonical-words") for r in (14, 15))

    native_tail_inputs = (d7, l8, l9, t8) if not woven else (d7, t8, t9)
    public_tail_inputs = (d7, t8, t9)
    choices = []
    costs = {}
    site_users = {}
    external = (d4, d5, d6, d7, l8, l9, const)
    demanded = (*mixes.values(), d10_mix, *(p for g in groups for p in group_ports(g)))

    def add(name, cells=(), inputs=(), outputs=(), sites=None, cost=None, authority=None):
        choices.append(RegionChoice(name, cells, inputs, outputs))
        if sites is not None:
            site_users[name] = sites
        if cost is not None:
            costs[name] = (cost, authority)

    for name, sites1, sites2, seam, inputs, addr in (
        ("native", head, tail, native_carry, native_tail_inputs, native_addr),
        ("861", None, None, public_carry, public_tail_inputs, donor_addr),
    ):
        start = (d4, d5, d6)
        first = tuple(mixes[cell] for cell in PREFIX)
        end = (*[mixes[cell] for cell in SUFFIX], addr)
        add(f"{name}:D5-D7", PREFIX, start, (*first, seam), sites1)
        add(f"{name}:D8-D9", SUFFIX, (*inputs, seam), end, sites2)
        add(f"{name}:D5-D9", DEEP, (*start, *inputs), (*first, *end), sites1 | sites2 if sites1 is not None else None)

    kiet_cost = {}
    if kiet:
        if kiet["instruction_sha256"] != KIET_SHA:
            raise ValueError("unknown Kiet deep-region archive")
        native_runs = {row["seed"]: row for row in native_report["runs"]}
        for donor in kiet["runs"]:
            seed = donor["seed"]
            if port_state_cost(native_runs[seed], donor) != native_runs[seed]["interface_c5"]:
                raise ValueError("Kiet does not match the typed restoration contract")
            if (
                donor["mix_words"] != 1280
                or donor["d10_read_formats"] != {"load:0": 256}
                or len(donor["boundary"]["d10"]) != 256
            ):
                raise ValueError("Kiet does not supply the full canonical deep ports")
            matches = compare(donor, overlap["native"])["original_word_overlaps"]
            originals = {
                tuple(record["covering_native_slots"][0]) for record in matches if record["covering_native_slots"]
            }
            if originals - (cut.retained - exterior_removed):
                raise ValueError("Kiet claimed a native LOAD that does not remain in the exterior")
            cost = donor["charged_with_setup_candidate"]
            issues = change(cost, {"load": -len(originals)})
            kiet_cost[str(seed)] = as_work(issues)
        if set(kiet_cost) != {str(r["seed"]) for r in public_report["public"]}:
            raise ValueError("Kiet prices a different set of sampled paths")
        add("865:D5-D9", DEEP, (d4, d5, d6, *public_tail_inputs), (*mixes.values(), donor_addr))
        add(
            "865:D5-D10",
            (*DEEP, ENDPOINT),
            (d4, d5, d6, *public_tail_inputs),
            (*mixes.values(), d10_mix),
            sites=endpoint_sites,
        )

    # The full extent can discharge its own endpoint address without exposing
    # a raw-pointer port. The separately selectable endpoint models the same
    # issues and lets the compiler keep the physically rebased native cut.
    for name, addr, sites in (("native", native_addr, head | tail), ("861", donor_addr, None)):
        add(
            f"{name}:D5-D10",
            (*DEEP, ENDPOINT),
            (
                d4,
                d5,
                d6,
                *(native_tail_inputs if name == "native" else public_tail_inputs),
                *((t9,) if name == "native" and not woven else ()),
            ),
            (*mixes.values(), d10_mix),
            sites | endpoint_sites if sites is not None else endpoint_sites,
        )
        add(f"endpoint:{name}", (ENDPOINT,), (addr, t9), (d10_mix,), endpoint_sites)
    add("restore:D8", inputs=(l8, const), outputs=(t8,), sites=restores[8])
    add("restore:D9", inputs=(l9, const), outputs=(t9,), sites=restores[9])

    for group, (sites, _) in by_group.items():
        add(f"late:keep-{group}", (late_cell[group],), outputs=group_ports(group), sites=sites)
    add(
        "late:861-packed",
        tuple(late_cell[g] for g in field_groups),
        outputs=tuple(p for g in field_groups for p in group_ports(g)),
    )

    tracks = [(*DEEP, ENDPOINT), tuple(late_cell.values())]
    exclusions, implications = [], []
    if scratch_rows:
        tracks.append((BINDING,))
        add("binding:keep", (BINDING,), sites=binding_slots)
        if timed_count:
            add(
                "binding:timed-vector",
                (BINDING,),
                cost=Work(valu=timed_count),
                authority=f"7731167b timed rebinding, original tape {native_sha}",
            )
        for row in scratch_rows["choices"]:
            cohort = row["groups"]
            name = f"late:scratch-{len(cohort)}"
            old = work(set().union(*(by_group[group][0] for group in cohort)))
            literal_forms, evidence = literal_variants[tuple(cohort)]
            effective = work(
                (index, literal_forms.get(site, site[1]), 0) for index, site in enumerate(sorted(literal_sites))
            )
            literal_delta = change(effective, drop(work(literal_sites)))
            if change(evidence["packet"], literal_delta) != change(row["scoped_issue_delta"]):
                raise ValueError("scratch and literal physical charges differ from the scoped receipt")
            mode = Port("retained-literal-forms", name)
            add(
                name,
                tuple(late_cell[g] for g in cohort),
                inputs=(mode,),
                outputs=tuple(p for g in cohort for p in group_ports(g)),
                cost=as_work(change(old, evidence["packet"])),
                authority=f"7731167b scoped R14/R15 packet proof:{digest(evidence['packet'])}",
            )
            add(
                f"literals:{name}",
                ("retained-literal-binding",),
                outputs=(mode,),
                cost=as_work(effective),
                authority=f"7731167b retained literal issue bindings:{digest(evidence['literal_bindings'])}",
            )
            implications.append((f"literals:{name}", name))
            exclusions.append((name, "late:861-packed"))
        tracks.append(("retained-literal-binding",))
        add("literals:keep", ("retained-literal-binding",), sites=literal_sites)

    by_seed = {run["seed"]: run for run in overlap["comparison"]}
    ownership = {}
    credit = {}
    for row in public_report["public"]:
        seed = row["seed"]
        scan = row["ownership"]
        old = by_seed[seed]
        deep_matches = {
            tuple(match["donor_slot"]): tuple(match["covering_native_slots"][0])
            for match in old["original_word_overlaps"]
            if match["covering_native_slots"]
        }
        stable_early_physical = {(pc, i): (tick, "load", i) for tick, pc, i in scan["early_load_coordinates"]}
        deep_granted = {stable_early_physical[pos] for pos in deep_matches}
        shallow = shallow_matches(row, overlap["native"])
        late_granted = {tuple(x["donor_site"]) for x in shallow}
        matched_native = set(deep_matches.values()) | {tuple(x["native_site"]) for x in shallow}
        if len(matched_native) != len(deep_granted) + len(late_granted) or matched_native - (
            cut.retained - exterior_removed
        ):
            raise ValueError("raw original-word credit is not disjoint native exterior work")
        first, last, late = (set(map(tuple, scan[key])) for key in ("prefix", "suffix", "late"))
        if as_work(work(first | last)) != as_work(row["deep"]["issued"]) or as_work(
            work(first | last | late)
        ) != as_work(row["deep_late_union"]["issued"]):
            raise ValueError("public physical cut does not conserve the original issue unions")
        if deep_granted & late or late_granted & (first | last):
            raise ValueError("raw reuse de-duplicates a cross-region issue twice")
        first -= deep_granted
        last -= deep_granted
        late -= late_granted
        public_sites = {
            "861:D5-D7": first,
            "861:D8-D9": last,
            "861:D5-D9": first | last,
            "861:D5-D10": first | last,
            "late:861-packed": late,
        }
        identity = f"{PINS[861]}:seed={seed}"
        ownership[str(seed)] = {name: {(native_sha, *site) for site in sites} for name, sites in site_users.items()}
        for name, sites in public_sites.items():
            ownership[str(seed)].setdefault(name, set()).update((identity, *site) for site in sites)
        credit[seed] = {
            "deep_raw_reuse": len(deep_granted),
            "late_raw_reuse": len(late_granted),
            "deep_raw_native_sites": sorted(deep_matches.values()),
            "public_carry_words": scan["carry_words"],
            "public_carry_sha256": scan["carry_sha256"],
        }

    buckets = group_issue_sets(ownership, [choice.id for choice in choices])
    charges, rows = [], defaultdict(dict)
    for (tape, users), sites in sorted(buckets.items()):
        # The provenance includes the native tape digest or the public
        # tape digest and realized path, plus every original issue identity.
        name = f"physical:{len(charges)}"
        charges.append(IssueCharge(name, users, f"{tape}:{digest(sites)}"))
        for path in ownership:
            rows[path][name] = as_work(work(sites.get(path, ())))
    if kiet_cost:
        charge = "scope:865"
        charges.append(
            IssueCharge(charge, ("865:D5-D9", "865:D5-D10"), f"{KIET_SHA}:11710135 deep union and typed inputs")
        )
        for path in ownership:
            rows[path][charge] = kiet_cost[path]
    for name, (cost, authority) in costs.items():
        charge = f"scoped:{name}"
        charges.append(IssueCharge(charge, (name,), authority))
        for path in ownership:
            rows[path][charge] = cost
    paths = tuple(IssuePath(path, as_work(exterior), rows[path]) for path in ownership)
    problem = BoundaryProblem(
        tuple(tracks), external, demanded, tuple(choices), tuple(charges), paths, tuple(exclusions), tuple(implications)
    )
    anchor = None
    if scratch_rows and woven_recipe:
        two = next(row for row in scratch_rows["choices"] if len(row["groups"]) == 2)
        modes, evidence = literal_variants[tuple(two["groups"])]
        own = set().union(*(by_group[g][0] for g in two["groups"]))
        binding = woven_issue_binding(graph, kernel, source, woven_recipe, own | modes.keys())
        anchor = {
            "packet_sites": [binding[site] for site in sorted(own)],
            "literal_sites": [binding[site] for site in sorted(modes)],
            "packet_delta": change(evidence["packet"]),
            "literal_delta": change(evidence["literals"]),
        }
    meta = {
        "header": header,
        "woven": woven,
        "native_tape": native_sha,
        "native_d7_carry_sha256": digest(carry),
        "native_d7_carry_edges": len(carry),
        "raw_origin_and_public_carry": credit,
        "restoration": {f"D{r}": work(sites) for r, sites in sorted(restores.items())},
        "native_d10_endpoint": work(endpoint_sites),
        "timed_retained_rebindings": timed_count,
        "original_tree_issue_sites": [row["slot"] for row in overlap["native"]["loads"]],
        "cross_menu_exclusions": exclusions,
        "scratch_two_anchor_authority": anchor,
        "kiet_registered": bool(kiet_cost),
    }
    return problem, meta


def require_public(problem):
    """Exclude native deep extents while leaving the public boundary movable."""
    return tuple(c.id for c in problem.choices if c.id.startswith("native:D5"))


def free_restores(problem, rounds):
    """Sensitivity only based on the two exact authorization sets."""
    reusable = {f"restore:D{rnd}" for rnd in rounds}
    names = {charge.id for charge in problem.charges if set(charge.users) <= reusable}
    return replace(
        problem,
        paths=tuple(
            replace(path, charges={name: Work() if name in names else cost for name, cost in path.charges.items()})
            for path in problem.paths
        ),
    )


def analyze(problem, horizon, *, pooled=False):
    forbid = require_public(problem)
    scenarios = {
        "choose_all": ((), ()),
        "choose_public_extent": ((), forbid),
        "public_packed": (("late:861-packed",), forbid),
    }
    for name in ("late:scratch-2", "late:scratch-3", "binding:timed-vector"):
        if any(choice.id == name for choice in problem.choices):
            scenarios[name] = ((name,), forbid)
    if any(choice.id.startswith("865:") for choice in problem.choices):
        no_861 = tuple(choice.id for choice in problem.choices if choice.id.startswith("861:"))
        scenarios["865_deep"] = ((), (*forbid, *no_861))
        scenarios["861_deep"] = (
            (),
            (*forbid, *(choice.id for choice in problem.choices if choice.id.startswith("865:"))),
        )
    analyses = {}
    engines = ("arith", "load", "store", "flow") if pooled else ENGINES
    for name, (req, exc) in scenarios.items():
        analyses[name] = {
            "target": solve_boundary(problem, horizon, pooled=pooled, require=req, forbid=exc),
            "optimum": minimum_horizon(problem, horizon, horizon + 75, pooled=pooled, require=req, forbid=exc),
            "one_resource_relief": {
                engine: minimum_extra_issues(problem, horizon, engine, pooled=pooled, require=req, forbid=exc)
                for engine in engines
            },
            "standalone_resource_deficits": {
                engine: minimum_extra_issues(
                    problem, horizon, engine, pooled=pooled, require=req, forbid=exc, keep_other_limits=False
                )
                for engine in engines
            },
        }
    if pooled:
        analyses["unproved_free_restore_sensitivity"] = {
            "+".join(f"D{rnd}" for rnd in rounds): {
                "target": solve_boundary(free_restores(problem, rounds), horizon, pooled=True, forbid=forbid),
                "missing_arithmetic": minimum_extra_issues(
                    free_restores(problem, rounds), horizon, "arith", pooled=True, forbid=forbid
                ),
            }
            for rounds in ((8,), (9,), (8, 9))
        }
    return analyses


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native_prefix", type=Path)
    parser.add_argument("--budget", type=Path, required=True)
    parser.add_argument("--typed", type=Path, required=True)
    parser.add_argument("--public-ownership", type=Path, required=True)
    parser.add_argument("--raw-overlap", type=Path, required=True)
    parser.add_argument("--late-receipt", type=Path)
    parser.add_argument("--late-ownership", type=Path)
    parser.add_argument("--timed-binding", type=Path)
    parser.add_argument("--complementary", type=Path)
    parser.add_argument("--woven-image", type=Path)
    parser.add_argument("--woven-recipes", type=Path)
    parser.add_argument("--retained-setup", type=Path)
    parser.add_argument("--marginal-frame", type=Path)
    parser.add_argument("--full-exterior-frame", type=Path)
    parser.add_argument("--endpoint-narrow", type=Path)
    parser.add_argument("--endpoint-all", type=Path)
    parser.add_argument("--witnessed-scalar-bindings", type=Path)
    parser.add_argument("--r4-egress", type=Path)
    parser.add_argument("--kiet-typed", type=Path)
    parser.add_argument("--woven", action="store_true")
    args = parser.parse_args()
    budget, typed, ownership, raw = (
        json.loads(path.read_bytes()) for path in (args.budget, args.typed, args.public_ownership, args.raw_overlap)
    )
    deep = budget["guarded"][str(raw["native"]["header"])] if args.woven else budget["graded"]
    late = json.loads(args.late_receipt.read_bytes()) if args.late_receipt else None
    late_ownership = json.loads(args.late_ownership.read_bytes()) if args.late_ownership else None
    binding = json.loads(args.timed_binding.read_bytes()) if args.timed_binding else None
    kiet = evidence(args.kiet_typed) if args.kiet_typed else None
    recipe_file = args.woven_recipes / f"header-{raw['native']['header']}.json" if args.woven_recipes else None
    recipe = json.loads(recipe_file.read_bytes()) if recipe_file else None
    problem, metadata = assemble(
        args.native_prefix,
        deep,
        typed,
        ownership,
        raw,
        woven=args.woven,
        late_receipt=late,
        late_ownership=late_ownership,
        timed_binding=binding,
        kiet=kiet,
        woven_recipe=recipe,
    )
    report = {
        "authority": metadata,
        "horizon": budget["horizon"],
        "fixed_binding": analyze(problem, budget["horizon"]),
        "pooled_arithmetic_relaxation": analyze(problem, budget["horizon"], pooled=True),
    }
    if args.retained_setup and not (
        args.complementary and args.woven_image and metadata["scratch_two_anchor_authority"]
    ):
        raise ValueError("retained setup needs the woven complementary and exact native anchor evidence")
    if (args.marginal_frame or args.full_exterior_frame or args.r4_egress) and not args.retained_setup:
        raise ValueError("the marginal frame scope is priced with the retained-setup receipt")
    if (args.endpoint_narrow and not args.marginal_frame) or (args.endpoint_all and not args.full_exterior_frame):
        raise ValueError("the endpoint receipt requires the matching frame scope")
    if args.complementary:
        if not args.woven:
            raise ValueError("the complementary receipt is for the woven exteriors")
        from scripts.research.stage1_complementary_boundaries import summarize_complementary

        complementary = evidence(args.complementary)
        woven_image = json.loads(args.woven_image.read_bytes())["instrs"] if args.woven_image else None
        report["complementary"] = summarize_complementary(
            complementary, ownership, deep, metadata, budget["horizon"], woven_image=woven_image
        )
        if woven_image and metadata["scratch_two_anchor_authority"]:
            report["anchored_complementary"] = summarize_complementary(
                complementary,
                ownership,
                deep,
                metadata,
                budget["horizon"],
                woven_image=woven_image,
                anchor=True,
            )
            if args.retained_setup:
                setup = evidence(args.retained_setup)
                frame = evidence(args.marginal_frame) if args.marginal_frame else None
                broad_frame = evidence(args.full_exterior_frame) if args.full_exterior_frame else None
                narrow_endpoint = evidence(args.endpoint_narrow) if args.endpoint_narrow else None
                broad_endpoint = evidence(args.endpoint_all) if args.endpoint_all else None
                scalar_bindings = evidence(args.witnessed_scalar_bindings) if args.witnessed_scalar_bindings else None
                report["anchored_retained_setup"] = summarize_complementary(
                    complementary,
                    ownership,
                    deep,
                    metadata,
                    budget["horizon"],
                    woven_image=woven_image,
                    anchor=True,
                    setup=setup,
                    frame=frame,
                    broad_frame=broad_frame,
                    narrow_endpoint=narrow_endpoint,
                    broad_endpoint=broad_endpoint,
                    bindings=scalar_bindings,
                )
                if args.r4_egress:
                    r4 = evidence(args.r4_egress)
                    if (
                        r4["ownership_sha256"] != hashlib.sha256(args.complementary.read_bytes()).hexdigest()
                        or r4["startup_sha256"] != hashlib.sha256(args.retained_setup.read_bytes()).hexdigest()
                    ):
                        raise ValueError("R4 release was proved against another ownership or liveness receipt")
                    report["anchored_r4_egress"] = summarize_complementary(
                        complementary,
                        ownership,
                        deep,
                        metadata,
                        budget["horizon"],
                        woven_image=woven_image,
                        anchor=True,
                        setup=setup,
                        frame=frame,
                        broad_frame=broad_frame,
                        narrow_endpoint=narrow_endpoint,
                        broad_endpoint=broad_endpoint,
                        bindings=scalar_bindings,
                        r4_retirements=r4,
                    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
