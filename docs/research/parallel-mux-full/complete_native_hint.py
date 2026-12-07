"""Test whether the repaired model's native cold hint extends unchanged."""

from pathlib import Path
import json
import sys

from scripts.research.cpsat_proto_ops import load_model, solve
from scripts.research.cpsat_schedule_crossover import verify_assignment

path = Path(sys.argv[1])
m = load_model(str(path))
hinted = set(m.solution_hint.vars)
missing = {
    i: v.name
    for i, v in enumerate(m.variables)
    if i not in hinted and not (len(v.domain) == 2 and v.domain[0] == v.domain[1])
}
print("missing:", missing, flush=True)
status, cycles, bound, resp, _ = solve(
    m,
    dtime=1,
    log=True,
    params=dict(
        fix_variables_to_their_hinted_value=True,
        random_seed=0,
        randomize_search=True,
        cp_model_probing_level=2,
        absolute_gap_limit=0,
    ),
)
if status in ("OPTIMAL", "FEASIBLE"):
    full = list(resp.solution)
    verify_assignment(m, full)
    Path(sys.argv[2]).write_text(json.dumps(full, separators=(",", ":")))
    members = {name: full[idx] for idx, name in missing.items()}
else:
    members = None
print(
    json.dumps(dict(status=status, cycles=cycles, bound=bound, dt=resp.deterministic_time, missing_assignments=members))
)
