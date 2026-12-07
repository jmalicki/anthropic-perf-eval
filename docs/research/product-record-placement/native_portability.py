"""Check signed-product provider admission against an ordinary graded compiler plan."""

import argparse
from copy import deepcopy
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from kernel_build_args import args_to_build_kwargs, build_kernel_with_args
from scheduler_rs import build_tick_tock_kernel_ssa
from scripts.emission_record_choices import discover, verify
from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.signed_d5_handoff import carry_exclusion
from solver.count_bounds.record_layouts import _visited_accesses
from solver.count_bounds.record_region import place_signed_product_records
from solver.count_bounds.replay import simulate_samples
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, default=Path("docs/studies/stage1-graded-883-plan.json"))
    plan_path = parser.parse_args().plan
    plan = json.loads(plan_path.read_bytes())
    forms = {f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])}
    options = plan["build_options"] | dict(forest_height=10, batch_size=256, rounds=16, address_forms=forms)
    rows = expand_plan(plan, 16, 32, 10)
    regions = place_signed_product_records(8, 3, 3, 256)
    parents = [regions.parent(i) for i in range(8)]
    children = [regions.child(i, hi, lo) for i in range(8) for hi in (0, 1) for lo in (0, 1)]
    packs = {a // 8 for p in (*parents, *children) for a in range(p, p + 3)}
    members = {"pitch": regions.pitch, "strides": list(regions.parent_steps)}
    first, second, third = deepcopy(options["packet_records"])
    first.update(offset=regions.origin, signed_product=members)
    second.update(
        offset=0,
        bilinear={
            "strides": list(regions.child_steps),
            "source_offset": regions.origin,
            "source_stride": 3,
            "source_signed_product": members,
        },
    )
    signed = [first, second, third]

    def issue_counts(tape):
        return dict(Counter(e for b in tape for e in b for _ in b[e]))

    with TemporaryDirectory(prefix="ape-portability-883-") as d:
        out = Path(d) / "schedule.json"
        base, stats = build_kernel_with_args(
            **options, emission_plan=rows, output_json=str(out), use_git_sha=False, verbose=False
        )
        if instruction_digest(base) != plan["incumbent"]["instr_sha256"]:
            raise ValueError("ordinary baseline does not reproduce the recorded instruction digest")
        source = json.loads(out.read_text())
        proof = check(base, source)
        if not proof.ok:
            raise ValueError(proof.findings[0].message)
        replay = simulate_samples(dict(instrs=base, forest_height=10, batch_size=256, rounds=16, values_only=True))
        report = {
            "plan_sha256": sha256(plan_path.read_bytes()).hexdigest(),
            "compiled_original": {
                "cycles": replay["cycles"],
                "issues": issue_counts(base),
                "digest": instruction_digest(base),
                "target_digest": plan["incumbent"]["instr_sha256"],
                "samples": replay["samples"],
                "ordinary_complete_visits": sorted(_visited_accesses(source)),
            },
        }
        generic = {}
        try:
            new_problem, recipes, scope = discover(source, rows=rows, options=options)
            generic.update(status="offered", names=list(recipes), scope=scope)
            relative = recipes.get("relative/reindexed")
            if relative:
                updated = options | relative.get("overrides", {}) | {"packet_records": relative["packet_records"]}
                candidate_tape, _ = build_kernel_with_args(
                    **updated, emission_plan=rows, output_json=str(out), use_git_sha=False, verbose=False
                )
                control = verify(
                    out,
                    source,
                    relative["packet_records"],
                    candidate_tape,
                    SimpleNamespace(forest_height=10, n_groups=32, rounds=16),
                    updated,
                )
                generic["native_linear_reindexed"] = {
                    "cycles": control["cycles"],
                    "issues": issue_counts(candidate_tape),
                    "digest": instruction_digest(candidate_tape),
                    "samples": control["samples"],
                }
        except ValueError as e:
            generic.update(status="rejected", reason=str(e))
        report["normal_provider_discovery"] = generic
        constraints = []
        for label, trial in (
            ("signed with original settings", {"packet_records": signed}),
            (
                "signed after removing only affected carries and old D3 address forms",
                {
                    "packet_records": signed,
                    "address_forms": None,
                    "packet_address_reuse_prefix": [
                        c if i not in (5, 7) else 0 for i, c in enumerate(options["packet_address_reuse_prefix"])
                    ],
                    "packet_address_full_bias_sites": [],
                },
            ),
            (
                "signed with carry options disabled and D7 at original offset",
                {
                    "packet_records": signed,
                    "address_forms": None,
                    "deep_pointer_mode": "off",
                    "deep_pointer_prefix": None,
                    "packet_address_reuse_prefix": None,
                    "packet_address_full_bias_sites": [],
                },
            ),
            (
                "signed with carry options disabled and D7 moved after signed STORE packs",
                {
                    "packet_records": [first, second, third | {"offset": 8 * (1 + max(packs))}],
                    "address_forms": None,
                    "deep_pointer_mode": "off",
                    "deep_pointer_prefix": None,
                    "packet_address_reuse_prefix": None,
                    "packet_address_full_bias_sites": [],
                },
            ),
        ):
            try:
                kwargs = args_to_build_kwargs(
                    **(options | trial), emission_plan=rows, output_json=str(out), use_git_sha=False
                )
                build_tick_tock_kernel_ssa(**(kwargs | {"emit_only": True, "verbose": False}))
            except (ValueError, RuntimeError) as e:
                constraints.append({"arm": label, "rejected": str(e)})
            else:
                candidate = json.loads(out.read_text())
                constraints.append(
                    {"arm": label, "accepted_issues": dict(Counter(o["engine"] for o in candidate["ssa_ops"]))}
                )
        report["candidate_admission"] = constraints
        report["geometry"] = {
            "signed_parent_start": parents,
            "signed_child_start": children,
            "signed_store_words": 8 * len(packs),
            "full_signed_read_extent": regions.extent,
            "d7_store_full_words": 3 * 128,
            "shared_index_and_values_capacity": 512,
            "overlapping_d7_source_words": [w for w in range(120, 504) if w // 8 in packs],
        }
        report["unchanged_affine_d7_rebase_from_signed_d5"] = carry_exclusion(3)
    print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    main()
