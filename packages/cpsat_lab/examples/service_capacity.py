"""Compare two formulations of a small service assignment problem."""

import argparse
from pathlib import Path

from ortools.sat.python import cp_model

from cpsat_lab import compare_models

JOBS = 4
TEAMS = 2
JOB_HOURS = 2
SHIFT_HOURS = 3


def build(*, expose_capacity: bool) -> cp_model.CpModel:
    model = cp_model.CpModel()
    assigned = [[model.new_bool_var(f"assigned_{job}_{team}") for team in range(TEAMS)] for job in range(JOBS)]
    accepted = [model.new_bool_var(f"accepted_{job}") for job in range(JOBS)]
    for job, choices in enumerate(assigned):
        model.add(sum(choices) == accepted[job])
    for team in range(TEAMS):
        model.add(JOB_HOURS * sum(choices[team] for choices in assigned) <= SHIFT_HOURS)
    served = model.new_int_var(0, JOBS, "served")
    model.add(served == sum(accepted))
    if expose_capacity:
        model.add(served <= TEAMS * (SHIFT_HOURS // JOB_HOURS))
    model.maximize(served)
    return model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path, help="create a new directory with both binary models")
    args = parser.parse_args()
    baseline = build(expose_capacity=False)
    candidate = build(expose_capacity=True)
    if args.export:
        args.export.mkdir()
        for name, model in (("baseline", baseline), ("candidate", candidate)):
            if not model.export_to_file(str(args.export / f"{name}.pb")):
                raise OSError(f"failed to export {name}")
    result = compare_models(baseline, candidate, project=["served", r"accepted_\d+"], retain_domains=True)
    assert result.domains is not None  # retain_domains=True above
    for label in ("baseline", "candidate"):
        print(label, "served", result.domains[label]["reported_domains"]["served"]["served"])
    print("served-domain comparison", result.report["between_arms"]["served"]["relations"])


if __name__ == "__main__":
    main()
