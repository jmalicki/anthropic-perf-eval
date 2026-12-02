"""Stage 1 feature literals priced by VALID window rows (head/tail per engine).

    uv run python -m scripts.research.stage1_features rows SSA.json [--depth 16]
    uv run python -m scripts.research.stage1_features calibrate --out table.json   (builds: needs a slot)
    uv run python -m scripts.research.stage1_features solve table.json [--top 8]
    uv run python -m scripts.research.stage1_features joint SSA.json [...]
    uv run python -m scripts.research.stage1_features check table.json SSA.json --literals HR,PI,...

Every optional feature is a Boolean literal (user rulings 2026-12-01: choices belong to
CP-SAT; only dominated options may be removed):

* global: HR header-read, PI pointer-increments, FOLD hash-tail-fold, CP cached-pair
  broadcast, VC vector-constants (global for now; NW-B's per-constant literals plug in
  as offers later), CF child-first packet layout;
* per site: o[r, g] overlap at round r in {4, 15}, group g (W8, #287), each implying CF.

The objective is a VALID lower bound on cycles for the chosen op graph, nothing measured
from a schedule. For an op of engine e with longest-path head h (edges into it from the
program start) and tail q, every schedule issues it in [h, T - 1 - q]; so for any (t, u)
the ops with head >= t and tail >= u of engine e need ceil(n / cap_e) cycles inside
[t, T - 1 - u]:

    cap_e * (T - t - u) >= n_e(t, u)

for e in ALU (12), LOAD (2), STORE (2), FLOW (1), the non-shiftable VALU ops multiply_add
and vbroadcast (6), and pooled arithmetic lanes (ALU + 8 x VALU, 60). Shiftable VALU ops
appear only in the pooled row (a split shift can put them on the ALU), and choice ops
(SelectChoice, ConstChoice) in no row (they may take any of their engines). Edges are the
SSA RAW edges at latency 1 (memory edges are left out: fewer edges, weaker but valid).
Heads and tails are capped at --depth; deeper ops count in every row they qualify for.

Calibration: the row counts of probe builds. A literal's coefficient is
rows(base + literal) - rows(base); an interaction literal (AND of two) gets
rows(both) - rows(a) - rows(b) + rows(base). Overlap sites are calibrated per round from
one-site probes and assumed identical across groups of that round (the groups' sub-DAGs
are isomorphic); `check` measures how far a built plan's rows are from the prediction.
The model is exact where the calibration is additive and says so where it is not.

Greedy-achievable estimates (measured placements, idle-FLOW windows) are NOT rows here:
they predict the greedy, they do not bound the problem.

Judge (user ruling "CP-SAT is central", 2026-12-01): a plan is ranked by this valid bound,
and confirmed by a Stage 2 CP-SAT result where one exists; the shaped-greedy result is
reported as information only. Heuristic restrictions are listed with every result:
uncalibrated literals are fixed (records off, banks on) until their coefficients arrive.

Targets (user ruling 2026-12-01: a verified hand fragment that beats the compiler's build
is a challenge for the compiler, not a failure). `solve` also prints TARGETS: offers that
were counted from a hand fragment, each with what the compiler builds today. They are never
chosen (only literals calibrated from builds are), and they are not retired when the build
loses: the gap is the list of optimisations the compiler is missing.
"""

from __future__ import annotations

import argparse
import collections
import itertools
import json
import math
from pathlib import Path

