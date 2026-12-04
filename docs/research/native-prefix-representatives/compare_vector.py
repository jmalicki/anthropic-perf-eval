"""Compare exact vector-service encodings over the unrestricted native objective."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from cpsat_lab import compare_proof_effort

from census import NATIVE
from compact_service import make_compact
from endpoint import read_model, require
from optimizer import linear, new_var
from scripts.research.cpsat_schedule_crossover import verify_assignment
from vector_service import build as build_vector


def models(raw, wire):
    exact, certificate = build_vector(raw, wire)
    receipt = json.loads((NATIVE / "prefix-service-receipt.json").read_text())
    ports = {}
    direct, construction = make_compact(raw, wire, receipt, form="direct", ports=ports)
    old = exact.constraints[-1]
    old_count = exact.constraints[-2]
    (prefix,) = (i for i, var in enumerate(exact.variables) if var.name == "prefix_core_valu_14")
    require(
        old.name == "vector_startup_shift_and_store_credit"
        and old_count.name == "count_core_startup_valu"
        and list(old.linear.vars).count(prefix) == 1,
        "unexpected vector certificate shape",
    )
    # Exact and direct counters sum the same interval presences. Additionally
    # verify that their event keys and issue multiplicities coincide on VALU.
    old_terms = {
        exact.variables[i].name: -k
        for i, k in zip(old_count.linear.vars, old_count.linear.coeffs, strict=True)
        if i != prefix
    }
    new_terms = {}
    for i, mult in ports["cumul_valu"]:
        body = direct.variables[i].name.removeprefix("direct_prefix_issue_").removesuffix("_lt_14")
        clock, guard = body.split("_")
        name = f"prefix_clock_{clock}_lt_14" if guard == "None" else f"prefix_issue_{clock}_guard_{guard}_lt_14"
        new_terms[name] = mult
    require(
        old_terms == new_terms
        and len(old_terms) + 1 == len(old_count.linear.vars)
        and len(new_terms) == len(ports["cumul_valu"]),
        "direct VALU counts differ from the original vector proof",
    )
    total = sum(new_terms.values())
    hint = dict(zip(direct.solution_hint.vars, direct.solution_hint.values, strict=True))
    (original_prefix_domain,) = (v.domain for i, v in enumerate(exact.variables) if i == prefix)
    require(list(original_prefix_domain) == [0, total], "prefix domains differ")
    hinted = sum(hint[i] * k for i, k in ports["cumul_valu"])
    count = new_var(direct, "prefix_core_valu_14", 0, total, hinted)
    linear(direct, old_count.name, [(count, 1), *((i, -k) for i, k in ports["cumul_valu"])], 0, 0)
    require(
        all(
            i == prefix or i < len(direct.variables) and exact.variables[i] == direct.variables[i]
            for i in old.linear.vars
        )
        and all(exact.variables[max(lit, ~lit)] == direct.variables[max(lit, ~lit)] for lit in old.enforcement_literal),
        "nonprefix vector cut variables differ",
    )
    last = direct.constraints.add()
    last.CopyFrom(old)
    last.linear.vars[list(last.linear.vars).index(prefix)] = count
    for model in (exact, direct):
        hints = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
        verify_assignment(
            model,
            [hints.get(i, v.domain[0] if v.domain[0] == v.domain[-1] else None) for i, v in enumerate(model.variables)],
        )
    return (
        exact,
        direct,
        {
            "original_source_sha256": sha256(raw).hexdigest(),
            "exact_service_sha256": sha256(wire).hexdigest(),
            "vector_certificate": certificate,
            "direct_construction": construction,
            "verified_vector_event_keys": len(new_terms),
            "hint_early_valu": hinted,
            "both_hints_verified": True,
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("exact_service", type=Path)
    parser.add_argument("--budget", type=float, default=16)
    parser.add_argument("--construct-only", action="store_true")
    args = parser.parse_args()
    baseline, candidate, receipt = models(read_model(args.source), read_model(args.exact_service))
    print(json.dumps({"construction": receipt}), flush=True)
    if not args.construct_only:
        print(
            json.dumps(
                {
                    "paired_unrestricted": compare_proof_effort(
                        baseline, candidate, deterministic_budget=args.budget, random_seed=0
                    )
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
