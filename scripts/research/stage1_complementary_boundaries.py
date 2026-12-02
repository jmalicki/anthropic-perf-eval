"""Factor complementary source-cut receipts into issue-level Stage 1 choices."""

from collections import defaultdict
from dataclasses import replace
from itertools import product
import hashlib
import json

from problem import SCRATCH_SIZE, VLEN
from scripts.research.public_d5_d9_cone import PINS
from scripts.research.ssa_slot_cut import work
from solver.count_bounds.boundary_choice import (
    BoundaryProblem,
    IssueCharge,
    IssuePath,
    RegionChoice,
    minimum_extra_issues,
    minimum_horizon,
    solve_boundary,
)
from solver.count_bounds.providers import Port, Work

from scripts.research.stage1_boundary_experiment import as_work, change, digest, drop


SECTIONS = ("prefix012", "prefix34", "terminal10", "wrap11_13", "late14_15", "final_values")
WOVEN = "c0be3d0103526cdd73507a8cae76cfe806c8d1cd390a0d9f8d0e50294ca09139"


def source_digest(issues):
    return digest(sorted(issues))


def activation_patterns(truth, size):
    """Factor a truth table into positive donor and native choice patterns."""
    terms = {(mask, size - 1 - mask) for mask in range(size) if (truth >> mask) & 1}
    primes = set()
    while terms:
        next_terms = set()
        for selected, retained in terms:
            others = [
                (selected ^ bit, retained ^ bit)
                for bit in (1 << i for i in range(size.bit_length() - 1))
                if (selected | retained) & bit and (selected ^ bit, retained ^ bit) in terms
            ]
            if not others:
                primes.add((selected, retained))
            for other_selected, other_retained in others:
                next_terms.add((selected & other_selected, retained & other_retained))
        terms = next_terms
    expected = sum(
        1 << mask for mask in range(size) if any(mask & wanted == wanted and not mask & kept for wanted, kept in primes)
    )
    if expected != truth:
        raise ValueError("factored physical activation does not reproduce the receipt")
    return tuple(sorted(primes))


