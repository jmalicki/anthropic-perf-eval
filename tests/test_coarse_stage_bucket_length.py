"""Stage C (scripts/research/coarse_stage.py): the makespan is not floored at the last bucket.

The bucket length used to be stated as `len_k <= M - B*k` with `len_k >= 0`, which forces
`M >= B*(K-1)` for every bucket of the horizon, so no coarse plan could be more than B-1 cycles
shorter than the reference schedule. Here two independent 5-op chains, spread by the reference
over 40 cycles, fit in 5 cycles; the coarse optimum must find that.

OR-Tools runs in a subprocess: pip OR-Tools and the scheduler_rs extension must not share a
process (scripts/research/cpsat_proto_ops.py).
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

RESEARCH = Path(__file__).resolve().parents[1] / "scripts" / "research"

SNIPPET = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
import coarse_stage as cs
from ortools.sat.python import cp_model

ops, vregs = [], []
for g in range(2):
    for j in range(5):
        i = len(ops)
        ops.append(dict(id=i, engine="valu", opcode="^", dest=f"v{i}", srcs=[{"VReg": {"id": i - 1}}] if j else [],
                        dep_ids=[i - 1] if j else [], source_info=dict(group=g, round=0), cycle=8 * j + g))
        vregs.append(dict(id=i, size_words=8))
inst = cs.Instance(dict(ssa_ops=ops, vregs=vregs), None)
ref = [op["cycle"] for op in ops]
horizon = max(ref) + 1
m, v = cs.build_coarse(inst, 8, horizon, ref, radius=10, scratch=False)
s = cp_model.CpSolver()
s.parameters.num_workers = 1
s.parameters.max_deterministic_time = 5
st = s.solve(m)
print(json.dumps(dict(status=s.status_name(st), makespan=s.value(v["M"]), horizon=horizon)))
"""


@pytest.mark.deep
def test_coarse_makespan_can_drop_below_the_last_bucket():
    out = subprocess.run(
        [sys.executable, "-c", SNIPPET, str(RESEARCH)], capture_output=True, text=True, check=True
    ).stdout
    r = json.loads(out.strip().splitlines()[-1])
    assert r["status"] == "OPTIMAL"
    assert r["horizon"] == 34
    # Each chain is 5 unit-latency ops: the coarse critical-path row gives 5, the bug gave >= 32.
    assert r["makespan"] == 5