CAP = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1, "arith": 60, "cert": 60}
FIXED_VALU = {"multiply_add", "vbroadcast"}
CHOICE = {"select_choice", "const_choice"}
GLOBALS = ["HR", "PI", "FOLD", "CP", "VC", "CF"]
SITES = [(r, g) for r in (4, 15) for g in range(32)]
# v1 structure (W3, #254/W5): per-group record literals per tree visit depth, and the
# grandchild-bank literal per group they compete with for leased Values words.
RECORDS = [(d, g) for d in (3, 5) for g in range(32)]
BANKS = list(range(32))
PAIRS = [tuple(p) for p in itertools.combinations(["HR", "PI", "FOLD", "CP", "VC"], 2)]
# Offers: one measured build each, priced as an all-or-nothing literal. "requires" and
# "sites" are what the build has built in; its coefficient is the build's rows minus the
# table's prediction with "built_with" and "sites" on. "requires" and "sites" are forced
# with the offer; the other literals stay free and combine with it additively (an
# assumption until a probe of the offer without each is built).
OFFERS = {
    "CHAIN": {
        "built_with": ["FOLD", "HR", "VC", "CP", "CF"],
        "requires": ["CF"],
        "sites": SITES,
        "note": "W5 CHAINC: chain + overlap at R4/R6/R8/R15 on all groups (R6/R8 are in the coefficient)",
        "contract": "graded",  # D7 records overwrite the tree: not frame-preserving
        # Reported PROVED (both layouts) and strict upstream 961 by W5 (2026-12-01). UNPINNED:
        # the build lives outside the repo (~/.cache/anthropic-perf-eval/frontier/chain/CHAINC*.json).
        "status": "reported PROVED + strict 961, unpinned (frontier/chain/CHAINC.json, CHAINC.kernel.json)",
    },
}
# Count offers: a feature whose cost is a fixed setup (paid once when any group takes it)
# plus a per-group slope, calibrated from builds at two group counts N1 < N2:
#   rows(N) = ref + [N > 0] * fixed + N * slope,  slope = (rows(N2) - rows(N1)) / (N2 - N1).
# Linearity in N is an assumption (H) until a third count confirms it.
COUNT_OFFERS = {
    "RCHAIN": {
        "built_with": ["FOLD", "HR", "VC", "CP", "CF"],
        "requires": ["CF"],
        "sites": [],
        "note": "W5 relocated chain: records in the extra room (frame-preserving), probes at N = 8 and 32",
        "contract": "frame-preserving",
    },
}
# Heuristic restrictions (H) of the model, named in every result until a probe removes them.
RESTRICTIONS = {
    "record:d3": "H: record d3 literals fixed off (superseded by CHAIN, uncalibrated)",
    "record:d5": "H: record d5 literals fixed off (superseded by CHAIN, uncalibrated)",
    "bank_off": "H: grandchild banks fixed on (one bank-off probe removes it)",
    "chain-all-or-nothing": "H: in-place CHAIN is all or nothing (a partial chain is feasible only with "
    "every non-chain depth-5..8 tree read before the record stores; a relocated-records per-group probe removes it)",
    "offer-additivity": "H: FOLD/HR/VC/CP assumed additive with an offer (probes: CHAINC without VC, CP, FOLD)",
    "count-offer-linearity": "H: a count offer's cost is fixed + N x slope (linear in the group count) "
    "until a third count is built",
    "record-exclusions": "H: a record excludes its group's overlap sites and every bank (placeholders until "
    "probes; inert while records are fixed off)",
}
# Features a pinned plan carries that the valid-bound model does not pick (Stage 2 interactions).
STAGE2_INTERACTIONS = [
    "PI (pointer-increments) is in the pinned 891 plan but never lowers a valid row: it changes no lanes and "
    "lengthens address chains (arith:8..10 +320..336, with HR +498 at arith:5). Its gain was a schedule effect; "
    "compare the 891 plan with and without PI under Stage 2 CP-SAT.",
]
TARGETS = [
    {
        "offer": "chain (864 chained layout, W5), 32 groups, overlap at R4/R6/R8/R15",
        "fragment_target": 875,
        "fragment_status": "counted (record_fragment.py --chain, simulator-run)",
        "compiler_today": 880,
        "compiler_status": "joint floor of the CHAINC graph (valid for every select encoding; rows 871). "
        "The tape certificate of the greedy tape is 873, valid only for that tape's encodings. "
        "CHAINC reported PROVED + strict 961 by W5, unpinned (frontier/chain/). Earlier step CHAIN32-R4R8: 918-922.",
        "chosen": False,
    },
]


# ---------------------------------------------------------------------------- rows


def graph_rows(ssa: dict, depth: int = 16) -> dict[str, int]:
    """Row counts n_e(t, u) of a scheduler JSON's SSA program, keyed "e:t:u"."""
    ops = sorted(ssa["ssa_ops"], key=lambda o: o["id"])
    for o in ops:
        if any(p >= o["id"] for p in o.get("dep_ids", [])):
            raise ValueError(f"op {o['id']} depends on a later id: SSA ids must be topological")
    head: dict[int, int] = {}
    for o in ops:
        head[o["id"]] = max((head[p] + 1 for p in o.get("dep_ids", []) if p in head), default=0)
    children = collections.defaultdict(list)
    for o in ops:
        for p in o.get("dep_ids", []):
            children[p].append(o["id"])
    tail: dict[int, int] = {}
    for o in reversed(ops):
        tail[o["id"]] = max((tail[c] + 1 for c in children[o["id"]]), default=0)
    rows: collections.Counter = collections.Counter()
    for o in ops:
        if o["opcode"] in CHOICE:
            if o["opcode"] == "select_choice" and o["engine"] == "flow":
                # Not a capacity row: counts for the joint bound (joint_bound).
                h, q = min(head[o["id"]], depth), min(tail[o["id"]], depth)
                for t in range(h + 1):
                    for u in range(q + 1):
                        rows[f"sel:{t}:{u}"] += 1
            continue
        e = o["engine"]
        weight = {"alu": 1, "valu": 8}.get(e, 0)
        fixed = e if e != "valu" else ("valu" if o["opcode"] in FIXED_VALU else None)
        h, q = min(head[o["id"]], depth), min(tail[o["id"]], depth)
        for t in range(h + 1):
            for u in range(q + 1):
                if fixed:
                    rows[f"{fixed}:{t}:{u}"] += 1
                if weight:
                    rows[f"arith:{t}:{u}"] += weight
    return dict(rows)


