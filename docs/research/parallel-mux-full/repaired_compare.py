"""Run equally budgeted cold and hinted searches on one repaired native model."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from scripts.research.cpsat_proto_ops import index_ops, load_model, solve
from scripts.research.cpsat_schedule_crossover import verify_assignment


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path)
    ap.add_argument("witness", type=Path)
    ap.add_argument("output", type=Path)
    args = ap.parse_args()
    values = json.loads(args.witness.read_bytes())
    model = load_model(str(args.source))
    verify_assignment(model, values)
    baseline_sha = sha256(args.source.read_bytes()).hexdigest()
    args.output.mkdir()
    _, names = index_ops(model)
    for mode in ("cold", "warm"):
        model = load_model(str(args.source))
        if mode == "warm":
            model.ClearField("solution_hint")
            model.solution_hint.vars.extend(range(len(values)))
            model.solution_hint.values.extend(values)
        status, cycles, bound, response, _ = solve(
            model,
            dtime=2,
            wall=7200,
            log=True,
            params={"random_seed": 0, "randomize_search": True, "cp_model_probing_level": 2, "absolute_gap_limit": 0},
        )
        if status in ("OPTIMAL", "FEASIBLE"):
            full = list(response.solution)
            verify_assignment(model, full)
            sites = [full[names[f"alt_{i}_1"]] for i in range(32)]
            for i in range(32):
                assert sites[i] + full[names[f"alt_{i}_0"]] == 1
            (args.output / f"{mode}.solution.json").write_text(json.dumps(full, separators=(",", ":")))
        else:
            sites = None
        row = {
            "mode": mode,
            "status": status,
            "cycles": cycles,
            "bound": bound,
            "dt": response.deterministic_time,
            "branches": response.num_branches,
            "model_sha256": baseline_sha,
            "fma_groups": [i for i, fma in enumerate(sites) if fma] if sites is not None else None,
        }
        (args.output / f"{mode}.receipt.json").write_text(json.dumps(row, indent=2) + "\n")
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
