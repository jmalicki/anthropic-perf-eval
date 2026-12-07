"""Transfer the forced calendar by matching the repaired open template edges."""

import argparse
import json
from pathlib import Path
import re

from map_mux import match, source
from transfer import hint_coordinates
from scripts.research.cpsat_proto_ops import index_ops, load_model, solve, domain_contains
from scripts.research.cpsat_schedule_crossover import verify_assignment


def map_repaired(forced_model, legacy_model, repaired_model, fs, os, forced_solution, groups):
    _, sites = match(fs, os)
    old, _ = index_ops(legacy_model)
    hint, rows, _, extra, menus = hint_coordinates(forced_model, legacy_model, fs, os, forced_solution)
    current, nn = index_ops(repaired_model)
    assert set(current) == set(range(len(os) + 32))
    source_positions = {op["id"]: i for i, op in enumerate(os)}
    var_to_def = {int(op["dest"][1:-2]): i for i, op in enumerate(os) if op["dest"] is not None}
    raw = {}
    for row in repaired_model.constraints:
        hit = re.fullmatch(r"(?:prec_raw_|consumer_after_completion_)(\d+)_(\d+)", row.name)
        if hit is not None:
            i, j = map(int, hit.groups())
            raw[i, j] = row
    template = {}
    result = {}
    for g, inline_id, fma_id in groups:
        inline = source_positions[inline_id]
        assert inline in sites and os[inline]["source_info"]["group"] == g
        # Every template is appended in the logged group order.
        assert fma_id - groups[0][2] == g
        target = len(os) + g
        (delta,) = os[inline]["fma_only_deps"]
        expected = {var_to_def[os[inline]["srcs"][k]["VReg"]["id"]] for k in (0, 2)} | {source_positions[delta]}
        have = {j for i, j in raw if i == target}
        assert have == expected, (g, have, expected)
        select = nn[f"alt_{g}_1"]
        assert all(select in raw[target, i].enforcement_literal for i in have)
        readers = [i for i, op in enumerate(os) if inline_id in op["dep_ids"]]
        assert readers and all((i, target) in raw and select in raw[i, target].enforcement_literal for i in readers)
        template[inline] = target
        result[nn[f"alt_{g}_0"]] = 0
        result[select] = 1
    assert set(template) == sites.keys()
    dropped_selectors = {f"select_choice_{i}" for i in template}
    changed_clocks = {old[i].c: current[j].c for i, j in template.items()}
    for index, tick in hint.items():
        old_name = legacy_model.variables[index].name
        if index in changed_clocks:
            result[changed_clocks[index]] = tick
        elif old_name not in dropped_selectors:
            result[nn[old_name]] = tick
    absent = [i for i in extra if f"alt_present_{i}" in nn]
    assert len(absent) == 40, absent
    for i in absent:
        result[nn[f"alt_present_{i}"]] = 0
    assert all(domain_contains(repaired_model, k, v) for k, v in result.items())
    return result, {
        "repairs": len(groups),
        "absent": len(absent),
        "primary": len(result),
        "known_raw_rows": rows,
        "menu": menus,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for field in ("forced", "legacy", "repaired", "assignment", "output"):
        cli.add_argument(field, type=Path)
    args = cli.parse_args()
    f, l, o = (load_model(str(root / "model.pb")) for root in (args.forced, args.legacy, args.repaired))
    texts = (args.repaired / "build.log").read_text()
    found = [tuple(map(int, m)) for m in re.findall(r"parallel mux group (\d+) inline (\d+) FMA (\d+)", texts)]
    assert len(found) == 32 and [g for g, _, _ in found] == list(range(32))
    values = json.loads(args.assignment.read_bytes())
    verify_assignment(f, values)
    hint, metadata = map_repaired(f, l, o, source(args.forced), source(args.legacy), values, found)
    print(json.dumps(metadata), flush=True)
    o.ClearField("solution_hint")
    for idx, val in sorted(hint.items()):
        o.solution_hint.vars.append(idx)
        o.solution_hint.values.append(val)
    status, cycles, bound, response, _ = solve(
        o,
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
    if status in ("OPTIMAL", "FEASIBLE"):
        values = list(response.solution)
        verify_assignment(load_model(str(args.repaired / "model.pb")), values)
        args.output.write_text(json.dumps(values, separators=(",", ":")))
    print(
        json.dumps(
            dict(
                status=status,
                cycles=cycles,
                bound=bound,
                dt=response.deterministic_time,
                branches=response.num_branches,
            )
        )
    )


if __name__ == "__main__":
    main()