def factor(record, raw_native, setup=None, r4=None):
    """Check physical union conservation and factor issue activation tables."""
    rows = record["trials"]
    size = 1 << len(SECTIONS)
    by_mask, masks = {}, []
    positions = {section: 1 << i for i, section in enumerate(SECTIONS)}
    for row in rows:
        mask = sum(positions[cell] for cell in row["sections"])
        if mask in by_mask or not 0 < mask < size or len(set(row["sections"])) != len(row["sections"]):
            raise ValueError("duplicated or unknown complementary extent")
        by_mask[mask] = row
        masks.append(mask)
    if by_mask.keys() != set(range(1, size)):
        raise ValueError("complementary proof does not cover every port subset")

    def decode(buckets):
        active = {}
        for bucket in buckets:
            truth = int(bucket["mask"], 16)
            if truth <= 0 or truth.bit_length() > len(masks):
                raise ValueError("invalid issue membership mask")
            normalized = sum(1 << mask for i, mask in enumerate(masks) if (truth >> i) & 1)
            sites = set(map(tuple, bucket["issues"]))
            if len(sites) != len(bucket["issues"]) or work(sites) != bucket["work"]:
                raise ValueError("invalid factored physical membership")
            for site in sites:
                if site in active:
                    raise ValueError("duplicate physical release or donor charge")
                active[site] = normalized
        return active

    issue_truth = {
        "native": decode(record["membership"]["released_original"]),
        "861": decode(record["membership"]["required_donor"]),
    }

    restorable = set(issue_truth["native"])
    donor_new = issue_truth["861"]
    native_deep = set(map(tuple, record["native_deep_issues"]))
    public_deep = set(map(tuple, record["public_deep_issues"]))
    if (
        restorable & native_deep
        or set(donor_new) & public_deep
        or source_digest(native_deep) != record["native_deep_sha256"]
    ):
        raise ValueError("complementary work overlaps an already charged deep issue")
    for mask, row in by_mask.items():
        before, after = (
            {site for site, truth in issue_truth[family].items() if (truth >> mask) & 1} for family in ("native", "861")
        )
        for atoms, work_key, sha_key in (
            (before, "released_original", "released_sha256"),
            (after, "required_donor", "donor_additional_sha256"),
        ):
            if source_digest(atoms) != row[sha_key] or work(atoms) != row[work_key]:
                raise ValueError("complementary membership and issue counts differ")
        matches = {
            tuple(match["donor"]): tuple(match["retained_native"])
            for match in row.get("same_original_tree_vectors", ())
        }
        if (
            set(matches) - after
            or len(set(matches.values())) != len(matches)
            or set(matches.values()) - raw_native
            or set(matches.values()) & (restorable | native_deep)
            or any(source[1] != "load" or native[1] != "load" for source, native in matches.items())
        ):
            raise ValueError("matched donor LOAD has no distinct retained original-tree authority")

    for mask, row in by_mask.items():
        for match in row.get("same_original_tree_vectors", ()):
            donor_new[tuple(match["donor"])] &= ~(1 << mask)

    if setup:
        if [row["sections"] for row in setup["trials"]] != [row["sections"] for row in rows]:
            raise ValueError("setup liveness does not use the same ordered region masks")
        additional = decode(setup["membership"])
        fixed_pins = {
            tuple(site)
            for field in (
                "held_adapter_producers",
                "literal_binding_reservations",
                "held_control",
                "held_deep_raw_sources",
            )
            for site in setup[field]
        }
        if set(additional) & (fixed_pins | native_deep):
            raise ValueError("startup removal retires a pinned issue or charges the deep cut twice")
        retained_shallow = {row["site"]: {tuple(site) for site in row["held_shallow_sources"]} for row in setup["raw"]}
        for index, mask in enumerate(masks):
            released = {site for site, truth in additional.items() if (truth >> mask) & 1}
            scoped = setup["trials"][index]["startup_credit"]
            claimed = {tuple(match["retained_native"]) for match in by_mask[mask].get("same_original_tree_vectors", ())}
            if (
                work(released) != scoped
                or released & retained_shallow[index]
                or retained_shallow[index] != claimed
                or any((issue_truth["native"].get(site, 0) >> mask) & 1 for site in released)
            ):
                raise ValueError("setup release disagrees with its scope or a surviving raw-word loan")
        for site, truth in additional.items():
            issue_truth["native"][site] = issue_truth["native"].get(site, 0) | truth
        restorable.update(additional)

    if r4:
        selection = {"prefix012", "prefix34", "wrap11_13", "late14_15"}
        if set(r4["selection"]) != selection:
            raise ValueError("R4 retirement is certified for the four-cell extent")
        (mask,) = [mask for mask, row in by_mask.items() if set(row["sections"]) == selection]
        charged_donor = public_deep | {site for site, flags in donor_new.items() if (flags >> mask) & 1}
        removed_native = native_deep | {site for site, flags in issue_truth["native"].items() if (flags >> mask) & 1}
        readers = set(map(tuple, r4["native_old_readers_all_retired"]))
        retired = {tuple(row["issue"]) for row in r4["retired_issues"]}
        ports = r4["operand_ports"]
        if (
            retired & removed_native
            or work(retired) != r4["native_only_credit"]
            or len(readers) != 32
            or readers - removed_native
            or len(ports) != 256
            or {row["item"] for row in ports} != set(range(256))
        ):
            raise ValueError("R4 producer or consumer physical ownership is incomplete")
        for port in ports:
            if (
                tuple(port["native_full_lazy_state"][:3]) in removed_native
                or tuple(port["native_retired_binary_bit"][:3]) not in retired
                or tuple(port["donor_paid_signed_offset"][:3]) not in charged_donor
                or not port["paid_donor_consumers"]
                or any(tuple(site[:3]) not in charged_donor for site in port["paid_donor_consumers"])
                or port["minimum_observed_donor_offset_to_reader_gap"] < 1
            ):
                raise ValueError("R4 has an unbound full-state offer or signed-offset consumer")
        for site in retired:
            issue_truth["native"][site] = issue_truth["native"].get(site, 0) | (1 << mask)
        restorable.update(retired)
        by_mask[mask] = by_mask[mask] | {"r4_credit": r4["native_only_credit"]}

    grouped = defaultdict(set)
    for family, active in issue_truth.items():
        by_truth = defaultdict(set)
        for site, truth in active.items():
            by_truth[truth].add(site)
        for truth, sites in by_truth.items():
            if family == "native":
                truth = ((1 << size) - 1) ^ truth
            terms = activation_patterns(truth, size)
            if terms:
                grouped[family, terms].update(sites)
    return grouped, restorable, by_mask