def tape_rows(kernel_path: str, depth: int = 16) -> dict[str, int]:
    """The same rows from a scheduled tape (any kernel, public ones included): scratch RAW
    edges between slots in issue order (a cycle reads before it writes), engines as issued
    (a public tape has no choice ops; a vselect counts as FLOW as it was issued)."""
    from scripts.research.endpoint_fill import load_ops

    ops = load_ops(kernel_path)
    by = collections.defaultdict(list)
    for o in ops:
        by[o.cycle].append(o)
    writer, parents = {}, {}
    for c in sorted(by):
        for o in by[c]:
            parents[o.index] = {writer[a] for a in o.reads if a in writer}
        for o in by[c]:
            for a in o.writes:
                writer[a] = o.index
    order = sorted(ops, key=lambda o: (o.cycle, o.index))
    head = {}
    for o in order:
        head[o.index] = max((head[p] + 1 for p in parents[o.index]), default=0)
    children = collections.defaultdict(list)
    for i, ps in parents.items():
        for p in ps:
            children[p].append(i)
    tail = {}
    for o in reversed(order):
        tail[o.index] = max((tail[c] + 1 for c in children[o.index]), default=0)
    rows: collections.Counter = collections.Counter()
    for o in ops:
        e = o.engine
        fixed = e if e != "valu" else ("valu" if o.slot[0] in FIXED_VALU else None)
        weight = {"alu": 1, "valu": 8}.get(e, 0)
        h, q = min(head[o.index], depth), min(tail[o.index], depth)
        for t in range(h + 1):
            for u in range(q + 1):
                if fixed:
                    rows[f"{fixed}:{t}:{u}"] += 1
                if weight:
                    rows[f"arith:{t}:{u}"] += weight
    return dict(rows)


def certificate_row(kernel_path: str, width: int = 6) -> dict[str, int]:
    """The dag_windows row of a built probe: work lanes + certified head and tail idle lanes
    (scripts.research.endpoint_fill, LP duals checked in integers), as row "cert:0:0" with
    capacity 60: 60 * T >= work + idle_head + idle_tail holds for every schedule of that
    graph. As a literal coefficient it is a calibrated prediction for other graphs, checked
    by `check` (the idle certificate is not additive in general)."""
    from scripts.research.endpoint_fill import LaneDag, load_ops, price

    r = price(LaneDag.build(load_ops(kernel_path)), width)
    return {"cert:0:0": r["work_lanes"] + r["head_idle"] + r["tail_idle"]}


def row_bound(rows: dict[str, int]) -> tuple[int, str]:
    """max over rows of t + u + ceil(n / cap): the valid floor and its binding row."""
    best = (0, "")
    for key, n in rows.items():
        e, t, u = key.split(":")
        if e in CAP:
            best = max(best, (int(t) + int(u) + math.ceil(n / CAP[e]), key))
    return best


def joint_bound(rows: dict[str, int]) -> tuple[int, int]:
    """Valid floor with every FLOW SelectChoice free to take one FLOW slot or its VALU form
    (at least 8 pooled lanes: one multiply_add). With S selects and s(t, u) of them in row
    (t, u) ("sel:t:u"), if x take the VALU form then at least max(0, x - (S - s)) of those
    lie in the pooled row and at least max(0, s - x) in the FLOW row. Every other row as in
    row_bound. Returns (min over x of the max row, that x). The "cert" row is left out: it
    is measured on one tape with that tape's select encodings."""
    total = math.floor(rows.get("sel:0:0", 0))  # predicted rows may be Fractions
    rest = max(
        (
            int(t) + int(u) + math.ceil(n / CAP[e])
            for k, n in rows.items()
            for e, t, u in [k.split(":")]
            if e in CAP and e not in ("arith", "flow", "cert")
        ),
        default=0,
    )
    best = (math.inf, 0)
    for x in range(total + 1):
        bound = rest
        for key, n in rows.items():
            e, t, u = key.split(":")
            if e not in ("arith", "flow"):
                continue
            t, u = int(t), int(u)
            s = rows.get(f"sel:{t}:{u}", 0)
            if e == "arith":
                bound = max(bound, t + u + math.ceil((n + 8 * max(0, x - (total - s))) / 60))
            else:
                bound = max(bound, t + u + math.ceil(n + max(0, s - x)))
        best = min(best, (bound, x))
    return best


def load_json(path):
    import gzip

    p = Path(path)
    return json.loads(gzip.decompress(p.read_bytes()) if p.suffix == ".gz" else p.read_text())


# ---------------------------------------------------------------------------- table


