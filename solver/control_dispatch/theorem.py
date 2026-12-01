"""Check finite guarded dispatch contracts without assuming a particular kernel.

This checks symbolic region summaries, not machine-code conformance. A compiler
must separately establish that each emitted case implements its summary and that
its guard, timing and relocation metadata match the actual control-flow graph.
"""

from dataclasses import dataclass
import z3
from z3.z3util import get_vars


@dataclass(frozen=True)
class Effect:
    address: z3.BitVecRef
    value: z3.BitVecRef


@dataclass(frozen=True)
class Case:
    key: int
    target: int
    liveouts: tuple
    effects: tuple[Effect, ...]
    body_cycles: int


@dataclass(frozen=True)
class Contract:
    inputs: tuple
    guard: z3.BoolRef
    key: z3.BitVecRef
    target: z3.BitVecRef
    cases: tuple[Case, ...]
    reference_liveouts: tuple
    reference_effects: tuple[Effect, ...]
    key_cycles: int
    join_cycles: int
    code_bundles: int
    code_base: int = 0


def verify(contract, timeout_ms=5000):
    """Prove guarded coverage, target mapping and equal ordered boundary effects.

    Returns PROVED, REFUTED, UNKNOWN, or UNREACHABLE (an impossible guard). Worst time is reported only when every
    solver query is definitive; it includes key, body and join on each reachable
    key. Code footprint is static and separate from executed-path time. The
    caller supplies and must validate all timing and implementation claims.
    """
    c = contract
    if type(timeout_ms) is not int or timeout_ms < 0:
        raise ValueError("invalid timeout")
    if (
        not z3.is_bool(c.guard)
        or not z3.is_bv(c.key)
        or not z3.is_bv(c.target)
        or c.key.size() != 32
        or c.target.size() != 32
    ):
        raise ValueError("guard must be Boolean; key and target must be 32-bit words")
    if not c.cases or len({x.key for x in c.cases}) != len(c.cases):
        raise ValueError("unique nonempty case keys required")
    if len({x.target for x in c.cases}) != len(c.cases):
        raise ValueError("case targets must be distinct")
    if (
        any(type(x) is not int or x < 0 for x in (c.key_cycles, c.join_cycles, c.code_bundles, c.code_base))
        or not c.code_bundles
        or c.code_base + c.code_bundles > 2**32
    ):
        raise ValueError("nonnegative cycle counts and positive footprint required")
    if any(
        type(x.key) is not int
        or not 0 <= x.key < 2**32
        or type(x.target) is not int
        or not c.code_base <= x.target < c.code_base + c.code_bundles
        or type(x.body_cycles) is not int
        or x.body_cycles < 1
        for x in c.cases
    ):
        raise ValueError("invalid key, target or body cost")
    if len({str(x) for x in c.inputs}) != len(c.inputs) or any(
        not z3.is_bv(x) or x.size() != 32 or not z3.is_const(x) or x.decl().kind() != z3.Z3_OP_UNINTERPRETED
        for x in c.inputs
    ):
        raise ValueError("distinct word input symbols required")
    if any(len(x.liveouts) != len(c.reference_liveouts) or len(x.effects) != len(c.reference_effects) for x in c.cases):
        raise ValueError("all paths must provide the same ordered boundary shape")
    expressions = [c.guard, c.key, c.target, *c.reference_liveouts]
    expressions.extend(x for e in c.reference_effects for x in (e.address, e.value))
    for case in c.cases:
        expressions.extend(case.liveouts)
        expressions.extend(x for e in case.effects for x in (e.address, e.value))
    if any(not z3.is_expr(x) for x in expressions):
        raise ValueError("boundary expressions must be symbolic words")
    if any(not z3.is_bv(x) or x.size() != 32 for x in expressions[1:]):
        raise ValueError("boundary expressions must be 32-bit words")
    stack = list(expressions)
    while stack:
        node = stack.pop()
        if z3.is_quantifier(node) or not z3.is_app(node):
            raise ValueError("quantified expressions are not supported")
        if not (z3.is_bool(node) or z3.is_bv(node)):
            raise ValueError("only Boolean and bit-vector expressions are supported")
        if node.decl().kind() == z3.Z3_OP_UNINTERPRETED and node.num_args():
            raise ValueError("uninterpreted functions are not supported")
        stack.extend(node.children())
    declared = set(c.inputs)
    if any(v not in declared for expr in expressions for v in get_vars(expr)):
        raise ValueError("every symbolic input must be declared")

    def query(*constraints):
        s = z3.SolverFor("QF_BV")
        s.set(timeout=timeout_ms)
        s.add(*constraints)
        r = s.check()
        return r, (str(s.model()) if r == z3.sat else s.reason_unknown() if r == z3.unknown else "")

    r, detail = query(c.guard, z3.And(*(c.key != case.key for case in c.cases)))
    if r != z3.unsat:
        return {"status": "REFUTED" if r == z3.sat else "UNKNOWN", "reason": "guarded key coverage", "detail": detail}
    reachable = []
    costs = {}
    for case in c.cases:
        path = z3.And(c.guard, c.key == case.key)
        r, detail = query(path)
        if r == z3.unknown:
            return {"status": "UNKNOWN", "reason": "case reachability", "detail": detail}
        if r == z3.unsat:
            continue
        diffs = [c.target != case.target]
        diffs.extend(a != b for a, b in zip(case.liveouts, c.reference_liveouts))
        for a, b in zip(case.effects, c.reference_effects):
            diffs.extend((a.address != b.address, a.value != b.value))
        r, detail = query(path, z3.Or(*diffs))
        if r != z3.unsat:
            return {
                "status": "REFUTED" if r == z3.sat else "UNKNOWN",
                "reason": f"target or boundary at key {case.key}",
                "detail": detail,
            }
        reachable.append(case.key)
        costs[case.key] = c.key_cycles + case.body_cycles + c.join_cycles
    if not reachable:
        return {"status": "UNREACHABLE", "reason": "guard has no reachable key"}
    return {
        "status": "PROVED",
        "reachable_keys": tuple(reachable),
        "path_cycles": costs,
        "worst_cycles": max(costs.values()),
        "code_bundles": c.code_bundles,
    }
