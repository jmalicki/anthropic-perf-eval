"""Check whether the shared-carry bank can apply to full ordinary compiler plans."""

import argparse
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.memory_contract_report import report
from solver.count_bounds.record_region import place_relative_records
from solver.emission_plan import expand_plan
from solver.memory_contract import MemoryContract
from verification.kernel_dataflow import check

RULE = "packet-grandchild-bank"


def options(plan, four):
    opts = deepcopy(plan["build_options"])
    opts.update(
        forest_height=10,
        batch_size=256,
        rounds=16,
        memory_contract="graded",
        address_forms={f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])},
    )
    if four:
        parent, middle, last = opts["packet_records"]
        last.update(offset=0, lease_values=False, tree_resident=119, lookup="anchor")
        middle["anchor"] = dict(field=3, target_depth=7, per_descendant=True, chain_setup_offsets=True)
        parent["lease_values"] = middle["lease_values"] = True
        width = len(middle["fields"]) + 4
        region = place_relative_records(1 << parent["depth"], len(parent["fields"]), width, 2 * opts["batch_size"])
        if region is None:
            raise ValueError("no space for the full ordinary four-field control")
        parent.update(stride=region.stride, offset=region.origin)
        middle.update(
            offset=0,
            bilinear=dict(source_offset=region.origin, source_stride=region.stride, strides=list(region.steps)),
        )
        depths = (middle["depth"], last["depth"])
        for depth in depths:
            opts["packet_address_reuse_prefix"][depth] = 0
        opts["packet_address_full_bias_sites"] = [
            site for site in opts["packet_address_full_bias_sites"] if site[0] not in depths
        ]
    return opts


def run(out, four, force, limit=None, stage="greedy", reload_banks=None, *, address_form=None, address_cse=False):
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_bytes())
    rows = expand_plan(plan, 16, 32, 10)
    opts = options(plan, four)
    # Keep the same configured pass chain. A zero limit is the fixed control.
    opts["transform"].append(RULE)
    if address_cse and "address-cse" not in opts["transform"]:
        opts["transform"].append("address-cse")
    if address_form is not None:
        opts["packet_bank_address_form"] = address_form
    opts["packet_grandchild_bank_limit"] = int(force) if limit is None else limit
    if reload_banks is not None:
        opts["packet_grandchild_reload_banks"] = reload_banks
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    expected_cycles = None
    if stage != "greedy":
        opts.update(
            use_greedy=False,
            enable_eliminate_vbroadcast=False,
            cpsat_split_shift_hint=True,
            cpsat_greedy_bounds="policy-only",
            cpsat_greedy_alap_slack="none",
            cpsat_symmetry_rows="none",
            cpsat_makespan_rows="none",
            cpsat_objective="makespan",
            cpsat_deterministic_time=2,
            cpsat_workers=1,
            cpsat_interleave=True,
            cpsat_random_seed=0,
            force_zero_gap=True,
        )
        os.chdir(out)
        if stage == "export":
            os.environ.update(CPSAT_EXPORT_ONLY="1", CPSAT_EXPORT_MODEL=str(out / "model.pb"))
        else:
            solved = json.loads((out / "solve.json").read_bytes())
            if (
                solved["source_sha256"] != sha256((out / "model.pb").read_bytes()).hexdigest()
                or solved.get("assignment_sha256") != sha256((out / "solution.json").read_bytes()).hexdigest()
            ):
                raise ValueError("full replay source or assignment differs from the solver receipt")
            expected_cycles = solved["cycles"]
            os.environ["CPSAT_REPLAY_DIR"] = str(out)
    ssa = out / "ssa.json"
    try:
        tape, stats = build_kernel_with_args(emission_plan=rows, **opts, verbose=False, output_json=str(ssa))
    except RuntimeError as exc:
        if stage == "export" and "export-only: model written" in str(exc) and (out / "model.pb").is_file():
            return
        raise
    if stage == "replay" and len(tape) != expected_cycles:
        raise ValueError("replayed tape length differs from the solved makespan")
    if stage == "export":
        raise ValueError("native exporter returned a tape")
    kernel = out / "kernel.json"
    contract = MemoryContract.parse(opts["memory_contract"])
    save_kernel_to_json(tape, kernel, 10, 256, 16, 123, values_only=True, memory_contract=contract)
    record = json.loads(kernel.read_bytes())
    if MemoryContract.from_record(record) != contract:
        raise ValueError("serialized memory contract differs")
    checked = check(record, json.loads(ssa.read_bytes()))
    measured = report(kernel, layouts="all")
    if not checked.ok or not measured["ok"]:
        raise ValueError((checked.findings[:3], measured["violations"]))
    result = {
        "four": four,
        "address_cse": "address-cse" in opts["transform"],
        "address_form": opts.get("packet_bank_address_form", "scalar"),
        "force": force,
        "sites": dict(stats["transform_sites"]).get(RULE, 0),
        "cycles": len(tape),
        "peak": stats["peak_live"],
        "slots": {
            eng: sum(len(cycle.get(eng, ())) for cycle in tape) for eng in ("load", "store", "flow", "alu", "valu")
        },
        "digest": sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(),
        "memory_contract": measured["summary"],
    }
    if limit is not None:
        result["limit"] = limit
    if reload_banks is not None:
        result["reload_banks"] = reload_banks
    (out / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--four", action="store_true")
    arms = p.add_mutually_exclusive_group()
    arms.add_argument("--force", action="store_true")
    arms.add_argument("--limit", type=int, choices=range(33), help="maximum number of bank rewrites")
    p.add_argument("--stage", choices=("greedy", "export", "replay"), default="greedy")
    p.add_argument("--reload-banks", type=int, help="maximum distinct reload windows")
    p.add_argument("--bank-address-form", choices=("scalar", "lane-zero", "translated-sink", "reuse"))
    p.add_argument("--address-cse", action="store_true")
    args = p.parse_args()
    run(
        args.out,
        args.four,
        args.force or bool(args.limit),
        args.limit,
        args.stage,
        args.reload_banks,
        address_form=args.bank_address_form,
        address_cse=args.address_cse,
    )