def literal_name(lit) -> str:
    return lit if isinstance(lit, str) else f"o:{lit[0]}:{lit[1]}"


def table_from_probes(probes: dict[str, dict[str, int]]) -> dict:
    """probes: name -> rows. Required names: base, each GLOBAL, 'site:4', 'site:15'
    (one overlap site with CF), and 'A+B' for each PAIR. Returns coefficient table."""
    base = probes["base"]
    keys = set(base)
    for r in probes.values():
        keys |= set(r)

    def diff(a, b):
        return {k: a.get(k, 0) - b.get(k, 0) for k in keys if a.get(k, 0) != b.get(k, 0)}

    coef = {g: diff(probes[g], base) for g in GLOBALS if g in probes}
    for r in (4, 15):
        if f"site:{r}" in probes:
            # The probe has CF on as well: subtract CF to get the site's own delta.
            cf = probes.get("CF", base)
            coef[f"site:{r}"] = diff(probes[f"site:{r}"], cf)
    inter = {}
    for a, b in PAIRS:
        name = f"{a}+{b}"
        if name in probes and a in probes and b in probes:
            d = {k: probes[name].get(k, 0) - probes[a].get(k, 0) - probes[b].get(k, 0) + base.get(k, 0) for k in keys}
            d = {k: v for k, v in d.items() if v}
            if d:
                inter[name] = d
    return {"base": base, "coef": coef, "interactions": inter}


def contract_name(spec) -> str:
    """A memory-contract preset name, checked by solver.memory_contract (a typo raises)."""
    from solver.memory_contract import MemoryContract, instance

    contract = MemoryContract.parse(spec)
    for name in instance(None).presets:
        if MemoryContract.preset(name) == contract:
            return name
    raise ValueError(f"memory contract {spec!r} is not a preset of this problem")


def offer_allowed(offer_contract: str, contract: str) -> bool:
    """An offer built for contract A may be used under B when A == B, or when A is
    frame-preserving (a frame-preserving kernel also satisfies graded)."""
    a, b = contract_name(offer_contract), contract_name(contract)
    return a == b or a == "frame-preserving"


def add_offer(table: dict, name: str, ssa_path: str, kernel_path: str | None = None, depth: int = 16) -> None:
    spec = OFFERS[name]
    if "contract" not in spec:
        raise ValueError(f"offer {name} declares no contract")
    rows = graph_rows(load_json(ssa_path), depth)
    if kernel_path:
        rows.update(certificate_row(kernel_path))
    ref = predict(table, set(spec["built_with"]), list(spec["sites"]))
    table["coef"][name] = {
        k: rows.get(k, 0) - ref.get(k, 0) for k in set(rows) | set(ref) if rows.get(k, 0) != ref.get(k, 0)
    }
    # "requires" stays forced with the offer (structural); the rest of "built_with" is free
    # and combines additively (no probe of the offer without it).
    table.setdefault("offers", {})[name] = {
        "requires": spec["requires"],
        "sites": [list(x) for x in spec["sites"]],
        "contract": contract_name(spec["contract"]),
    }


def add_count_offer(table: dict, name: str, probes: dict[int, str], depth: int = 16) -> dict:
    """Calibrate a count offer from builds at two or more group counts {N: SSA path}. The line
    goes through the smallest and largest N; any count between is a linearity check, and its
    largest row deviation is returned (0: the probes are linear)."""
    spec = COUNT_OFFERS[name]
    if "contract" not in spec:
        raise ValueError(f"count offer {name} declares no contract")
    counts = sorted(probes)
    if len(counts) < 2 or counts[0] <= 0:
        raise ValueError(f"count offer {name} needs builds at two positive counts, got {counts}")
    ref = predict(table, set(spec["built_with"]), list(spec["sites"]))
    delta = {}
    for n in counts:
        rows = graph_rows(load_json(probes[n]), depth)
        delta[n] = {k: rows.get(k, 0) - ref.get(k, 0) for k in set(rows) | set(ref)}
    n1, n2 = counts[0], counts[-1]
    den = n2 - n1
    keys = set(delta[n1]) | set(delta[n2])
    slope = {k: delta[n2].get(k, 0) - delta[n1].get(k, 0) for k in keys}  # times den
    fixed = {k: den * delta[n1].get(k, 0) - n1 * slope[k] for k in keys}  # times den
    deviation = 0
    for n in counts[1:-1]:
        for k in keys:
            deviation = max(deviation, abs(den * delta[n].get(k, 0) - (fixed[k] + n * slope[k])))
    table.setdefault("count_offers", {})[name] = {
        "den": den,
        "fixed": {k: v for k, v in fixed.items() if v},
        "slope": {k: v for k, v in slope.items() if v},
        "requires": spec["requires"],
        "contract": contract_name(spec["contract"]),
        "probes": counts,
        "linearity_deviation": deviation / den,
    }
    return table["count_offers"][name]


