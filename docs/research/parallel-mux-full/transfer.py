"""Transfer and independently check a banked forced calendar in the unchanged open model."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re

from map_mux import match, source
from scripts.research.cpsat_proto_ops import (
    index_ops,
    lit_value,
    load_model,
    select_fma_literals,
    solve,
    domain_contains,
)
from scripts.research.cpsat_schedule_crossover import verify_assignment


def check_index(model, ssa, indices):
    assert set(indices) == set(range(len(ssa)))
    raw = re.compile(r"prec_raw_(\d+)_(\d+)")
    matched = 0
    for row in model.constraints:
        m = raw.fullmatch(row.name)
        if m is not None:
            target, defining = map(int, m.groups())
            assert ssa[defining]["id"] in ssa[target]["dep_ids"], (target, defining)
            matched += 1
    assert matched
    return matched


def hint_coordinates(fmodel, omodel, fs, os, forced_solution):
    f, fn = index_ops(fmodel)
    o, on = index_ops(omodel)
    rows = [check_index(fmodel, fs, f), check_index(omodel, os, o)]
    common, sites = match(fs, os)
    assert len(sites) == 32 and len(common) + len(sites) == len(f)
    delta_ops = {op["id"]: op for op in os}
    for oi, fi in sites.items():
        op, forced = os[oi], fs[fi]
        (delta,) = (delta_ops[i] for i in op["fma_only_deps"])
        assert op["select_fma_slot_offset"] == 0 and op["select_fma_vector_ops"] == 1
        reg = int(delta["dest"][1:-2])
        assert forced["srcs"] == [op["srcs"][0], {"VReg": {"id": reg, "width": "vector"}}, op["srcs"][2]]
    hint = {on["makespan"]: forced_solution[fn["makespan"]]}
    assert hint[on["makespan"]] == 887
    flo, olo = select_fma_literals(fmodel), select_fma_literals(omodel)
    constant_menu = Counter()
    forced_to_open = {fi: oi for oi, fi in (common | sites).items()}

    def enc_rows(model):
        return {row.name: row for row in model.constraints if row.name.startswith("const_choice_prec_")}

    old_rows, new_rows = enc_rows(fmodel), enc_rows(omodel)

    def aliased_name(name):
        clock = re.fullmatch(r"(c|completion_c)(\d+)", name)
        assert clock, name
        return clock[1] + str(forced_to_open[int(clock[2])])

    def encoding_key(model, table, index, encoding, mapped):
        out = []
        for arm in ("left", "right"):
            name = f"const_choice_prec_{index}_k_{encoding - 2}_{arm}"
            row = table.get(name)
            if row is None:
                return None
            variables = [model.variables[j].name for j in row.linear.vars]
            if mapped:
                variables = list(map(aliased_name, variables))
            out.append((tuple(sorted(zip(variables, row.linear.coeffs, strict=True))), tuple(row.linear.domain)))
        return tuple(out)

    def choose(lit, value):
        hint[lit if lit >= 0 else -lit - 1] = value if lit >= 0 else 1 - value

    for oi, fi in (common | sites).items():
        a, b = o[oi], f[fi]
        hint[a.c] = forced_solution[b.c]
        assert (a.shift is None) == (b.shift is None) and len(a.lanes) == len(b.lanes)
        for x, y in zip(a.primary(), b.primary(), strict=True):
            hint[x] = forced_solution[y]
        if oi in sites:
            choose(olo[oi], 1)
        elif oi in olo or fi in flo:
            choose(olo[oi], lit_value(flo[fi], forced_solution))
        if fs[fi]["opcode"] != "const_choice":
            continue
        expr = re.compile(f"const_choice_enc_{fi}_(\\d+)")
        old = {int(m[1]): j for name, j in fn.items() if (m := expr.fullmatch(name))}
        expr = re.compile(f"const_choice_enc_{oi}_(\\d+)")
        new = {int(m[1]): j for name, j in on.items() if (m := expr.fullmatch(name))}
        if old:
            (selected,) = [k for k, v in old.items() if forced_solution[v]]
            assert 0 in new and 1 in new
            constant_menu["alu" if selected >= 2 else str(selected)] += 1
            if selected >= 2:
                supplier = encoding_key(fmodel, old_rows, fi, selected, True)
                compatible = [
                    k
                    for k in new
                    if k >= 2 and supplier is not None and encoding_key(omodel, new_rows, oi, k, False) == supplier
                ]
                assert compatible, (fi, oi, selected)
                if selected not in compatible:
                    selected = compatible[0]
            for k, v in new.items():
                hint[v] = int(k == selected)
        else:
            hint[on[f"const_choice_{oi}"]] = forced_solution[fn[f"const_choice_{fi}"]]
    extra = sorted(set(o) - common.keys() - sites.keys())
    return hint, rows, sites, extra, constant_menu


def audit_legacy_ownership(model, source_rows, sites, extra):
    """Bind every consumer of the compulsory upper arm in the legacy model."""
    extra = set(extra)
    ids = {source_rows[i]["id"] for i in extra}
    literals = {f"c{i}" for i in extra if source_rows[i]["opcode"] == "const_choice"}
    for i, op in enumerate(source_rows):
        uses = set(op.get("dep_ids", ())) | set(op.get("fma_only_deps", ()))
        if i not in extra and uses & ids:
            assert i in sites and uses & ids <= set(op["vselect_only_deps"])
    for row in model.constraints:
        if row.name.startswith("prec_mem_"):
            assert extra.isdisjoint(map(int, row.name.split("_")[-2:]))
        if row.name.startswith("const_choice_prec_"):
            assert literals.isdisjoint(model.variables[i].name for i in row.linear.vars)
    ops, _ = index_ops(model)
    upper_clock = {ops[i].c for i in extra if source_rows[i]["opcode"] == "vselect"}
    flow = next(row.cumulative for row in model.constraints if row.name == "cumul_flow")
    mandatory = Counter()
    for interval in flow.intervals:
        row = model.constraints[interval]
        if not row.enforcement_literal and len(row.interval.start.vars) == 1:
            mandatory[row.interval.start.vars[0]] += 1
    assert len(upper_clock) == 32 and all(mandatory[clock] == 1 for clock in upper_clock)
    return sorted(Counter(source_rows[i]["opcode"] for i in extra).items())


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for name in ("forced", "opened", "assignment", "out"):
        ap.add_argument(name, type=Path)
    args = ap.parse_args()
    fm, om = (load_model(str(directory / "model.pb")) for directory in (args.forced, args.opened))
    values = json.loads(args.assignment.read_bytes())
    verify_assignment(fm, values)
    fs, os = source(args.forced), source(args.opened)
    hint, rows, sites, extra, menu = hint_coordinates(fm, om, fs, os, values)
    print(
        json.dumps(
            {
                "mapped_raw_rows": rows,
                "hinted": len(hint),
                "literal_choices": dict(menu),
                "extra_issues": len(extra),
                "matched_groups": {i: os[i]["source_info"]["group"] for i in sites},
                "outside_domain": [[om.variables[i].name, k] for i, k in hint.items() if not domain_contains(om, i, k)],
                "legacy_upper_owners": audit_legacy_ownership(om, os, sites, extra),
            }
        ),
        flush=True,
    )
    om.ClearField("solution_hint")
    for i, k in sorted(hint.items()):
        om.solution_hint.vars.append(i)
        om.solution_hint.values.append(k)
    status, objective, bound, response, _ = solve(
        om,
        dtime=1,
        log=True,
        params={
            "fix_variables_to_their_hinted_value": True,
            "random_seed": 0,
            "randomize_search": True,
            "cp_model_probing_level": 2,
            "absolute_gap_limit": 0,
        },
    )
    if status in ("FEASIBLE", "OPTIMAL"):
        v = list(response.solution)
        original = load_model(str(args.opened / "model.pb"))
        verify_assignment(original, v)
        args.out.write_text(json.dumps(v, separators=(",", ":")))
        os = source(args.opened)
        selected = {
            op["source_info"]["group"]: lit_value(lit, v)
            for i, lit in select_fma_literals(original).items()
            if (op := os[i])["opcode"] == "select_choice"
            and op["source_info"]
            and op["source_info"]["round"] == 8
            and op.get("fma_only_deps")
        }
    else:
        selected = {}
    print(
        json.dumps(
            {
                "experiment": "complete",
                "status": status,
                "objective": objective,
                "bound": bound,
                "selected": selected,
                "deterministic": response.deterministic_time,
                "branches": response.num_branches,
            }
        )
    )


if __name__ == "__main__":
    main()
