"""Count encoding decisions that differ between a model's hint and a solution.

SelectChoice (vselect on flow vs multiply_add on the vector ALU) and VALU shift (vector op vs 8
scalar-ALU lanes). Usage: count_flips.py MODEL.pb [SOLUTION.json]  (no solution: hint totals only)
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from cpsat_proto_ops import index_ops, lit_value, load_model, select_fma_literals  # noqa: E402

m = load_model(sys.argv[1])
ops, names = index_ops(m)
hint = dict(zip(m.solution_hint.vars, m.solution_hint.values))
full_hint = [hint.get(i, 0) for i in range(len(m.variables))]
sel = select_fma_literals(m)
sh = {i: ov.shift for i, ov in ops.items() if ov.shift is not None}
print(f"{len(sel)} SelectChoice literals, {len(sh)} shiftable ops")
hf = sum(lit_value(l, full_hint) for l in sel.values())
hs = sum(full_hint[v] for v in sh.values())
print(f"hint: makespan {hint.get(names['makespan'])}, {hf} selects on multiply_add, {hs} ops shifted")
if len(sys.argv) > 2:
    sol = json.load(open(sys.argv[2]))
    sf = sum(lit_value(l, sol) for l in sel.values())
    ss = sum(sol[v] for v in sh.values())
    fl = sum(1 for l in sel.values() if lit_value(l, sol) != lit_value(l, full_hint))
    fs = sum(1 for v in sh.values() if sol[v] != full_hint[v])
    print(
        f"solution: makespan {sol[names['makespan']]}, {sf} selects on multiply_add ({fl} flipped), "
        f"{ss} shifted ({fs} flipped)"
    )
