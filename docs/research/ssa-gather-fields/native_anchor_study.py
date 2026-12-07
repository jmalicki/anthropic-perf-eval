"""Compare ways of supplying a descendant address on ordinary full native inputs."""

import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
import os
import sys
from pathlib import Path


ARMS = ("arithmetic", "padded", "half", "half-literals", "single", "single-select")
BUDGET = 2.0


def options(plan, arm):
    opts = deepcopy(plan["build_options"])
    opts.update(
        forest_height=10,
        batch_size=256,
        rounds=16,
        memory_contract="graded",
        address_forms={f"r3.g{i}": f for i, f in enumerate(plan["incumbent"]["address_encoding"])},
    )
    _, source, target = opts["packet_records"]
    target.update(offset=0, lease_values=False, tree_resident=119)
    if arm == "padded":
        source.update(stride=5)
    elif arm != "arithmetic":
        source.update(
            anchor=dict(
                field=3, target_depth=7, half_anchors=arm.startswith("half"), chain_setup_offsets=arm != "half-literals"
            )
        )
        target.update(lookup="anchor", digit_flow=arm == "single-select")
        opts["packet_address_reuse_prefix"][7] = 0
    return opts


def r5_forms(ssa, width):
    from discover import Index, families, register

    index = Index(ssa)
    headers = [
        reg
        for reg in index.defs
        if index.op(reg)["opcode"] == "vload"
        and register(index.op(reg)["srcs"][0]) == (0, "scalar")
        and index.op(reg)["cycle"] == 0
    ]
    if len(headers) != 1:
        raise ValueError("expected one initial header VLOAD")
    index_base = ssa["vector_group_lanes"][str(headers[0][0])][5]
    modulus = 2**32
    multiplier = (4 * width * pow(3, -1, modulus)) % modulus
    expected = {"previous_address": multiplier, f"s{index_base}": (1 - multiplier) % modulus}
    count = 0
    for parent, target, bits, cases in families(index):
        if (index.op(parent)["source_info"]["round"], index.op(target)["source_info"]["round"]) != (3, 5):
            continue
        if (
            len(bits) != 2
            or any(dict(case.terms) != expected for case in cases)
            or [case.offset for case in cases] != [24 + width * (3 - i) for i in range(4)]
        ):
            raise ValueError("unexpected R3-to-R5 address family")
        count += 1
    if count != 32:
        raise ValueError("could not match every R5 gather")
    issued = Counter(
        op["opcode"]
        for op in index.ops
        if (op.get("source_info") or {}).get("round") == 5 and op["source_info"].get("phase") == "tree_access"
    )
    return dict(width=width, groups=count, multiplier=multiplier, source_opcodes=issued)


