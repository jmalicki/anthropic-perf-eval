"""Finite path charges for CFG boundaries; no implicit reachability proof."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    key: tuple[int, ...]
    stage_cycles: tuple[int, ...]


def summarize(domain, cases):
    """Exhaust a *declared* finite feasible-key domain with complete case costs.

    The caller must prove the declared domain and costs apply to the actual CFG.
    This function does not infer reachability, resource feasibility or optimality.
    """
    domain = tuple(domain)
    cases = tuple(cases)
    if not domain or len(set(domain)) != len(domain) or any(not isinstance(k, tuple) for k in domain):
        raise ValueError("finite nonempty unique tuple keys required")
    by_key = {c.key: c for c in cases}
    if len(by_key) != len(cases) or set(by_key) != set(domain):
        raise ValueError("every declared key must have exactly one path charge")
    widths = {len(c.stage_cycles) for c in cases}
    if len(widths) != 1 or 0 in widths or any(type(v) is not int or v < 0 for c in cases for v in c.stage_cycles):
        raise ValueError("paths need equal nonempty nonnegative stage charges")
    exact = max(sum(by_key[k].stage_cycles) for k in domain)
    independent = sum(max(c.stage_cycles[i] for c in cases) for i in range(next(iter(widths))))
    return {
        "declared_keys": domain,
        "path_cycles": {k: sum(by_key[k].stage_cycles) for k in domain},
        "worst_case": exact,
        "independent_stage_maxima": independent,
    }


def correlated_example():
    """Two runtime branches use the same bit; every path has five ALU adds."""
    code = []

    def stage(false_count, true_count):
        branch = len(code)
        code.append({})
        false_pc = len(code)
        for _ in range(false_count):
            code.append({"alu": [("+", 100, 100, 3)]})
        false_last = len(code) - 1
        true_pc = len(code)
        for _ in range(true_count):
            code.append({"alu": [("+", 100, 100, 3)]})
        true_last = len(code) - 1
        join = len(code)
        code[branch] = {"flow": [("cond_jump", 1, true_pc)]}
        code[false_last]["flow"] = [("jump", join)]
        code[true_last]["flow"] = [("jump", join)]

    stage(1, 4)
    stage(4, 1)
    cases = (Case((0,), (2, 5)), Case((1,), (5, 2)))
    return tuple(code), cases


def correlated_envelope(api):
    """Export the example's correlated dynamic work to the path-aware core.

    Both keys are reachable because the region's selector is a caller-provided
    bit. The caller must prove that input contract at its boundary. These work
    vectors are counted from the emitted paths, not inferred from cycles.
    """
    scenarios = []
    for key, counts in ((0, (1, 4)), (1, (4, 1))):
        work = tuple((f"branch.{i}", api.Work(alu=n, flow=2)) for i, n in enumerate(counts))
        scenarios.append(api.Scenario(id=f"key.{key}", providers=work))
    return api.PathEnvelope(scenarios=tuple(scenarios), complete=True, unresolved=())
