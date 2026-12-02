"""Whole-level gather representations on the native emission graph."""

from dataclasses import replace

from problem import HASH_STAGES, VLEN
from scripts.address_forms_producer import _G, _vid
from solver.count_bounds.providers import Port, Problem, Provider, Setup, Work, solve


def discover(graph, native_sites, depth, batch, seed):
    """Bind typed consumer and constructor work before using any issue cycle.

    The native-wide eager loops have one VLOAD, XOR, and VSTORE per vector.
    Count a raw correction only when an actual gather-region vector XOR has
    the stage-five constant. Other work is relaxed. A fixed scope changing
    its constructor, sharing rules or private ops needs another projection.
    """
    width = 1 << depth
    sites = {(rnd, group) for level, rnd, group in native_sites if level == depth}
    regions = {site: [] for site in sites}
    for op in graph["ssa_ops"]:
        r = op.get("region") or {}
        key = r.get("round"), r.get("group")
        if key in regions and r.get("depth") == depth and r.get("kind") == "tree_access:gather":
            regions[key].append(op)
    if not regions or not all(regions.values()):
        return None, {"status": "UNRESOLVED", "reason": "native gather consumers do not match emitted regions"}
    facts = _G(graph)
    mask = HASH_STAGES[-1][1]
    charged = set()
    if seed == "raw":
        for ops in regions.values():
            for op in ops:
                if (
                    op["engine"] == "valu"
                    and op["opcode"] == "^"
                    and any(facts.const(_vid(src)) == mask for src in op["srcs"])
                ):
                    charged.add(op["id"])
                    break
    grouped = sorted(sites)
    inputs = [Port(f"tree:{depth}", "memory:u32:raw")]
    outputs = [Port(f"tree-restored:{depth}", "memory:u32:raw")]
    for rnd, group in grouped:
        inputs.extend((Port(f"state:{rnd}:{group}", "v8:u32:lazy"), Port(f"index:{rnd}:{group}", "v8:u32:index")))
        outputs.append(Port(f"mixed:{rnd}:{group}", "v8:u32:hash-input"))
    chunks = width // VLEN
    family = {"raw": (Work(valu=len(charged)), ()), "tree": (Work(), ("prepare-tree", "restore-tree"))}
    if width <= batch:
        family["values"] = Work(), ("prepare-values",)
    constructor = Work(valu=chunks, load=chunks, store=chunks)
    setups = tuple(Setup(name, constructor) for name in sorted({s for _, setup in family.values() for s in setup}))
    providers = tuple(
        Provider(name, tuple(inputs), tuple(outputs), work, setup) for name, (work, setup) in family.items()
    )
    # This constructor covers all consumers atomically, so incompatible stores
    # to the original tree and the borrowing values buffer cannot be mixed.
    baseline = seed if seed in family else "raw"
    problem = Problem(tuple(inputs), tuple(outputs), providers, (baseline,), setups)
    return problem, {
        "sites": [list(site) for site in grouped],
        "raw_correction_ops": sorted(charged),
        "constructor_vectors": chunks,
        "available": list(family),
    }


def rank(problem, incumbent, budget):
    """Choose the next covers by count. Keep higher counts and timeouts open."""
    candidates = tuple(p for p in problem.providers if p.id != incumbent)
    selected, solves = [], []
    while candidates and len(selected) < budget:
        scope = replace(problem, providers=candidates, baseline=(candidates[0].id,))
        result = solve(scope, tie_limit=1)
        solves.append({k: result[k] for k in ("status", "objective", "objective_lower", "covers")})
        if not result["covers"]:
            break
        (chosen,) = result["covers"][0]
        selected.append(chosen)
        candidates = tuple(p for p in candidates if p.id != chosen)
    return {"selected": selected, "pending": [p.id for p in candidates], "solves": solves}