def predict_count(table: dict, name: str, n: int) -> dict:
    """A count offer's row deltas at N groups (exact Fractions)."""
    from fractions import Fraction

    c = table["count_offers"][name]
    keys = set(c["fixed"]) | set(c["slope"])
    if n == 0:
        return {}
    return {k: Fraction(c["fixed"].get(k, 0) + n * c["slope"].get(k, 0), c["den"]) for k in keys}


def predict(table: dict, literals: set, sites: list) -> dict[str, int]:
    rows = collections.Counter(table["base"])
    for g in literals:
        for k, v in table["coef"].get(g, {}).items():
            rows[k] += v
    for name, d in table["interactions"].items():
        a, b = name.split("+")
        if a in literals and b in literals:
            for k, v in d.items():
                rows[k] += v
    for r, _ in sites:
        for k, v in table["coef"].get(f"site:{r}", {}).items():
            rows[k] += v
    return dict(rows)


# ---------------------------------------------------------------------------- model


def solve(
    table: dict,
    top: int = 8,
    fix: dict | None = None,
    timeout: float = 10.0,
    joint: bool = True,
    contract: str = "graded",
) -> list[dict]:
    """Minimise the valid row bound over all literals; return the `top` best distinct
    assignments (no-good cuts exclude ones already returned: dominated by construction)."""
    from ortools.sat.python import cp_model

    rows_keys = sorted(
        set(table["base"])
        | {k for c in table["coef"].values() for k in c}
        | {k for d in table["interactions"].values() for k in d}
    )
    contract = contract_name(contract)
    results = []
    cuts = []
    for _ in range(top):
        m = cp_model.CpModel()
        offers = table.get("offers", {})
        counts = table.get("count_offers", {})
        x = {g: m.NewBoolVar(g) for g in GLOBALS + sorted(offers) + sorted(counts)}
        # Count offers: x[name] is "any group takes it" (pays the fixed setup); cg[name][g] the
        # per-group literals (pay the slope).
        cg = {name: [m.NewBoolVar(f"{name}:{g}") for g in range(32)] for name in counts}
        scale = math.lcm(*(c["den"] for c in counts.values())) if counts else 1
        for name, c in counts.items():
            m.AddMaxEquality(x[name], cg[name])
            if not offer_allowed(c["contract"], contract):
                m.Add(x[name] == 0)
            for g in c["requires"]:
                m.AddImplication(x[name], x[g])
        o = {s: m.NewBoolVar(literal_name(s)) for s in SITES}
        # An offer is one calibrated build, all or nothing: it forces what that build had
        # built in (its coefficient is the build's rows minus the prediction with those on).
        for name, spec in offers.items():
            # An offer built for a weaker contract is unavailable on a stronger one.
            if not offer_allowed(spec["contract"], contract):
                m.Add(x[name] == 0)
            for g in spec["requires"]:
                m.AddImplication(x[name], x[g])
            for r, gg in spec["sites"]:
                m.AddImplication(x[name], o[(r, gg)])
        for s in SITES:
            m.AddImplication(o[s], x["CF"])  # overlap needs child-first packets
        # Records (v1 structure). A record user cannot also take the family strided select
        # (overlap) for that group: the forms cannot coexist (an exclusion, not a cut).
        rec = {k: m.NewBoolVar(f"record:d{k[0]}:{k[1]}") for k in RECORDS}
        bank = {g: m.NewBoolVar(f"bank:{g}") for g in BANKS}
        for (d, g), v in rec.items():
            for r in (4, 15):
                m.AddBoolOr([v.Not(), o[(r, g)].Not()])
            # Lease coupling: records and grandchild banks share the Values span. Until
            # records are placed clear of the bank windows (W3), any record excludes every
            # bank (pairwise; refined when placement is modelled).
            for b in bank.values():
                m.AddBoolOr([v.Not(), b.Not()])
            # No calibrated coefficient yet: fixed off and reported (heuristic restriction).
            if f"record:d{d}" not in table["coef"]:
                m.Add(v == 0)
        for g, b in bank.items():
            if "bank_off" not in table["coef"]:
                m.Add(b == 1)  # the plan's banks stay until removing one is calibrated
        andv = {}
        for name in table["interactions"]:
            a, b = name.split("+")
            v = m.NewBoolVar(name)
            m.AddMultiplicationEquality(v, [x[a], x[b]])
            andv[name] = v
        for g, val in (fix or {}).items():
            m.Add(x[g] == int(val))
        T = m.NewIntVar(0, 100_000, "T")

        def row_expr(key):
            """The row's count times `scale` (count offers have rational coefficients)."""
            expr = scale * plain_expr(key)
            for name, c in counts.items():
                f = scale // c["den"]
                expr += f * c["fixed"].get(key, 0) * x[name] + f * c["slope"].get(key, 0) * sum(cg[name])
            return expr

        def plain_expr(key):
            expr = table["base"].get(key, 0)
            expr += sum(table["coef"].get(g, {}).get(key, 0) * x[g] for g in x)
            expr += sum(table["coef"].get(f"site:{r}", {}).get(key, 0) * o[(r, gg)] for r, gg in SITES)
            expr += sum(d.get(key, 0) * andv[n] for n, d in table["interactions"].items())
            expr += sum(table["coef"].get(f"record:d{d}", {}).get(key, 0) * v for (d, _), v in rec.items())
            expr += sum(table["coef"].get("bank_off", {}).get(key, 0) * (1 - b) for b in bank.values())
            return expr

        # Joint rows (joint_bound): xs selects take the VALU form (>= 8 lanes each).
        sel_total = row_expr("sel:0:0")  # scaled
        xs = m.NewIntVar(0, 100_000, "valu_form_selects")
        m.Add(scale * xs <= sel_total)
        for key in rows_keys:
            e, t, u = key.split(":")
            if e not in CAP or e == "cert":
                continue  # "cert" holds for one tape's select encodings only: not a row here
            expr = row_expr(key)
            if joint and e in ("arith", "flow"):
                sel = row_expr(f"sel:{t}:{u}")
                extra = m.NewIntVar(0, 100_000, f"joint:{key}")
                if e == "arith":
                    m.Add(scale * extra >= scale * xs - sel_total + sel)
                    expr = expr + 8 * scale * extra
                else:
                    m.Add(scale * extra >= sel - scale * xs)
                    expr = expr + scale * extra
            m.Add(scale * CAP[e] * (T - int(t) - int(u)) >= expr)
        for cut in cuts:
            m.AddBoolOr(
                [x[g].Not() if cut["g"][g] else x[g] for g in x]
                + [o[s].Not() if s in cut["s"] else o[s] for s in SITES]
            )
        m.Minimize(T)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.max_time_in_seconds = timeout
        status = solver.Solve(m)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            break
        g = {k: bool(solver.Value(v)) for k, v in x.items()}
        s = {k for k, v in o.items() if solver.Value(v)}
        lits = {k for k, v in g.items() if v}
        pred = predict(table, lits - set(counts), sorted(s))
        chosen_counts = {name: sum(solver.Value(v) for v in cg[name]) for name in counts}
        for name, n in chosen_counts.items():
            for k, v in predict_count(table, name, n).items():
                pred[k] = pred.get(k, 0) + v
        bound, row = row_bound({k: v for k, v in pred.items() if not k.startswith("cert")})
        jb, jx = joint_bound(pred)
        restricted = [RESTRICTIONS[n] for n in ("record:d3", "record:d5", "bank_off") if n not in table["coef"]]
        restricted.append(RESTRICTIONS["record-exclusions"])
        restricted += [RESTRICTIONS[n] for n in ("chain-all-or-nothing", "offer-additivity") if offers]
        if counts:
            restricted += [RESTRICTIONS["count-offer-linearity"], RESTRICTIONS["offer-additivity"]]
        results.append(
            {
                "globals": sorted(lits),
                "sites": sorted(s),
                # Predicted from the additive calibration (predict), not measured: a built
                # graph's bound is measured with `joint`/`rows`, and only that is a valid bound.
                "predicted_objective": solver.Value(T),
                "count_offers": chosen_counts,
                "predicted_joint_bound": jb,
                "predicted_valu_form_selects": jx,
                "predicted_rows_bound": bound,
                "predicted_binding_row": row,
                "cert_estimate": row_bound({k: v for k, v in pred.items() if k.startswith("cert")})[0],
                "records": sorted(k for k, v in rec.items() if solver.Value(v)),
                "optimal_for_restricted_model": status == cp_model.OPTIMAL,
                "uncalibrated_fixed": restricted,
            }
        )
        cuts.append({"g": g, "s": s})
    return results