def run_native(arm, stage, out):
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import build_kernel_with_args
    from scripts.memory_contract_report import report
    from solver.emission_plan import expand_plan
    from verification.kernel_dataflow import check

    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_bytes())
    inputs = options(plan, arm)
    if stage != "greedy":
        inputs.update(
            use_greedy=False,
            enable_eliminate_vbroadcast=False,
            cpsat_split_shift_hint=True,
            cpsat_greedy_bounds="policy-only",
            cpsat_greedy_alap_slack="none",
            cpsat_symmetry_rows="none",
            cpsat_makespan_rows="none",
            cpsat_objective="makespan",
            cpsat_deterministic_time=BUDGET,
            cpsat_workers=1,
            cpsat_interleave=True,
            cpsat_random_seed=0,
            force_zero_gap=True,
        )
    model = out / "model.pb"
    # Native export also writes a diagnostic on its intentional early return.
    # Place all products of this process alongside the requested export.
    os.chdir(out)
    if stage == "export":
        os.environ.update(CPSAT_EXPORT_ONLY="1", CPSAT_EXPORT_MODEL=str(model))
    if stage == "replay":
        record = json.loads((out / "solve.json").read_bytes())
        if record["arm"] != arm or record["model"] != sha256(model.read_bytes()).hexdigest():
            raise ValueError("solver receipt and native export differ")
        if record["status"] not in ("FEASIBLE", "OPTIMAL"):
            raise ValueError("solver did not return a complete assignment")
        os.environ["CPSAT_REPLAY_DIR"] = str(out)
    ssa = out / f"{stage}.ssa.json"
    try:
        tape, stats = build_kernel_with_args(
            emission_plan=expand_plan(plan, 16, 32, 10), output_json=str(ssa), verbose=False, **inputs
        )
    except (RuntimeError, ValueError) as exc:
        if stage == "export" and "export-only: model written" in str(exc) and model.is_file():
            return
        raise
    if stage == "export":
        raise ValueError("missing native export")
    saved = out / f"{stage}.kernel.json"
    save_kernel_to_json(tape, str(saved), 10, 256, 16, 123, values_only=True, memory_contract="graded")
    kernel = json.loads(saved.read_bytes())
    schedule = json.loads(ssa.read_bytes())
    native = check(kernel, schedule)
    physical = report(saved, spec="graded", layouts="all")
    protected = report(saved, spec="frame-preserving", layouts="all")
    if not native.ok or not physical["ok"]:
        raise ValueError(f"replay failed: {native.findings[:2]}, {physical['violations']}")
    if stage == "replay" and len(tape) != json.loads((out / "solve.json").read_bytes())["incumbent"]:
        raise ValueError("lowered tape length differs from the solved makespan")
    counts = Counter(engine for b in tape for engine, slots in b.items() for _ in slots)
    result = dict(
        arm=arm,
        cycles=len(tape),
        issued=counts,
        lanes=counts["alu"] + 8 * counts["valu"],
        peak=stats["peak_live"],
        ordered_tape=sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(),
        graded=physical["summary"],
        protected=protected["ok"],
        native_dataflow=native.ok,
        r5=r5_forms(schedule, 3 if arm == "arithmetic" else 4 if arm in ("single", "single-select") else 5),
    )
    (out / f"{stage}.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


def solve(arm, out, horizon_cap=None):
    from cpsat_lab._model import load_model
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model

    data = (out / "model.pb").read_bytes()
    proto = cp_model_pb2.CpModelProto.FromString(data)
    floor = None
    if horizon_cap is not None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "boolean-digit-choice"))
        from endpoint_floor import source_floor

        proof = source_floor(data, arm, horizon_cap)
        floor = proof["unconditional_floor"]
        out = out / "strengthened"
        out.mkdir()
        (out / "arm.txt").write_text(arm)
        (out / "model.pb").write_bytes(data)
        (out / "proof.json").write_text(json.dumps(proof, indent=2) + "\n")
        (objective,) = proto.objective.vars
        cut = proto.constraints.add().linear
        cut.vars.append(objective)
        cut.coeffs.append(1)
        cut.domain.extend([floor, 2**63 - 1])
    model = load_model(proto)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = BUDGET
    status = solver.solve(model)
    feasible = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    if feasible:
        (out / "solution.json").write_text(json.dumps(list(solver.response_proto.solution)))
    result = dict(
        arm=arm,
        model=sha256(data).hexdigest(),
        added_floor=floor,
        budget=BUDGET,
        status=solver.status_name(status),
        incumbent=int(solver.objective_value) if feasible else None,
        bound=solver.best_objective_bound,
        deterministic_time=solver.response_proto.deterministic_time,
    )
    (out / "solve.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("arm", choices=ARMS)
    ap.add_argument("stage", choices=("greedy", "export", "solve", "replay"))
    ap.add_argument("out", type=Path)
    ap.add_argument("--endpoint-at", type=int, help="on solve, prove a resource floor and add it to a fresh comparison")
    args = ap.parse_args()
    out = args.out.resolve()
    if args.stage in ("greedy", "export"):
        out.mkdir(parents=True)
        (out / "arm.txt").write_text(args.arm)
    elif (out / "arm.txt").read_text() != args.arm:
        raise ValueError("arm differs from its export")
    if args.stage == "solve":
        if args.endpoint_at is None and ((out / "solve.json").exists() or (out / "solution.json").exists()):
            raise ValueError("this export already contains a solve")
        solve(args.arm, out, args.endpoint_at)
    else:
        run_native(args.arm, args.stage, out)
