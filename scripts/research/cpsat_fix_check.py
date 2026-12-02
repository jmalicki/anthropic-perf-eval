"""Superset test: is a target schedule a solution of an exported CP-SAT model?

WORKER_RULES "CP-SAT results: more options can never make the optimum worse" asks for this
check whenever two CP-SAT results are compared, and the restriction audit
(docs/research/cpsat-search-diagnosis.md) uses it to find which heuristic restriction excludes
a known-good schedule from a model built around another hint.

Given the model (CPSAT_EXPORT_MODEL) and two scheduler output JSONs on the same op graph, the
HINT one the model was built from and the TARGET:

1. Map op index -> op id: the model's hint for ``c{idx}`` is compared with the HINT JSON's
   ``ssa_ops`` cycles by position (the model's op list is the ssa_ops list); the agreement rate
   is printed and must be 100 %.
2. Domain check (arithmetic): every target cycle / lane cycle outside its variable's domain is
   counted. Domains carry the greedy ALAP cap and the ASAP/ALAP tightening, so this attributes
   exclusions to domains.
3. Named-row check (arithmetic): linear rows whose variables are all primary (``c``, ``shift``,
   ``alu_c``) are evaluated on the target; violated rows are reported by name prefix
   (``sym_ord``, ``sym_lex``, ``prec_raw`` ...).
4. Optionally (``--solve --target-model TARGET.pb``) fix the target hint's primary values,
   encoding choices, and makespan. The source JSON must be from the exact model hint, not a
   separate greedy run. Domain widening is experimental and changes the original model.

Usage:
  uv run python scripts/research/cpsat_fix_check.py MODEL.pb HINT.ssa.json TARGET.ssa.json \
      [--solve --target-model TARGET.pb --expected-makespan N --dtime 60 --widen --drop-prefix sym_ord,sym_lex]

With --full-hint the two JSON arguments may both be omitted. The resulting check establishes
feasibility of the full target vector in the source model, without identifying the native graph.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(__file__))
from cpsat_proto_ops import (  # noqa: E402
    domain_contains,
    drop_named_constraints,
    index_ops,
    load_model,
    select_fma_literals,
    set_domain,
    solve,
)


def target_values(sched: dict) -> tuple[list[dict], dict[int, list[int]]]:
    ssa = sched["ssa_ops"]
    lanes = {int(k): v for k, v in sched.get("shifted_alu_cycles", {}).items()}
    return ssa, lanes


def const_choices(model):
    pattern = re.compile(r"^const_choice_(?:\d+|enc_\d+_\d+)$")
    return {v.name for v in model.variables if pattern.fullmatch(v.name)}


def widenable_time(name):
    return name.startswith(
        (
            "completion_c",
            "live_",
            "delta_read_end_",
            "select_fma_end_",
            "init_live_",
            "segment_end",
            "pool_group_",
            "max_cycle",
            "makespan",
            "alu_c",
        )
    )


def transfer_selects(model, target_model, thint, assign):
    source_selects, target_selects = select_fma_literals(model), select_fma_literals(target_model)
    for idx, lit in source_selects.items():
        if idx not in target_selects:
            continue
        tlit = target_selects[idx]
        tv = tlit if tlit >= 0 else -tlit - 1
        if tv in thint:
            selected = thint[tv] if tlit >= 0 else 1 - thint[tv]
            sv = lit if lit >= 0 else -lit - 1
            assign[sv] = selected if lit >= 0 else 1 - selected


def full_hint_assignment(source, target):
    """Fix every variable only after verifying ordered model structure."""
    if len(source.variables) != len(target.variables) or any(
        a.name != b.name for a, b in zip(source.variables, target.variables)
    ):
        raise ValueError("full hint: variable names or order differ")
    if len(source.constraints) != len(target.constraints) or any(
        a.SerializeToString(deterministic=True) != b.SerializeToString(deterministic=True)
        for a, b in zip(source.constraints, target.constraints)
    ):
        raise ValueError("full hint: constraints or order differ")
    for field in ("objective", "floating_point_objective"):
        if getattr(source, field).SerializeToString(deterministic=True) != getattr(target, field).SerializeToString(
            deterministic=True
        ):
            raise ValueError(f"full hint: {field} differs")
    if list(source.assumptions) != list(target.assumptions):
        raise ValueError("full hint: assumptions differ")
    vs, values = target.solution_hint.vars, target.solution_hint.values
    if len(vs) != len(values) or len(set(vs)) != len(vs) or any(v < 0 or v >= len(target.variables) for v in vs):
        raise ValueError("full hint: invalid or duplicate hint indices")
    assignment = dict(zip(vs, values))
    for i, var in enumerate(target.variables):
        if i not in assignment and len(var.domain) == 2 and var.domain[0] == var.domain[1]:
            assignment[i] = var.domain[0]
        if i not in assignment:
            raise ValueError(f"full hint: missing non-singleton variable {i} ({var.name})")
        if not domain_contains(target, i, assignment[i]) or not domain_contains(source, i, assignment[i]):
            raise ValueError(f"full hint: value for variable {i} ({var.name}) outside a model domain")
    return assignment


def validate_full_response(assignment, solution):
    if len(solution) != len(assignment) or any(solution[i] != value for i, value in assignment.items()):
        raise ValueError("solver response does not match the fixed full target vector")


def validate_solve_inputs(model, ops, hint, hssa, tssa, target_model, assign, *, full_vector=False):
    """Reject incomplete or ambiguous assignments before calling the solver."""
    if target_model is None:
        raise ValueError("--solve requires --target-model: JSON omits whole shifted ops")
    if not full_vector and any(v.name.startswith("cse_sub_") for m in (model, target_model) for v in m.variables):
        raise ValueError("CSE shared-SUB timing is unsupported: group identity and cycle are not fixed")
    if len(hssa) != len(tssa) or set(ops) != set(range(len(hssa))):
        raise ValueError("model and schedules have different op counts or indices")
    if full_vector:
        c_names = [v.name for v in model.variables if re.fullmatch(r"c\d+", v.name)]
        if len(c_names) != len(ops) or len(set(c_names)) != len(c_names):
            raise ValueError("full hint: cycle variable names are missing or duplicated")
    for label, ssa in (("hint", hssa), ("target", tssa)):
        ids = [op.get("id") for op in ssa]
        if None in ids or len(set(ids)) != len(ids):
            raise ValueError(f"{label} schedule has missing or duplicate op ids")
    for i, (h, t) in enumerate(zip(hssa, tssa)):
        for key in (
            "id",
            "engine",
            "opcode",
            "dest",
            "srcs",
            "dep_ids",
            "mem_deps",
            "select_fma_vector_ops",
            "const_alu_derivable",
            "const_encodings",
        ):
            hv, tv = h.get(key), t.get(key)
            if key == "mem_deps":
                hv, tv = hv or [], tv or []
            if key in ("dep_ids", "mem_deps") and hv is not None and tv is not None:
                hv = sorted(json.dumps(x, sort_keys=True) for x in hv)
                tv = sorted(json.dumps(x, sort_keys=True) for x in tv)
            if (
                key not in ("mem_deps", "select_fma_vector_ops", "const_alu_derivable", "const_encodings")
                and (key not in h or key not in t)
            ) or hv != tv:
                raise ValueError(f"op {i} graph mismatch or missing {key}")
        c = ops[i].c
        if c is None or c not in hint or h.get("cycle") != hint[c]:
            raise ValueError(f"op {i} source model hint does not match hint JSON")
        if full_vector and (c not in assign or t.get("cycle") != assign[c]):
            raise ValueError(f"op {i} target model hint does not match target JSON")

    if full_vector:
        return

    def unique_names(m, relevant):
        names = [v.name for v in m.variables if v.name in relevant]
        if len(names) != len(set(names)):
            raise ValueError("model has duplicate variable names")

    def checked_hint(m):
        vs, values = m.solution_hint.vars, m.solution_hint.values
        if len(vs) != len(values) or len(set(vs)) != len(vs):
            raise ValueError("model hint has duplicate or mismatched entries")
        return dict(zip(vs, values))

    source_const, target_const = const_choices(model), const_choices(target_model)
    if source_const != target_const:
        raise ValueError("constant choices differ between models")
    relevant = {model.variables[v].name for ov in ops.values() for v in ov.primary()}
    relevant.update(source_const)
    relevant.add("makespan")
    for m in (model, target_model):
        relevant.update(
            m.variables[lit if lit >= 0 else -lit - 1].name
            for lit in select_fma_literals(m).values()
            if m.variables[lit if lit >= 0 else -lit - 1].name
        )
    unique_names(model, relevant)
    unique_names(target_model, relevant)
    checked_hint(model)
    thint = checked_hint(target_model)
    tops, _ = index_ops(target_model)
    if set(tops) != set(ops):
        raise ValueError("target model has different op indices")
    for i, ov in ops.items():
        source_names = {model.variables[v].name for v in ov.primary()}
        target_names = {target_model.variables[v].name for v in tops[i].primary()}
        if source_names != target_names or not source_names:
            raise ValueError(f"op {i} primary variables differ between models")
        tc = tops[i].c
        if tc is None or tc not in thint or tssa[i].get("cycle") != thint[tc]:
            raise ValueError(f"op {i} target model hint does not match target JSON")
    expected = {v for ov in ops.values() for v in ov.primary()}
    source_selects = select_fma_literals(model)
    target_selects = select_fma_literals(target_model)
    if set(source_selects) != set(target_selects):
        raise ValueError("select choices differ between models")
    expected.update(lit if lit >= 0 else -lit - 1 for lit in source_selects.values())
    source_names = {v.name: i for i, v in enumerate(model.variables) if v.name in relevant}
    target_names = {v.name: i for i, v in enumerate(target_model.variables) if v.name in relevant}
    for name in source_const | {"makespan"}:
        if name not in source_names or name not in target_names or target_names[name] not in thint:
            raise ValueError(f"target hint missing {name}")
        expected.add(source_names[name])
    if set(assign) != expected:
        raise ValueError(f"target primary assignment incomplete: {len(assign)}/{len(expected)}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model")
    ap.add_argument("hint_json", nargs="?")
    ap.add_argument("target_json", nargs="?")
    ap.add_argument("--solve", action="store_true")
    ap.add_argument("--full-hint", action="store_true", help="verify identical model structure and fix every variable")
    ap.add_argument(
        "--target-model",
        help="take the target's primary values from this model's hint "
        "(exact; shifted_alu_cycles in a scheduler JSON omits whole shifts)",
    )
    ap.add_argument("--widen", action="store_true", help="experimentally widen domains (changes the model)")
    ap.add_argument("--expected-makespan", type=int, help="reject a target hint with a different makespan")
    ap.add_argument("--drop-prefix", default="", help="comma list of constraint-name prefixes to drop")
    ap.add_argument("--dtime", type=float, default=60.0)
    ap.add_argument("--workers", type=int, default=1)
    a = ap.parse_args()

    if (a.hint_json is None) != (a.target_json is None) or (not a.full_hint and a.hint_json is None):
        ap.error("provide both scheduler JSONs, or omit both only with --full-hint")

    model = load_model(a.model)
    ops, names = index_ops(model)
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values))
    if a.hint_json is not None:
        with open(a.hint_json) as f:
            hj = json.load(f)
        with open(a.target_json) as f:
            tj = json.load(f)
        hssa, _ = target_values(hj)
        tssa, tlanes = target_values(tj)

    if a.full_hint:
        if not a.solve or not a.target_model or a.widen or a.drop_prefix:
            print("--full-hint requires --solve and --target-model, without --widen or --drop-prefix", file=sys.stderr)
            return 1
        try:
            tm = load_model(a.target_model)
            assign = full_hint_assignment(model, tm)
            if len(model.solution_hint.vars) != len(model.solution_hint.values) or len(
                set(model.solution_hint.vars)
            ) != len(model.solution_hint.vars):
                raise ValueError("source hint has duplicate or mismatched entries")
            if a.hint_json is not None:
                validate_solve_inputs(model, ops, hint, hssa, tssa, tm, assign, full_vector=True)
            else:
                print(
                    "full-hint scope: ordered model structure and complete target vector "
                    "(hint plus singleton domains); native graph identity not checked"
                )
            makespans = [i for i, v in enumerate(model.variables) if v.name == "makespan"]
            if len(makespans) != 1:
                raise ValueError("full hint: expected one makespan variable")
            ms = assign[makespans[0]]
            if a.expected_makespan is not None and ms != a.expected_makespan:
                raise ValueError(f"target makespan {ms} does not match expected {a.expected_makespan}")
        except ValueError as exc:
            print(f"cannot solve full target: {exc}", file=sys.stderr)
            return 1
        m = type(model)()
        m.CopyFrom(model)
        for v, value in assign.items():
            set_domain(m, v, value, value)
        del m.solution_hint.vars[:]
        del m.solution_hint.values[:]
        del m.search_strategy[:]
        st, obj, bound, resp, _ = solve(m, dtime=a.dtime, workers=a.workers)
        if st in ("OPTIMAL", "FEASIBLE"):
            try:
                validate_full_response(assign, resp.solution)
            except ValueError as exc:
                print(f"cannot certify full target: {exc}", file=sys.stderr)
                return 1
        print(
            f"full-target solve: {st}, fixed {len(assign)} variables, makespan {ms}, "
            f"objective {obj}, {resp.deterministic_time:.1f} dtime, {resp.wall_time:.1f}s"
        )
        return 0 if st in ("OPTIMAL", "FEASIBLE") else 1

    # 1. mapping
    agree = sum(1 for idx, ov in ops.items() if ov.c in hint and idx < len(hssa) and hssa[idx]["cycle"] == hint[ov.c])
    hinted = sum(1 for ov in ops.values() if ov.c in hint)
    print(
        f"model: {len(model.variables)} vars, {len(model.constraints)} constraints, {len(ops)} ops; "
        f"hint JSON {len(hssa)} ssa_ops, target {len(tssa)}"
    )
    print(f"mapping idx -> ssa_ops position: {agree}/{hinted} hinted c-vars agree with the hint JSON")
    if hinted == 0 or agree != hinted:
        print("WARNING: mapping not exact; results below are unreliable")
    tid = {op["id"]: op for op in tssa}

    # 2. target assignment of primary vars
    assign: dict[int, int] = {}
    tm = None
    if a.target_model:
        # exact: the target model's hint (same op graph, same variable names)
        tm = load_model(a.target_model)
        thint = dict(zip(tm.solution_hint.vars, tm.solution_hint.values))
        tnames = {v.name: i for i, v in enumerate(tm.variables) if v.name}
        for idx, ov in ops.items():
            for v in ov.primary():
                tv = tnames.get(model.variables[v].name)
                if tv is not None and tv in thint:
                    assign[v] = thint[tv]
        # Select literals can be unnamed and may have opposite polarity across exports.
        transfer_selects(model, tm, thint, assign)
        source_names = {v.name: i for i, v in enumerate(model.variables) if v.name}
        for name in const_choices(model) | {"makespan"}:
            if name in source_names and name in tnames and tnames[name] in thint:
                assign[source_names[name]] = thint[tnames[name]]
        print(f"target from {a.target_model}'s hint: {len(assign)} primary values")
    for idx, ov in [] if a.target_model else ops.items():
        if idx >= len(hssa):
            continue
        op = tid.get(hssa[idx]["id"])
        if op is None or op.get("cycle") is None:
            continue
        shifted = op["id"] in tlanes
        if ov.shift is not None:
            assign[ov.shift] = 1 if shifted else 0
        elif shifted:
            print(f"op {op['id']} shifted in target but not shiftable in model")
        if ov.c is not None:
            assign[ov.c] = op["cycle"]
        if shifted and ov.lanes:
            for v, cyc in zip(ov.lanes, tlanes[op["id"]]):
                assign[v] = cyc
    out_of_domain = Counter()
    worst = []
    for v, val in assign.items():
        if not domain_contains(model, v, val):
            nm = model.variables[v].name
            d = list(model.variables[v].domain)
            kind = nm.split("_")[0] if not nm.startswith("c") or nm.startswith("completion") else "c"
            out_of_domain["late" if val > d[-1] else "early"] += 1
            worst.append((val - d[-1] if val > d[-1] else val - d[0], nm, val, d))
    print(f"domain check: {sum(out_of_domain.values())} target values outside their domain {dict(out_of_domain)}")
    worst.sort(key=lambda x: -abs(x[0]))
    for w in worst[:5]:
        print("   ", w)

    # 3. linear rows over primary vars only
    primary = set(assign)
    viol = Counter()
    checked = Counter()
    for c in model.constraints:
        if c.WhichOneof("constraint") != "linear" or c.enforcement_literal:
            continue
        vs = list(c.linear.vars)
        if not vs or not all(v in primary for v in vs):
            continue
        val = sum(co * assign[v] for v, co in zip(vs, c.linear.coeffs))
        d = c.linear.domain
        ok = any(d[i] <= val <= d[i + 1] for i in range(0, len(d), 2))
        prefix = "_".join(c.name.split("_")[:2]) if c.name else "(unnamed)"
        checked[prefix] += 1
        if not ok:
            viol[prefix] += 1
    print(
        "violated unconditional primary-only rows by name prefix:",
        dict(viol) or "none",
        f"(checked {sum(checked.values())} rows)",
    )

    if not a.solve:
        return 0
    try:
        validate_solve_inputs(model, ops, hint, hssa, tssa, tm, assign)
    except ValueError as exc:
        print(f"cannot solve fixed target: {exc}", file=sys.stderr)
        return 1
    if a.expected_makespan is not None and assign[names["makespan"]] != a.expected_makespan:
        print(
            f"cannot solve fixed target: target makespan {assign[names['makespan']]} "
            f"does not match expected {a.expected_makespan}",
            file=sys.stderr,
        )
        return 1
    if out_of_domain and not a.widen:
        print("cannot solve fixed target: target values outside domains; use an open model or --widen", file=sys.stderr)
        return 1
    m = type(model)()
    m.CopyFrom(model)
    if a.drop_prefix:
        n = drop_named_constraints(m, tuple(a.drop_prefix.split(",")))
        print(f"dropped {n} constraints with prefixes {a.drop_prefix}")
    widened = 0
    for v, val in assign.items():
        if not domain_contains(m, v, val):
            widened += 1
        set_domain(m, v, val, val)
    if a.widen:
        # auxiliary integer vars (completion, live ends, makespan) may also carry capped domains
        # (time variables only, by name; capacity variables such as scratch_pool_* are untouched)
        horizon = max(assign.values()) + 3
        for i, var in enumerate(m.variables):
            d = var.domain
            if i not in assign and len(d) == 2 and d[1] < horizon + 2 and widenable_time(var.name):
                d[1] = horizon + 2
    del m.solution_hint.vars[:]
    del m.solution_hint.values[:]
    del m.search_strategy[:]
    st, obj, bound, resp, _ = solve(m, dtime=a.dtime, workers=a.workers)
    ms = resp.solution[names["makespan"]] if st in ("OPTIMAL", "FEASIBLE") else None
    print(
        f"fixed-target solve: {st}, makespan {ms}, objective {obj}, widened {widened} domains, "
        f"{resp.deterministic_time:.1f} dtime, {resp.wall_time:.1f}s"
    )
    return 0 if st in ("OPTIMAL", "FEASIBLE") else 1


if __name__ == "__main__":
    sys.exit(main())