def map_woven_sites(records, code, pc_by_tick):
    """Identify an unchanged native physical issue after weave relocation."""
    sites = set()
    for record in records:
        tick, engine, _ = record["site"]
        pc = pc_by_tick[str(tick)]
        matches = [i for i, op in enumerate(code[pc].get(engine, ())) if op == record["slot"]]
        if len(matches) != 1:
            raise ValueError("unchanged anchor issue fails to bind in the executed woven tape")
        sites.add((tick, engine, matches[0]))
    if len(sites) != len(records):
        raise ValueError("overlapping anchor issue identities")
    return sites


def complementary_model(
    artifact, deep_report, scope, metadata, *, woven_image=None, anchor=False, setup=None, r4_retirements=None
):
    """Keep the 861 deep cut fixed while choosing genuinely independent exterior cells.

    The worker's union receipts are truth-table evidence for individual
    issue ownership. The solver receives region variables and activation
    clauses. None of the rows becomes a whole-kernel choice.
    """
    if (
        artifact["schema"] != "sampled-whole-tape-exterior/v1"
        or artifact["public_sha256"] != PINS[861]
        or artifact["woven_sha256"] != WOVEN
    ):
        raise ValueError("complementary receipt does not use the pinned tapes")
    header = metadata["header"]
    public = {row["seed"]: row for row in deep_report["public"]}
    seeds = artifact["seeds"]
    if woven_image is not None:
        canonical_code = json.dumps(woven_image, separators=(",", ":")).encode()
        if hashlib.sha256(canonical_code).hexdigest() != WOVEN:
            raise ValueError("the woven image does not match the complementary instruction digest")
    if setup and (
        setup["schema"] != "whole-tape-exterior-startup/v1"
        or set(setup["trials"]) != {str(seed) for seed in artifact["seeds"]}
    ):
        raise ValueError("unknown or incomplete setup liveness receipt")
    r4_by_seed = (
        {row["seed"]: row for row in r4_retirements["rows"] if row["header"] == metadata["header"]}
        if r4_retirements
        else {}
    )
    if r4_retirements and (
        r4_retirements["schema"] != "r4-egress-provider/v1" or r4_by_seed.keys() != set(artifact["seeds"])
    ):
        raise ValueError("R4 receipt has different paths or policy")
    if anchor and woven_image is None:
        raise ValueError("the anchored scope needs the actual woven image")
    if set(seeds) != public.keys():
        raise ValueError("complementary and typed deep profiles differ in sampled paths")
    canonical = {cell: Port(f"{cell}:boundary", "observed-canonical-u32") for cell in SECTIONS}
    tracks = (SECTIONS[:2], (SECTIONS[2],), SECTIONS[3:5], (SECTIONS[5],), ("deep",))
    choices, offers = [], defaultdict(list)
    for family in ("native", "861"):
        for track in tracks[:-1]:
            extents = [track[i : i + 1] for i in range(len(track))]
            if len(track) > 1:
                extents.append(track)
            for extent in extents:
                name = f"{family}:{'+'.join(extent)}"
                choices.append(RegionChoice(name, extent, outputs=tuple(canonical[key] for key in extent)))
                for key in extent:
                    offers[family, key].append(name)
    d10_raw = Port("D10:launch", "frozen-raw-leaf-address")
    switches = [(f"restoration:{r}", Port(f"{r}:state", "lazy"), Port(f"{r}:state", "true")) for r in ("D8", "D9")]
    choices.append(RegionChoice("861:deep", ("deep",), tuple(t for _, _, t in switches), (d10_raw,)))
    for name, lazy, true in switches:
        choices.append(RegionChoice(name, (), (lazy,), (true,)))

    base = scope["woven_guarded_retained"]
    anchor_scope = metadata["scratch_two_anchor_authority"] if anchor else None
    charges = [
        IssueCharge("deep", ("861:deep",), f"{PINS[861]} retained deep-tape version receipts"),
        *(IssueCharge(name, (name,), f"{metadata['native_tape']}:{name}:reaching C5 proof") for name, _, _ in switches),
    ]
    if anchor:
        charges.append(
            IssueCharge(
                "scratch-two", tuple(offers["native", "late14_15"]), "7731167b packet provider at native groups 0 and 1"
            )
        )
    paths, by_seed = [], {}
    immutable_xors = None
    for seed in seeds:
        row = artifact["trials"][str(seed)][str(header)]
        known_original = set(map(tuple, metadata["original_tree_issue_sites"]))
        setup_path = setup["trials"][str(seed)][str(header)] if setup else None
        if setup_path and set(map(tuple, setup_path["held_deep_raw_sources"])) != set(
            map(tuple, metadata["raw_origin_and_public_carry"][seed]["deep_raw_native_sites"])
        ):
            raise ValueError("startup audit and deep donor disagree on exact shared raw sources")
        part, native_union, by_mask = factor(row, known_original, setup_path, r4_by_seed.get(seed))
        if setup:
            for baseline, price in zip(row["trials"], setup_path["trials"], strict=True):
                mask = sum(1 << SECTIONS.index(section) for section in baseline["sections"])
                by_mask[mask] = by_mask[mask] | {"startup_credit": price["startup_credit"]}
        paired = row["prehash_ports"]
        if (
            len(paired) != 4096
            or {(p["round"], p["item"]) for p in paired}
            != {(round_, lane) for round_ in range(16) for lane in range(256)}
            or any(p["kind"] != "u32 prehash word" or len(p["native"]) != 4 or len(p["donor"]) != 4 for p in paired)
        ):
            raise ValueError("incomplete canonical prehash identity evidence")
        owned_deep = row["priced_deep"]
        sites = public[seed]["ownership"]
        exact = set(map(tuple, sites["prefix"])) | set(map(tuple, sites["suffix"]))
        if row["public_deep_sha256"] != source_digest(exact) or owned_deep != work(exact):
            raise ValueError("joint worker and typed model did not use the same paid deep issues")
        by_seed[str(seed)] = by_mask
        credit = metadata["raw_origin_and_public_carry"][seed]["deep_raw_reuse"]
        exterior = change(base, drop(work(native_union)))
        initial = {
            "deep": as_work(change(owned_deep, {"load": -credit})),
            **{name: as_work(metadata["restoration"][name.split(":")[1]]) for name, _, _ in switches},
        }
        if anchor:
            recorded_pc = row["native_pc_by_tick"]
            packet = map_woven_sites(anchor_scope["packet_sites"], woven_image, recorded_pc)
            literals = map_woven_sites(anchor_scope["literal_sites"], woven_image, recorded_pc)
            deep_owned = set(map(tuple, row["native_deep_issues"]))
            if (
                packet & literals
                or (packet | literals) & deep_owned
                or not packet <= native_union
                or literals & native_union
                or (packet | literals) & known_original
            ):
                raise ValueError("scratch anchor is not disjoint from steady setup or priced deep work")
            late_bit = 1 << SECTIONS.index("late14_15")
            for (family, terms), atoms in part.items():
                if family != "native" or not packet & atoms:
                    continue
                if terms != ((0, late_bit),):
                    raise ValueError("the original terminal packet has a nonlocal native owner")
            exterior = change(exterior, anchor_scope["literal_delta"])
            initial["scratch-two"] = as_work(change(work(packet), anchor_scope["packet_delta"]))
        else:
            packet = set()
        for (family, terms), atoms in sorted(part.items()):
            if family == "native":
                atoms = atoms - packet
                if not atoms:
                    continue
            conditions = set()
            for donate, retain in terms:
                per_cell = [
                    offers["861" if donate & (1 << i) else "native", section]
                    for i, section in enumerate(SECTIONS)
                    if (donate | retain) & (1 << i)
                ]
                conditions.update(tuple(sorted(set(choice))) for choice in product(*per_cell))
            clauses = tuple(sorted(conditions, key=lambda c: (len(c), c)))
            essential = []
            for clause in clauses:
                if not any(set(other) <= set(clause) for other in essential):
                    essential.append(clause)
            name = f"{seed}:{family}:issues:{len(charges)}"
            authority = (WOVEN if family == "native" else PINS[861]) + ":" + source_digest(atoms)
            charges.append(
                IssueCharge(
                    name,
                    tuple(c[0] for c in essential if len(c) == 1),
                    authority,
                    tuple(c for c in essential if len(c) > 1),
                )
            )
            initial[name] = as_work(work(atoms))
        if anchor and setup:
            excluded = native_union | deep_owned | literals
            available = {
                (int(tick), "valu", i): tuple(op)
                for tick, pc in row["native_pc_by_tick"].items()
                for i, op in enumerate(woven_image[pc].get("valu", ()))
                if op[0] in ("^", ">>") and (int(tick), "valu", i) not in excluded
            }
            immutable_xors = (
                available
                if immutable_xors is None
                else {site: op for site, op in immutable_xors.items() if available.get(site) == op}
            )
        paths.append(IssuePath(str(seed), as_work(exterior), initial))

    # A region whose ownership is unchanged in this sampled cut still has an
    # explicit authorized zero marginal issue row.
    for choice in choices:
        if not any(choice.id in charge.users or any(choice.id in c for c in charge.together) for charge in charges):
            charges.append(IssueCharge(f"unchanged:{choice.id}", (choice.id,), "issued ownership union"))
    paths = tuple(
        IssuePath(path.id, path.background, {charge.id: path.charges.get(charge.id, Work()) for charge in charges})
        for path in paths
    )
    problem = BoundaryProblem(
        tracks,
        tuple(lazy for _, lazy, _ in switches),
        (*canonical.values(), d10_raw),
        tuple(choices),
        tuple(charges),
        paths,
    )
    return problem, by_seed, immutable_xors


