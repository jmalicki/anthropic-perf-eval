"""Stage C (scripts/research/coarse_stage.py): ALU-derived constants are an allowed encoding.

A ConstChoice runs as a load, a flow add_imm, or (N-way ConstChoice, `AluDerive`) one scalar
ALU op. The coarse model only offered load and flow, so a valid schedule that derives constants
on the ALU could be infeasible in it: at 4 rounds / batch 64 a CP-SAT solution with 17
constants and 8 loads in its first 8-cycle bucket (load 16 + flow 8 = 24 slots) was rejected.
Here 20 constants and 16 loads share one bucket; embedded with `fix_ref`, the plan must be
feasible.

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
for j in range(36):
    const = j < 20
    ops.append(dict(id=j, engine="load", opcode="const_choice" if const else "load", dest=f"v{j}", srcs=[],
                    dep_ids=[], source_info=dict(group=0, round=0), cycle=j % 8))
    vregs.append(dict(id=j, size_words=1))
inst = cs.Instance(dict(ssa_ops=ops, vregs=vregs), None)
ref = [op["cycle"] for op in ops]
m, v = cs.build_coarse(inst, 8, max(ref) + 1, ref, radius=0, fix_ref=True, scratch=False)
s = cp_model.CpSolver()
s.parameters.num_workers = 1
s.parameters.max_deterministic_time = 5
print(json.dumps(dict(status=s.status_name(s.solve(m)))))
"""


@pytest.mark.deep
def test_constants_may_be_derived_on_the_alu():
    out = subprocess.run(
        [sys.executable, "-c", SNIPPET, str(RESEARCH)], capture_output=True, text=True, check=True
    ).stdout
    # 20 constants + 16 loads > 16 load + 8 flow slots: only the ALU share makes it fit.
    assert json.loads(out.strip().splitlines()[-1])["status"] == "OPTIMAL"
