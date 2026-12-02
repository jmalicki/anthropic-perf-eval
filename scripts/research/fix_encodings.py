"""Copy of an exported model with SelectChoice literals (and optionally shift literals) FIXED to the
model's own hint, times left free. Tests whether search over times alone improves once the encoding
is given (docs/research/cpsat-search-diagnosis.md, "encoding plateau").

Usage: fix_encodings.py MODEL.pb OUT.pb [--shifts]
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from cpsat_proto_ops import index_ops, load_model, save_model, select_fma_literals, set_domain  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("model")
ap.add_argument("out")
ap.add_argument("--shifts", action="store_true", help="also fix the VALU-shift literals")
a = ap.parse_args()
m = load_model(a.model)
hint = dict(zip(m.solution_hint.vars, m.solution_hint.values))
n = 0
for idx, lit in select_fma_literals(m).items():
    v = lit if lit >= 0 else -lit - 1
    if v in hint:
        set_domain(m, v, hint[v], hint[v])
        n += 1
ns = 0
if a.shifts:
    ops, _ = index_ops(m)
    for ov in ops.values():
        if ov.shift is not None and ov.shift in hint:
            set_domain(m, ov.shift, hint[ov.shift], hint[ov.shift])
            ns += 1
save_model(m, a.out)
print(f"fixed {n} SelectChoice literals and {ns} shift literals to the hint; wrote {a.out}")