def summarize_complementary(
    artifact,
    deep_report,
    scope,
    metadata,
    horizon,
    *,
    woven_image=None,
    anchor=False,
    setup=None,
    frame=None,
    broad_frame=None,
    narrow_endpoint=None,
    broad_endpoint=None,
    bindings=None,
    r4_retirements=None,
):
    problem, by_seed, immutable_xors = complementary_model(
        artifact,
        deep_report,
        scope,
        metadata,
        woven_image=woven_image,
        anchor=anchor,
        setup=setup,
        r4_retirements=r4_retirements,
    )
    by_name = {choice.id: choice for choice in problem.choices}
    report = {}
    for kind in ("fixed_binding", "pooled_arithmetic_relaxation"):
        pooled = kind == "pooled_arithmetic_relaxation"
        best = minimum_horizon(problem, horizon, horizon + 75, pooled=pooled)
        chosen = tuple(
            cell
            for name in best.get("selected", ())
            if name.startswith("861:")
            for cell in by_name[name].cells
            if cell in SECTIONS
        )
        mask = sum(1 << SECTIONS.index(cell) for cell in chosen)
        if mask:
            for path in problem.paths:
                row = by_seed[path.id][mask]
                expected = change(
                    scope["woven_guarded_retained"],
                    drop(row["released_original"]),
                    row["required_donor"],
                    {"load": -len(row.get("same_original_tree_vectors", ()))},
                    drop(row.get("startup_credit", {})),
                    drop(row.get("r4_credit", {})),
                    *(
                        {
                            engine: getattr(path.charges[name], engine)
                            for engine in ("alu", "valu", "load", "store", "flow")
                        }
                        for name in ("deep", "restoration:D8", "restoration:D9")
                    ),
                )
                if anchor:
                    anchored = metadata["scratch_two_anchor_authority"]
                    expected = change(
                        expected,
                        anchored["literal_delta"],
                        anchored["packet_delta"] if "late14_15" not in chosen else {},
                    )
                if pooled:
                    expected = {
                        "arith": expected["alu"] + 8 * expected["valu"],
                        **{e: expected[e] for e in ("load", "store", "flow")},
                    }
                if expected != best["issue_totals"][path.id]:
                    raise ValueError("selected model sum differs from the direct physical union")
        report[kind] = {
            "target": solve_boundary(problem, horizon, pooled=pooled),
            "optimum": best,
            "chosen_public_extents": chosen,
            "one_resource_relief": {
                e: minimum_extra_issues(problem, horizon, e, pooled=pooled)
                for e in (("arith", "load", "store", "flow") if pooled else ("alu", "valu", "load", "store", "flow"))
            },
            "selected_ownership": {
                seed: {
                    "trial_index": next(
                        i
                        for i, row in enumerate(artifact["trials"][seed][str(metadata["header"])]["trials"])
                        if set(row["sections"]) == set(chosen)
                    ),
                    **{
                        k: rows[mask][k]
                        for k in (
                            "incoming_ports",
                            "observed_store_effect_words",
                            "startup_credit",
                            "r4_credit",
                            "released_sha256",
                            "donor_additional_sha256",
                        )
                        if k in rows[mask]
                    },
                }
                for seed, rows in by_seed.items()
                if mask
            },
        }
    if frame:
        r4 = (
            next(
                (row["native_only_credit"] for row in r4_retirements["rows"] if row["header"] == metadata["header"]),
                None,
            )
            if r4_retirements
            else None
        )
        report["timed_marginal_frame_repair"] = check_marginal_frame(
            problem, frame, metadata["header"], horizon, endpoint=narrow_endpoint, r4=r4
        )
    if broad_frame:
        report["timed_full_exterior_frame_repair"] = check_marginal_frame(
            problem,
            broad_frame,
            metadata["header"],
            horizon,
            broad=True,
            immutable_xors=immutable_xors,
            endpoint=broad_endpoint,
            bindings=bindings,
        )
    return {
        "scope": "conditional cross-tape carry, address and deep-frame adapters are unpriced",
        "authority": {"seeds": artifact["seeds"], "native_tape": WOVEN, "donor_tape": PINS[861]},
        "results": report,
    }


