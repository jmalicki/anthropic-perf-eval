"""Typed true-parity alternatives before schedule or scratch placement."""

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import json

from .providers import Port, Problem, Provider, Work, solve, validate_cover

SCHEMA = "true-parity-forward/1"


@dataclass(frozen=True)
class Site:
    identity: tuple[int, int]
    pointer: str
    lazy: str
    restored: str
    one: str
    two: str
    bias: str
    bias_minus_one: str
    parity: str
    output: str
    parity_op: int
    select_op: int
    fma_op: int

    def provider_id(self, form):
        return f"parity:{self.parity_op}:{form}"


def operands(op):
    return tuple(
        f"v{v['id']}_{'v' if v['width'] == 'vector' else 's'}"
        for operand in op["srcs"]
        if (v := operand.get("VReg")) is not None
    )


def discover(graph):
    """Derive executable virtual edges under the caller's index-plus-one ABI."""
    ops = graph["ssa_ops"]
    defs = {o["dest"]: o for o in ops if o.get("dest")}
    uses = defaultdict(list)
    for op in ops:
        for name in operands(op):
            uses[name].append(op)
    aliases = {f"v{v}_v": tuple(f"v{i}_s" for i in lanes)
               for v, lanes in graph.get("vector_group_lanes", {}).items()}

    def is_private(name, user):
        return uses[name] == [user] and not any(uses[lane] for lane in aliases.get(name, ()))

    def literal(name):
        op = defs.get(name) or {}
        if (op.get("engine"), op.get("opcode")) == ("valu", "vbroadcast"):
            (scalar,) = operands(op)
            op = defs.get(scalar) or {}
        if op.get("engine") == "load" and op.get("opcode") in ("const", "const_choice"):
            return op["srcs"][0].get("Imm")
        return None

    sites = []
    for fma in ops:
        region = fma.get("region") or {}
        if (region.get("kind"), fma["engine"], fma["opcode"]) != ("index_step", "valu", "multiply_add"):
            continue
        rid, group = region.get("round"), region.get("group")
        if not isinstance(rid, int) or not isinstance(group, int):
            continue
        try:
            pointer, two, addend = operands(fma)
            select = defs[addend]
            parity, low, high = operands(select)
            bit = defs[parity]
            lazy, one = operands(bit)
            (bias_op,) = operands(defs[high])
            num, forest = operands(defs[bias_op])
            (header_word,) = operands(defs[forest])
            if ((select["engine"], select["opcode"]) != ("flow", "vselect") or
                    (bit["engine"], bit["opcode"]) != ("valu", "&") or
                    (defs[high]["engine"], defs[high]["opcode"]) != ("valu", "vbroadcast") or
                    (defs[bias_op]["engine"], defs[bias_op]["opcode"]) != ("alu", "-") or
                    (defs[forest]["engine"], defs[forest]["opcode"]) != ("load", "load") or
                    (defs[low]["engine"], defs[low]["opcode"], operands(defs[low])) != ("valu", "-", (high, one)) or
                    tuple(map(literal, (two, one, num, header_word))) != (2, 1, 9, 4) or
                    not all(name.endswith("_v") for name in (pointer, two, addend, parity, low, high, lazy, one)) or
                    not is_private(addend, fma) or not is_private(parity, select) or
                    any(op.get("keep_live") or op.get("trace_id") is not None for op in (bit, select))):
                continue
            (restored,) = [op["dest"] for op in uses[lazy]
                           if (op["engine"], op["opcode"]) == ("valu", "^")
                           and len(operands(op)) == 2 and operands(op)[0] == lazy
                           and literal(operands(op)[1]) == 0xb55a4f09 and
                           (uses[op["dest"]] or any(uses[lane] for lane in aliases.get(op["dest"], ())))]
        except (ValueError, KeyError, TypeError):
            continue
        sites.append(Site((rid, group), pointer, lazy, restored, one, two, high, low, parity,
                          fma["dest"], bit["id"], select["id"], fma["id"]))
    if len({site.identity for site in sites}) != len(sites):
        raise ValueError("ambiguous parity site identity")
    return tuple(sites)


def provider_problem(sites):
    def pointer(name):
        return Port(name, "v8:u32:index-plus-one")
    def vector(name):
        return Port(name, "v8:u32")
    outputs = {pointer(site.output) for site in sites}
    providers, baseline = [], []
    for site in sites:
        common = (pointer(site.pointer), vector(site.one), vector(site.two))
        original = site.provider_id("native")
        providers.append(Provider(original, (*common, vector(site.lazy), vector(site.bias),
                                             vector(site.bias_minus_one)), (pointer(site.output),), Work(valu=2, flow=1)))
        providers.append(Provider(site.provider_id("forward"), (*common, vector(site.restored)),
                                  (pointer(site.output),), Work(valu=2)))
        baseline.append(original)
    inputs = {operand for provider in providers for operand in provider.inputs} - outputs
    return Problem(tuple(sorted(inputs)), tuple(sorted(outputs)), tuple(providers), tuple(baseline))


def source_digest(graph):
    fields = ("id", "engine", "opcode", "srcs", "dest", "region", "keep_live", "trace_id")
    shapes = [{key: op.get(key) for key in fields} for op in graph["ssa_ops"]]
    raw = json.dumps([shapes, graph.get("vector_group_lanes", {})], sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def make_plan(graph, *, requested=None, deterministic_time=1.0):
    """Emit a normal typed provider cover; all counts are a macro relaxation."""
    sites = discover(graph)
    if not sites:
        raise ValueError("no true-parity forwarding sites")
    problem = provider_problem(sites)
    result = None
    if requested is None:
        result = solve(problem, deterministic_time=deterministic_time)
        cover = max(result["covers"], key=lambda c: sum(p.endswith(":forward") for p in c), default=problem.baseline)
    else:
        if requested - {site.identity for site in sites}:
            raise ValueError("requested parity site is outside the typed source")
        cover = [site.provider_id("forward" if site.identity in requested else "native") for site in sites]
    validate_cover(problem, cover)
    return {"schema": SCHEMA, "source": source_digest(graph), "coordinate": "index-plus-one",
            "providers": list(cover), "count_result": result}


def selection(plan, graph):
    """Re-derive the typed cover from a fresh source before physical placement."""
    if (plan.get("schema"), plan.get("source"), plan.get("coordinate")) != (
        SCHEMA, source_digest(graph), "index-plus-one"
    ):
        raise ValueError("parity plan source or coordinate does not match")
    sites = discover(graph)
    providers = plan["providers"]
    validate_cover(provider_problem(sites), providers)
    return {site.identity: site for site in sites if site.provider_id("forward") in providers}