# Probe option deltas on the 902/895 plan (W8 overlap sites: [round, group, 2], child-first).
DELTAS = {
    "HR": {"append": ["header-read"]},
    "PI": {"append": ["pointer-increments"]},
    "FOLD": {"append": ["hash-tail-fold"]},
    "CP": {"set": {"cached_pair_high": "broadcast"}},
    "VC": {"append": ["vector-constants"]},
    "CF": {"set": {"packet_layout": "child-first"}},
}
APPEND_ORDER = ["vector-constants", "hash-tail-fold", "header-read", "pointer-increments"]


def probe_options(base: dict, globals_: list[str], sites: list[tuple[int, int]]) -> dict:
    opts = json.loads(json.dumps(base))
    rules = []
    for g in globals_:
        d = DELTAS[g]
        rules += d.get("append", [])
        opts.update(d.get("set", {}))
    if sites:
        opts.update(DELTAS["CF"]["set"])
        opts["packet_strided_selects"] = [[r, g, 2] for r, g in sites]
    rules = sorted(set(rules), key=APPEND_ORDER.index)
    opts["transform"] = list(opts.get("transform") or []) + rules
    return opts


def probe_plan() -> dict[str, tuple[list[str], list[tuple[int, int]]]]:
    plan = {"base": ([], [])}
    plan.update({g: ([g], []) for g in GLOBALS})
    plan["site:4"] = (["CF"], [(4, 30)])
    plan["site:15"] = (["CF"], [(15, 31)])
    plan.update({f"{a}+{b}": ([a, b], []) for a, b in PAIRS})
    return plan