def check_marginal_frame(
    problem, frame, header, horizon, *, broad=False, immutable_xors=None, endpoint=None, bindings=None, r4=None
):
    """Price two emitted rebase encodings under their verified exterior scope."""
    modes = {"immediate-base": (Work(alu=5, flow=1), 1), "literal": (Work(load=6), 3)}
    if frame["public_sha256"] != PINS[861] or frame["cases"].keys() != {path.id for path in problem.paths}:
        raise ValueError("marginal frame repair receipt names a different experiment")
    for mode, (_, extra) in modes.items():
        if frame["patches"][mode]["extra_cycles"] != extra or len(frame["patches"][mode]["scratch"]) != 6:
            raise ValueError("frame repair has different setup or replay evidence")
    for path in problem.paths:
        case = frame["cases"][path.id]
        if (
            case["marginal"]["word_events"] != 44
            or case["marginal"]["stores"] != 16
            or case["native_window"][str(header)]["retained_access_issues"] != 0
            or any(
                row["cycles"] != 861 + extra or row["relocated_sites"] != {"store": 16, "load": 2}
                for mode, (_, extra) in modes.items()
                for row in case["replay"][mode]
            )
        ):
            raise ValueError("isolated header/tree redirect does not cover the sampled exterior")
    scope = set(SECTIONS) if broad else {"prefix012", "prefix34", "wrap11_13", "late14_15"}
    if set(frame.get("sections", scope if not broad else ())) != scope:
        raise ValueError("frame redirect is certified for a different exterior cut")
    boundary = "861" if broad else "native"
    scoped = ("861:prefix012+prefix34", "861:wrap11_13+late14_15", f"{boundary}:terminal10", f"{boundary}:final_values")
    spill = Port("late:spill-addresses", "six-physical-indices-pointers")
    choices = tuple(RegionChoice(f"redirect:{mode}", ("redirect",), outputs=(spill,)) for mode in modes)
    charges = tuple(IssueCharge(choice.id, (choice.id,), f"33cc3028/39f0d57a:{choice.id}") for choice in choices)
    problem = replace(
        problem,
        tracks=(*problem.tracks, ("redirect",)),
        demanded=(*problem.demanded, spill),
        choices=(*problem.choices, *choices),
        charges=(*problem.charges, *charges),
        paths=tuple(
            replace(path, charges=path.charges | {f"redirect:{mode}": cost for mode, (cost, _) in modes.items()})
            for path in problem.paths
        ),
    )

    limits = None
    if endpoint:
        ready = {str(row["seed"]): row for row in endpoint if row["header"] == header}
        control = solve_boundary(problem, horizon + 100, require=(*scoped, "redirect:literal"))
        if ready.keys() != control["issue_totals"].keys():
            raise ValueError("endpoint proof and frame menu use different sampled paths")
        limits = {}
        for path, actual in control["issue_totals"].items():
            row = ready[path]
            first = row["start_eligible_arithmetic"]
            credit = r4["arith"] if r4 else 0
            if (
                row["modeled_arithmetic"] - credit != actual["alu"] + VLEN * actual["valu"]
                or (
                    "load_slack_before_late_repair" in row
                    and row["load_slack_before_late_repair"] != 2 * horizon - actual["load"] + 6
                )
                or row["prefix"][0] != {"bundles": 1, "modeled_max_upper_bound": first}
                or not 0 <= first <= 60
            ):
                raise ValueError("the startup proof prices a different selected issue graph")
            # Same-bundle ALU expansions below keep every original XOR's
            # complete predecessor set. Both verified redirects add zero
            # first-ready arithmetic, so they share this capacity bound.
            limits[path] = 60 * (horizon - 1) + first
    named = None
    if bindings:
        preframe = solve_boundary(problem, horizon + 100, require=(*scoped, "redirect:literal"))
        named = witnessed_bindings(bindings, header, horizon, immutable_xors, preframe["issue_totals"])
    profiles = {}
    for mode, (cost, _) in modes.items():
        required = (*scoped, f"redirect:{mode}")
        outcome = {
            "added": {engine: getattr(cost, engine) for engine in ("alu", "valu", "load", "store", "flow")},
            "fixed_binding": solve_boundary(problem, horizon, require=required),
            "pooled_arithmetic_relaxation": solve_boundary(problem, horizon, pooled=True, require=required),
            "missing_pooled_arithmetic_at_target": minimum_extra_issues(
                problem, horizon, "arith", pooled=True, require=required
            ),
        }
        if limits is not None:
            outcome["fixed_with_certified_startup"] = solve_boundary(
                problem, horizon, require=required, startup_arithmetic_limits=limits
            )
            outcome["pooled_with_certified_startup"] = solve_boundary(
                problem, horizon, pooled=True, require=required, startup_arithmetic_limits=limits
            )
            before = solve_boundary(problem, horizon + 100, pooled=True, require=required)
            outcome["minimum_arithmetic_slack_after_startup"] = min(
                limit - before["issue_totals"][path]["arith"] for path, limit in limits.items()
            )
        if immutable_xors:
            outcome["fixed_capacities_with_exact_xor_lowering"] = fixed_xor_cover(
                problem, immutable_xors, horizon, required, named=named
            )
            if limits is not None:
                outcome["fixed_capacities_with_exact_xor_lowering_and_startup"] = fixed_xor_cover(
                    problem, immutable_xors, horizon, required, limits=limits, named=named
                )
        profiles[mode] = outcome
    if immutable_xors:
        profiles["choose_redirect"] = fixed_xor_cover(problem, immutable_xors, horizon, scoped, named=named)
        if limits is not None:
            profiles["choose_redirect_with_startup"] = fixed_xor_cover(
                problem, immutable_xors, horizon, scoped, limits=limits, named=named
            )
    return {
        **profiles,
        "remaining_deep_frame_store_floor_if_clobbers_retained": {
            seed: case["restore_width8_issue_floor"]["paid_deep_if_retained_in_place"]
            for seed, case in frame["cases"].items()
        },
        "direct_index_and_values_frame_peak_words": {
            seed: case["direct_input_frame_live_words"]["peak"] for seed, case in frame["cases"].items()
        },
    }


