"""Project exact R7 value cones into typed bank and scratch providers.

The two captures supply observed encodings and a reference issue calendar.
Phase constraints screen proposals on that calendar. Native scheduling and
frame verification determine whether a rebuilt cover actually fits and wins.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass

from problem import SCRATCH_SIZE, SLOT_LIMITS, VLEN
from scripts.attribute_kernel_gap import check_counts, lowered_source

from .providers import (
    Port,
    Problem,
    Provider,
    SelectionBound,
    SelectionCost,
    Setup,
    Work,
    solve,
    validate_cover,
)

ENGINES = ("alu", "valu", "load", "store", "flow")
CAPACITY = (SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"], *(SLOT_LIMITS[e] for e in ENGINES[2:]))


def work(ops):
    counts = Counter(op["engine"] for op in ops)
    return Work(**{e: counts[e] for e in ENGINES})


def region(op):
    tag = op.get("region") or {}
    return tag.get("round"), tag.get("group")


@dataclass(frozen=True)
class Cone:
    root: int
    private: frozenset[int]
    inputs: frozenset[int]
    setup: frozenset[int] = frozenset()

    @property
    def owned(self):
        return self.private | {self.root}


class Capture:
    def __init__(self, graph, instrs):
        self.graph = graph
        self.instrs = instrs
        self.ssa = {op["id"]: op for op in graph["ssa_ops"]}
        self.defs = {op["dest"]: op["id"] for op in self.ssa.values() if op["dest"]}
        self.readers = defaultdict(set)
        for op in self.ssa.values():
            for pred in op["dep_ids"]:
                self.readers[pred].add(op["id"])
        self.slots = defaultdict(list)
        seen = Counter()
        for op in graph["ops"]:
            source = lowered_source(op, self.ssa)["id"]
            self.slots[source].append(op)
            seen[op["cycle"], op["engine"], tuple(op["slot"])] += 1
        expected = Counter(
            (c, engine, tuple(map(str, slot)))
            for c, bundle in enumerate(instrs)
            for engine, slots in bundle.items()
            for slot in slots
        )
        check_counts(seen, expected, "SSA slot ownership vs graded machine tape")
        self.intervals = {v["id"]: (v["interval_start"], v["interval_end"], v["size_words"]) for v in graph["vregs"]}
        self.lane_parent = {
            lane: int(parent)
            for parent, lanes in graph["vector_group_lanes"].items()
            if int(parent) in self.intervals
            for lane in lanes
        }

    def ports(self, ids):
        return frozenset(self.ssa[i]["dest"] for i in ids)

    def roots(self, opcode):
        roots = {}
        for op in self.ssa.values():
            key = region(op)
            if key[0] != 7 or key[1] is None or op["opcode"] != opcode:
                continue
            if key in roots:
                raise ValueError(f"ambiguous R7 output for {key}")
            roots[key] = op["id"]
        return roots

    def incoming(self, owned):
        return frozenset(pred for i in owned for pred in self.ssa[i]["dep_ids"]) - owned

    def exclude_outside_readers(self, private, owned):
        if any(self.readers[i] - owned for i in private):
            raise ValueError("packet choice owns a value with an external reader")

    def physical(self, owned):
        return [op for i in sorted(owned) for op in self.slots[i]]

    def private_intervals(self, cone):
        ids = {int(dest[1:-2]) for i in cone.private if (dest := self.ssa[i]["dest"])}
        owners = {v if v in self.intervals else self.lane_parent[v] for v in ids}
        return [self.intervals[v] for v in sorted(owners)]


def scratch_cone(capture, root):
    ssa = capture.ssa
    arms = {i for i in ssa[root]["dep_ids"] if ssa[i]["opcode"] == "select_choice"}
    if len(arms) != 2:
        raise ValueError("scratch R7 root must have two native select arms")
    packs = {source["VReg"]["id"] for arm in arms for source in ssa[arm]["srcs"][1:]}
    lanes = capture.graph["vector_group_lanes"]
    copies = {capture.defs[f"v{lane}_s"] for pack in packs for lane in lanes[str(pack)]}
    if len(packs) != 4 or len(copies) != 4 * VLEN or any(ssa[i]["opcode"] != "+" for i in copies):
        raise ValueError("scratch arms must have four independent scalar lane packs")
    private = frozenset(arms | copies)
    owned = private | {root}
    capture.exclude_outside_readers(private, owned)
    return Cone(root, private, capture.incoming(owned))


def bank_cone(capture, root, inputs, scratch_defs):
    ssa = capture.ssa
    key = region(ssa[root])
    writes = {
        edge["source"]
        for edge in ssa[root].get("mem_deps", ())
        if edge["kind"] == "raw" and region(ssa[edge["source"]]) == key
    }
    if len(writes) != 4 * VLEN or any(
        ssa[i]["opcode"] != "store" or ssa[i]["cycle"] >= ssa[root]["cycle"] for i in writes
    ):
        raise ValueError(f"{key}: R7 reload must follow its 32 owned bank stores")
    routes = {
        pred
        for i in writes
        for pred in ssa[i]["dep_ids"]
        if ssa[pred]["opcode"] == "vselect" and region(ssa[pred]) == key
    }
    if len(routes) != 3:
        raise ValueError(f"{key}: bank must have three local address selections")
    private = frozenset(writes | routes)
    owned = private | {root}
    capture.exclude_outside_readers(routes, owned)
    setup = set()
    pending = list(capture.incoming(owned) - inputs)
    while pending:
        i = pending.pop()
        if i in setup:
            continue
        op = ssa[i]
        if op["opcode"] == "const_choice" and op["dest"] not in scratch_defs:
            setup.add(i)
        elif op["engine"] == "alu" and op["opcode"] == "+" and region(op)[0] == 7:
            setup.add(i)
            pending.extend(op["dep_ids"])
    ambient = capture.incoming(owned | setup)
    # The fixed reload pointer can be an existing header load. Other
    # differences must be setup dependencies, not new selection inputs.
    packet_inputs = capture.incoming(private) - setup
    if packet_inputs != inputs or not capture.ports(ambient) <= scratch_defs.keys():
        raise ValueError(f"{key}: bank and scratch have different packet or predicate inputs")
    return Cone(root, private, ambient, frozenset(setup))


def bank_cones(bank, scratch, sc):
    cones = {}
    for key, root in bank.roots("vload").items():
        if key not in sc or bank.ssa[root]["dest"] != scratch.ssa[sc[key].root]["dest"]:
            raise ValueError(f"{key}: R7 result identity changed")
        inputs = frozenset(bank.defs[port] for port in scratch.ports(sc[key].inputs))
        cones[key] = bank_cone(bank, root, inputs, scratch.defs)
    return cones


def _exclusive(cones):
    ids = [i for cone in cones.values() for i in cone.owned]
    if len(ids) != len(set(ids)):
        raise ValueError("R7 choices claim overlapping physical owners")
    return set(ids)


def project(bank, scratch):
    sc = {key: scratch_cone(scratch, root) for key, root in scratch.roots("select_choice").items()}
    bc = bank_cones(bank, scratch, sc)
    if len(bc) < 2 or bc.keys() != sc.keys():
        raise ValueError("Stage 1 requires matched R7 bank and native scratch sites")
    scratch_owned = _exclusive(sc)
    bank_owned = _exclusive(bc)
    setup_ids = set().union(*(cone.setup for cone in bc.values()))
    bank.exclude_outside_readers(setup_ids, bank_owned | setup_ids)
    if setup_ids & bank_owned:
        raise ValueError("shared setup has a private owner")
    providers = []
    demanded = []
    ports = set()
    forms = {}
    baseline = []
    for key in sorted(sc):
        suffix = f"r{key[0]}g{key[1]}"
        packet = Port(scratch.ssa[sc[key].root]["dest"], "u32x8 selected record field")
        frame = Port(f"{suffix}:frame", "graded frame at exit")
        demanded.extend((packet, frame))
        for name, capture, cone in (("scratch", scratch, sc[key]), ("bank", bank, bc[key])):
            inputs = tuple(
                Port(dest, "u32x8" if dest.endswith("_v") else "u32") for dest in sorted(capture.ports(cone.inputs))
            )
            ports.update(inputs)
            provider = f"{name}:{suffix}"
            setup = tuple(f"bank-setup:{i}" for i in sorted(cone.setup))
            providers.append(Provider(provider, inputs, (packet, frame), work(capture.physical(cone.owned)), setup))
            forms[provider] = (key, name, cone)
            if name == "bank":
                baseline.append(provider)
    setups = tuple(Setup(f"bank-setup:{i}", work(bank.physical({i}))) for i in sorted(setup_ids))
    background = work(scratch.physical(scratch.ssa.keys() - scratch_owned))
    model = Problem(tuple(sorted(ports)), tuple(demanded), tuple(providers), tuple(baseline), setups, background)
    return model, forms


@dataclass
class Projection:
    bounds: tuple[SelectionBound, ...]
    windows: list[tuple[int, int]]
    cuts: list[tuple[int, tuple[tuple[str, int], ...]]]
    footprint: SelectionCost
    ports: tuple[SelectionCost, ...]

    def metrics(self, cover):
        active = set(cover)

        def charge(weights):
            return sum(w for p, w in weights if p in active)

        return {
            "projected_peak_live": max(bg + charge(weights) for bg, weights in self.cuts),
            "private_word_cycles": charge(self.footprint.weights),
            "phase_port_slack": {p.id: p.divisor - (p.background + charge(p.weights)) // 1000 for p in self.ports},
        }


def phase_limits(bank, scratch, forms):
    """Screen fixed-calendar issue windows and aligned private liveness cuts."""
    horizon = len(bank.instrs)
    bank_cycles = {key: bank.ssa[cone.root]["cycle"] for key, name, cone in forms.values() if name == "bank"}
    roots = sorted(bank_cycles.values())
    breaks = [0, *((roots[i - 1] + roots[i]) // 2 for i in range(8, len(roots), 8)), horizon]
    phases = list(zip(breaks, breaks[1:]))
    is_bank = {provider for provider, (_, name, _) in forms.items() if name == "bank"}
    issue = {}
    live = {}
    for provider, (key, name, cone) in forms.items():
        capture = bank if name == "bank" else scratch
        shift = bank_cycles[key] - capture.ssa[cone.root]["cycle"]
        ops = capture.physical(cone.owned)
        issue[provider] = [work(op for op in ops if lo <= op["cycle"] + shift < hi).resources() for lo, hi in phases]
        if sum(sum(row) for row in issue[provider]) != sum(work(ops).resources()):
            raise ValueError("aligned R7 ops escape the reference horizon")
        intervals = [(lo + shift, hi + shift, words) for lo, hi, words in capture.private_intervals(cone)]
        live[provider] = [sum(words for lo, hi, words in intervals if lo <= cycle < hi) for cycle in range(horizon)]
    bounds = []
    ports = []
    for j, (lo, hi) in enumerate(phases):
        total = work(
            {"engine": engine} for bundle in bank.instrs[lo:hi] for engine, slots in bundle.items() for _ in slots
        ).resources()
        for n, cap in enumerate(CAPACITY):
            weights = tuple((p, values[j][n]) for p, values in issue.items() if values[j][n])
            background = total[n] - sum(w for p, w in weights if p in is_bank)
            name = ("arithmetic", *ENGINES[2:])[n]
            headroom = (hi - lo) * cap - background
            if weights:
                bounds.append(SelectionBound(f"phase-{j}:{name}", weights, maximum=headroom))
            if name in ("load", "store"):
                ports.append(
                    SelectionCost(
                        f"phase-{j}:{name}",
                        tuple((p, w * 1000) for p, w in weights),
                        background * 1000,
                        (hi - lo) * cap,
                    )
                )
    peak_cuts = []
    tighter = {}
    for row in bank.graph["liveness_curve"][:horizon]:
        cycle = row["cycle"]
        weights = tuple((p, words[cycle]) for p, words in live.items() if words[cycle])
        background = row["total_live_words"] - sum(w for p, w in weights if p in is_bank)
        if background < 0:
            raise ValueError("private scratch intervals exceed the reference live words")
        peak_cuts.append((background, weights))
        if background + sum(w for _, w in weights) > SCRATCH_SIZE:
            previous = tighter.get(weights)
            if previous is None or background > previous[0]:
                tighter[weights] = (background, cycle)
    bounds.extend(
        SelectionBound(f"live:{cycle}", weights, maximum=SCRATCH_SIZE - base)
        for weights, (base, cycle) in tighter.items()
    )
    # Request a genuine non-prefix experiment without enumerating prefix counts.
    ordered_sites = sorted(bank_cycles)
    early = set(ordered_sites[: len(ordered_sites) // 2])
    for name in ("scratch", "bank"):
        weights = tuple(
            (p, 1) for p, (key, form, _) in forms.items() if form == name and (key in early) == (name == "scratch")
        )
        bounds.append(SelectionBound(f"witness:{name}", weights, minimum=1))
    footprint = SelectionCost("private word-cycles", tuple((p, sum(words)) for p, words in live.items()))
    return Projection(tuple(bounds), phases, peak_cuts, footprint, tuple(ports))


def select_portfolio(problem, forms, projection, anchors, budget, deterministic_time):
    """Select diverse proposals using pooled work, footprint, and phase STORE slack."""
    bank_ids = {key: p for p, (key, name, _) in forms.items() if name == "bank"}
    distance = max(1, len(bank_ids) // 8)
    store_costs = tuple(p for p in projection.ports if p.id.endswith(":store"))
    anchors = list(dict.fromkeys(frozenset(a) for a in anchors))
    if any(not anchor <= bank_ids.keys() for anchor in anchors):
        raise ValueError("portfolio anchor is outside the discovered bank sites")
    prior_counts = sorted({len(a) for a in anchors})
    chosen = []
    searches = []
    work_peak = store_peak = None
    for strategy in ("work", "store-slack", "midpoint")[:budget]:
        # The frozen calendar is an anchoring screen for the work-biased
        # proposal. It can overstate scratch after rescheduling, so apply
        # only the non-prefix witness constraints on the exploratory arms.
        limits = (
            list(projection.bounds)
            if strategy == "work"
            else [row for row in projection.bounds if row.id.startswith("witness:")]
        )
        limits.append(
            SelectionBound(
                "require a new bank count",
                tuple((p, 1) for p in bank_ids.values()),
                excluded=tuple(sorted({len(a) for a in anchors})),
            )
        )
        # With exactly one provider per group, choosing the opposite form
        # contributes one site of Hamming distance.
        limits.extend(
            SelectionBound(
                f"distance from anchor {i}",
                tuple((p, 1) for p, (key, name, _) in forms.items() if (key in anchor) != (name == "bank")),
                minimum=distance,
            )
            for i, anchor in enumerate(anchors)
        )
        ceiling = None
        if strategy == "midpoint" and work_peak is not None and store_peak is not None:
            ceiling = (work_peak + store_peak) // 2
            limits.extend(
                SelectionBound(
                    f"midpoint {row.id}",
                    tuple((p, w // 1000) for p, w in row.weights),
                    maximum=(ceiling * row.divisor - row.background) // 1000,
                )
                for row in store_costs
            )
        result = solve(
            problem,
            tie_limit=1,
            deterministic_time=deterministic_time,
            selection_bounds=tuple(limits),
            selection_costs=store_costs if strategy == "store-slack" else (projection.footprint,),
            cost_first=strategy == "store-slack",
        )
        details = {k: v for k, v in result.items() if k not in ("covers", "baseline")}
        details.update(
            strategy=strategy, peak_store_ceiling_permille=ceiling, reference_calendar_screen=strategy == "work"
        )
        if result["covers"]:
            (cover,) = result["covers"]
            active = set(cover)
            usage = max(
                (row.background + sum(w for p, w in row.weights if p in active) + row.divisor - 1) // row.divisor
                for row in store_costs
            )
            if strategy == "work":
                work_peak = usage
            elif strategy == "store-slack":
                store_peak = usage
            sites = frozenset(selected_banks(problem, forms, cover))
            details.update(
                projected_peak_store_permille=usage,
                bank_count=len(sites),
                nearest_anchor_distance=min((len(sites ^ a) for a in anchors), default=None),
            )
            anchors.append(sites)
            chosen.append((strategy, cover))
        searches.append(details)
    return chosen, {
        "prior_bank_counts": prior_counts,
        "minimum_site_distance": distance,
        "rank_used_for_pruning": False,
        "searches": searches,
    }


def selected_banks(problem, forms, cover):
    validate_cover(problem, cover)
    return sorted(forms[p][0] for p in cover if forms[p][1] == "bank")