# Built plans the table is checked against (predicted vs measured rows and bound).
CHECKS = {
    "892": (
        ["CP", "FOLD", "HR", "PI"],
        [(15, g) for g in (31, 30, 26, 29, 24, 25, 27, 28)] + [(4, g) for g in (30, 31, 20, 24, 29, 21, 26, 0)],
    ),
    "891-VC9": (
        ["CP", "FOLD", "HR", "PI", "VC"],
        [(15, g) for g in (31, 30, 26, 29, 24, 25, 27, 28)] + [(4, g) for g in (30, 31, 20, 24, 29, 21, 26, 0)],
    ),
    "two-sites-15": (["CF"], [(15, 31), (15, 30)]),
}


def calibrate(out: Path, plan_path: Path, encoding: str = "aa" + "b" * 30, depth: int = 16) -> dict:
    """Build every probe and check plan at the plan's own greedy settings (one build each),
    keep its SSA and kernel, then price them in a SEPARATE process: the native extension and
    Python OR-Tools (the certificate LP) must not share a process (it segfaults)."""
    import subprocess
    import sys

    from scripts.research.greedy_neighbourhood import build_one

    plan = json.loads(plan_path.read_text())
    base = dict(plan["build_options"], execution_contract="graded")
    out.mkdir(parents=True, exist_ok=True)
    spec, report = {}, {}
    for name, (gl, sites) in {**probe_plan(), **{f"check:{k}": v for k, v in CHECKS.items()}}.items():
        tag = name.replace(":", "_").replace("+", "_")
        r = build_one(plan, probe_options(base, gl, sites), 16, out, tag, encoding)
        if r.get("error") or r.get("invalid") or not (r.get("proved") and r.get("passed")):
            report[name] = {"error": r.get("error") or r.get("invalid") or "not proved/passed"}
            print(name, "ERROR", report[name]["error"], flush=True)
            continue
        spec[name] = {"ssa": r["scheduler_json"], "kernel": r["kernel"]}
        report[name] = {"cycles": r["cycles"], "lanes": r["lanes"], "transform_sites": r.get("transform_sites")}
        print(name, r["cycles"], flush=True)
    (out / "probes.json").write_text(json.dumps(spec, indent=1))
    (out / "builds.json").write_text(json.dumps(report, indent=1))
    subprocess.run(
        [sys.executable, "-m", "scripts.research.stage1_features", "price", str(out), "--depth", str(depth)], check=True
    )
    return json.loads((out / "calibration.json").read_text())