def scalar_xor_instructions(slot):
    """The VLEN ALUs have the same pre-bundle reads and writes as this VALU."""
    op, dest, x, y = slot
    if op not in ("^", ">>") or any(not 0 <= base <= SCRATCH_SIZE - VLEN for base in (dest, x, y)):
        raise ValueError("expected one physical vector XOR or right shift")
    return [(op, dest + lane, x + lane, y + lane) for lane in range(VLEN)]


def witnessed_bindings(receipt, header, horizon, immutable, totals):
    if (
        receipt["source_sha256"] != WOVEN
        or receipt["donor_sha256"] != PINS[861]
        or receipt["horizon"] != horizon
        or set(receipt["sections"]) != set(SECTIONS)
    ):
        raise ValueError("named binding options use another mixed scope")
    arm = receipt["arms"][str(header)]
    for path, row in totals.items():
        before = dict(row)
        before["load"] -= 6
        expected = arm["fixed"][path]
        if before != {key: expected[key] for key in before}:
            raise ValueError("active issue rows disagree with the named binding menu")
    named = {}
    for identifier in map(str, receipt["both_layouts"]["minimum"]["sites"]):
        seven, eight = (receipt["arms"][str(layout)]["alternatives"][identifier] for layout in (7, 8))
        identity = ("op", "round", "group", "inputs", "result")
        if any(seven[k] != eight[k] for k in identity):
            raise ValueError("named bindings do not have identical SSA operands and outputs")
        witness = seven if header == 7 else eight
        coordinate, slot = tuple(witness["site"]), tuple(witness["valu"])
        if (
            coordinate in named
            or immutable.get(coordinate) != slot
            or scalar_xor_instructions(slot) != [tuple(op) for op in witness["alu"]]
        ):
            raise ValueError("named scalar binding differs from the immutable issued slot")
        named[coordinate] = identifier
    return named


