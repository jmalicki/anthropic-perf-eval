"""Compare exact and optimistic prefix service by root propagation at H882."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path

from cpsat_lab import compare_models

from census import NATIVE
from compact_service import make_compact
from endpoint import read_model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("exact_service", type=Path)
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument("--form", choices=("earliest", "first-write", "direct"), default="earliest")
    args = parser.parse_args()
    receipt = json.loads((NATIVE / "prefix-service-receipt.json").read_text())
    exact = read_model(args.exact_service)
    compact, stats = make_compact(read_model(args.source), exact, receipt, form=args.form)
    print(json.dumps({"construction": stats}), flush=True)
    projected = [
        "makespan",
        "prefix_core_work_3",
        "arithmetic_drain_credit_882",
        r"^c\d+$",
        r"^shift_\d+$",
        r"^select_choice_\d+$",
    ]
    if args.form == "direct":
        (prefix,) = (v for v in compact.variables if v.name == "direct_prefix_core_work_14")
        prefix.name = "prefix_core_work_14"
        projected.insert(3, "prefix_core_work_14")
    result = compare_models(
        exact,
        compact,
        project=projected,
        upper={"makespan": stats["horizon"]},
        deterministic_budget=args.budget,
        stage="root",
        retain_domains=True,
    )
    totals = {}
    for arm, domains in (result.domains or {}).items():
        totals[arm] = {
            "domains_sha256": sha256(json.dumps(domains["reported_domains"], sort_keys=True).encode()).hexdigest(),
            "named_domains": {
                name: domains["reported_domains"].get(name, {})
                for name in projected[: 4 if args.form == "direct" else 3]
            },
        }
    print(json.dumps({"root": result.report, "domain_totals": totals}), flush=True)


if __name__ == "__main__":
    main()