def price_probes(out: Path, depth: int = 16) -> dict:
    """Rows and certificates of built probes (probes.json), the coefficient table, and the
    check of the table against the check builds."""
    spec = json.loads((out / "probes.json").read_text())
    report = json.loads((out / "builds.json").read_text())
    rows = {}
    for name, v in spec.items():
        rr = graph_rows(load_json(v["ssa"]), depth)
        rr.update(certificate_row(v["kernel"]))
        rows[name] = rr
        report[name]["row_bound"] = row_bound(rr)
    table = table_from_probes({k: v for k, v in rows.items() if not k.startswith("check:")})
    for k, (gl, sites) in CHECKS.items():
        if f"check:{k}" in rows:
            pred, got = predict(table, set(gl), sites), rows[f"check:{k}"]
            report[f"check:{k}"].update(
                predicted_bound=row_bound(pred),
                measured_bound=row_bound(got),
                rows_off=sum(pred.get(x, 0) != got.get(x, 0) for x in set(pred) | set(got)),
            )
    (out / "table.json").write_text(json.dumps(table))
    (out / "calibration.json").write_text(json.dumps(report, indent=1))
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    tr = sub.add_parser(
        "tape-rows",
        help="rows of scheduled tapes (e.g. public kernels): valid only for that instruction list "
        "with its scratch addresses and issued engines",
    )
    tr.add_argument("kernel", nargs="+")
    jt = sub.add_parser("joint", help="valid bound with SelectChoice free between FLOW and VALU")
    jt.add_argument("ssa", nargs="+")
    jt.add_argument("--depth", type=int, default=16)
    r = sub.add_parser("rows")
    r.add_argument("ssa", nargs="+")
    r.add_argument("--depth", type=int, default=16)
    s = sub.add_parser("solve")
    s.add_argument("table")
    s.add_argument("--top", type=int, default=8)
    s.add_argument("--no-joint", action="store_true", help="leave SelectChoice out of every row")
    s.add_argument("--contract", default="graded", help="memory-contract preset (solver.memory_contract)")
    s.add_argument(
        "--offer", action="append", default=[], help="NAME,SSA[,KERNEL]: a calibrated build as one literal (OFFERS)"
    )
    s.add_argument(
        "--count-offer",
        action="append",
        default=[],
        help="NAME,N1:SSA1,N2:SSA2[,N:SSA...]: a fixed + per-group offer (COUNT_OFFERS)",
    )
    c = sub.add_parser("check")
    c.add_argument("table")
    c.add_argument("ssa")
    c.add_argument("--literals", default="")
    c.add_argument("--sites", default="", help="r:g,r:g,...")
    k = sub.add_parser("calibrate", help="build the probes (needs a build slot) and write table.json")
    k.add_argument("--out", type=Path, required=True)
    k.add_argument("--plan", type=Path, default=Path("docs/studies/stage1-portable-address-902-plan.json"))
    pr = sub.add_parser("price", help="price built probes (OR-Tools; no extension in-process)")
    pr.add_argument("out", type=Path)
    pr.add_argument("--depth", type=int, default=16)
    t = sub.add_parser("table", help="build the coefficient table from probe row files")
    t.add_argument("probes", help="JSON {probe name: SSA json path}")
    t.add_argument("--out", required=True)
    t.add_argument("--depth", type=int, default=16)
    args = ap.parse_args()
    if args.cmd == "price":
        print(json.dumps(price_probes(args.out, args.depth), indent=1))
        return 0
    if args.cmd == "calibrate":
        print(json.dumps(calibrate(args.out, args.plan), indent=1))
        return 0
    if args.cmd == "tape-rows":
        for p in args.kernel:
            rows = tape_rows(p)
            per = {}
            for key, n in rows.items():
                e, t, u = key.split(":")
                b = int(t) + int(u) + math.ceil(n / CAP[e])
                per[e] = max(per.get(e, (0, "")), (b, key))
            print(p, row_bound(rows), {e: v[0] for e, v in sorted(per.items())})
        return 0
    if args.cmd == "rows":
        for p in args.ssa:
            print(p, row_bound(graph_rows(load_json(p), args.depth)))
    elif args.cmd == "table":
        spec = json.loads(Path(args.probes).read_text())
        probes = {}
        for k, v in spec.items():  # name -> SSA path, or {"ssa": path, "kernel": path}
            v = v if isinstance(v, dict) else {"ssa": v}
            probes[k] = graph_rows(load_json(v["ssa"]), args.depth)
            if v.get("kernel"):
                probes[k].update(certificate_row(v["kernel"]))
        Path(args.out).write_text(json.dumps(table_from_probes(probes)))
    elif args.cmd == "joint":
        for p in args.ssa:
            ssa = load_json(p)
            rows = graph_rows(ssa, args.depth)
            print(p, {"joint": joint_bound(rows), "rows": row_bound(rows)})
    elif args.cmd == "solve":
        table = json.loads(Path(args.table).read_text())
        for spec in args.offer:
            name, ssa_path, *kernel = spec.split(",")
            add_offer(table, name, ssa_path, kernel[0] if kernel else None)
        for spec in args.count_offer:
            name, *pairs = spec.split(",")
            fit = add_count_offer(table, name, {int(n): p for n, p in (q.split(":", 1) for q in pairs)})
            print(
                json.dumps(
                    {"count_offer": name, "probes": fit["probes"], "linearity_deviation": fit["linearity_deviation"]}
                )
            )
        for res in solve(table, args.top, joint=not args.no_joint, contract=args.contract):
            print(json.dumps(res))
        for target in TARGETS:
            print(json.dumps({"target": target}))
        for note in STAGE2_INTERACTIONS:
            print(json.dumps({"stage2_interaction": note}))
    else:
        table = json.loads(Path(args.table).read_text())
        lits = set(filter(None, args.literals.split(",")))
        sites = [tuple(map(int, x.split(":"))) for x in filter(None, args.sites.split(","))]
        pred = predict(table, lits, sites)
        got = graph_rows(load_json(args.ssa))
        keys = set(pred) | set(got)
        off = {k: got.get(k, 0) - pred.get(k, 0) for k in keys if got.get(k, 0) != pred.get(k, 0)}
        print(
            json.dumps(
                {
                    "predicted_bound": row_bound(pred),
                    "measured_bound": row_bound(got),
                    "rows_off": len(off),
                    "max_abs_off": max(map(abs, off.values()), default=0),
                }
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