def fixed_xor_cover(problem, immutable_xors, horizon, scoped, *, limits=None, named=None):
    # Keep each group of eight ALUs in one bundle so the startup certificate
    # sees precisely the same predecessor set as the original VALU.
    pool = (
        [(site, immutable_xors[site]) for site in sorted(named)]
        if named
        else sorted((site, slot) for site, slot in immutable_xors.items() if slot[0] == "^")[:32]
    )
    tracks, choices, charges = [], [], []
    row_cost, alternatives = {}, {}
    for site, slot in pool:
        expanded = scalar_xor_instructions(slot)
        cell = f"binary-xor:{site[0]}:{site[2]}"
        keep, lower = f"retain:{cell}", f"lower:{cell}"
        tracks.append((cell,))
        choices.extend((RegionChoice(keep, (cell,)), RegionChoice(lower, (cell,))))
        authority = f"{WOVEN}:{digest([site, slot])}"
        charges.extend((IssueCharge(keep, (keep,), authority), IssueCharge(lower, (lower,), authority)))
        row_cost.update({keep: Work(valu=1), lower: Work(alu=VLEN)})
        alternatives[lower] = {
            "site": site,
            "ssa_owner": named[site] if named else None,
            "vector_operation": slot,
            "scalar_operations": expanded,
        }
    priced = replace(
        problem,
        tracks=(*problem.tracks, *tracks),
        choices=(*problem.choices, *choices),
        charges=(*problem.charges, *charges),
        paths=tuple(
            replace(
                path,
                background=replace(path.background, valu=path.background.valu - len(pool)),
                charges=path.charges | row_cost,
            )
            for path in problem.paths
        ),
    )
    result = solve_boundary(
        priced, horizon, require=scoped, prefer_avoid=tuple(alternatives), startup_arithmetic_limits=limits
    )
    return {
        "count_evidence": result,
        "eligible_immutable_binary_slots": len(immutable_xors),
        "considered": len(pool),
        "scalarized": [alternatives[name] for name in result.get("selected", ()) if name in alternatives],
    }
