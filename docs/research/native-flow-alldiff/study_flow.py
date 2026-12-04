"""Measure matched native FLOW formulations under deterministic budgets."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model, validate_budget
from scripts.research.flow_all_different import rewrite_flow

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native-proof-strength"))
from endpoint import read_model  # noqa: E402


def root_domains(source, tightened):
    resource = next(row.cumulative for row in source.constraints if row.name == "cumul_flow")
    clocks = sorted({i for interval in resource.intervals for i in source.constraints[interval].interval.start.vars})
    domains = [(i, list(tightened[i].domain)) for i in clocks]
    return {
        "original_flow_clocks": len(clocks),
        "original_flow_domain_values": sum(
            hi - lo + 1 for _, domain in domains for lo, hi in zip(domain[::2], domain[1::2], strict=True)
        ),
        "original_flow_fixed_clocks": sum(len(domain) == 2 and domain[0] == domain[1] for _, domain in domains),
        "original_flow_domains_sha256": sha256(json.dumps(domains, separators=(",", ":")).encode()).hexdigest(),
    }


def experiment(source, data, seeds, budget, root):
    for arm in ("original", "add", "replace"):
        proto, transform = (source, {}) if arm == "original" else rewrite_flow(source, replace=arm == "replace")
        data_digest = sha256(proto.SerializeToString(deterministic=True)).hexdigest()
        model = load_model(proto)
        for seed in seeds:
            solver = cp_model.CpSolver()
            params = solver.parameters
            params.num_workers = 1
            params.random_seed = seed
            params.randomize_search = True
            params.max_deterministic_time = budget
            params.absolute_gap_limit = 0
            params.relative_gap_limit = 0
            if root:
                params.stop_after_root_propagation = True
                params.keep_all_feasible_solutions_in_presolve = True
                params.fill_tightened_domains_in_response = True
            bounds = []
            solver.best_bound_callback = bounds.append
            status = solver.solve(model)
            result = solver.response_proto
            if status == cp_model.MODEL_INVALID:
                raise ValueError(result.solution_info)
            feasible = status in (cp_model.FEASIBLE, cp_model.OPTIMAL)
            tightened = result.tightened_variables
            root_makespan_domain = root_flow_domains = None
            if root and len(tightened) == len(proto.variables):
                if len(proto.objective.vars) == 1:
                    root_makespan_domain = list(tightened[proto.objective.vars[0]].domain)
                root_flow_domains = root_domains(source, tightened)
            yield {
                "source_sha256": sha256(data).hexdigest(),
                "model_sha256": data_digest,
                "ortools": ortools.__version__,
                "arm": arm,
                "transform": transform,
                "seed": seed,
                "root_only": root,
                "deterministic_budget": budget,
                "deterministic_time": result.deterministic_time,
                "status": solver.status_name(status),
                "bound": result.best_objective_bound if feasible else bounds[-1] if bounds else None,
                "objective": result.objective_value if feasible else None,
                "root_makespan_domain": root_makespan_domain,
                "root_flow_domains": root_flow_domains,
                "branches": result.num_branches,
                "conflicts": result.num_conflicts,
                "integer_propagations": result.num_integer_propagations,
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--seeds", type=int, nargs="+", default=[0])
    parser.add_argument("--budget", type=float, default=3)
    parser.add_argument("--root", action="store_true")
    args = parser.parse_args()
    validate_budget(args.budget)
    raw = read_model(args.source)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    for row in experiment(source, raw, args.seeds, args.budget, args.root):
        print(json.dumps(row, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
