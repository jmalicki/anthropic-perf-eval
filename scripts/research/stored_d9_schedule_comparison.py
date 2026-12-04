"""Compare the production scheduler with the verified carried and stored D9 tapes."""

from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import ExitStack
import gzip
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from scripts.research.packet_cpsat_warm_start import compressed_sink
from scripts.research.stored_d9_prefix_native import PROFILES, build_options
from solver.emission_plan import expand_plan


def load_receipt(path: Path) -> dict:
    if path.suffix == ".gz":
        with gzip.open(path, "rt") as source:
            return json.load(source)
    return json.loads(path.read_bytes())


def run_native(args: argparse.Namespace) -> None:
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import build_kernel_with_args

    source = load_receipt(args.receipt)
    root = Path(__file__).resolve().parents[2]
    plan = json.loads((root / "docs/studies/stage1-graded-883-plan.json").read_bytes())
    base = plan["build_options"]
    options: dict[str, Any]
    if args.profile == "direct":
        options = build_options(base, PROFILES["copy"])
    else:
        options = {
            **base,
            "packet_records": [
                {**record, "offset": 0, "lease_values": True, "terminal_two_hop": True}
                for record in base["packet_records"]
            ],
            "packet_address_reuse_prefix": None,
            "packet_address_full_bias_sites": [],
            "packet_address_flow_bias": False,
        }
    if forms := source["run_options"]["address_forms"]:
        options["address_forms"] = forms
    options.update(
        use_greedy=False,
        rounds=16,
        batch_size=256,
        forest_height=10,
        cpsat_workers=1,
        cpsat_deterministic_time=args.dtime,
        cpsat_time_limit=900,
        cpsat_greedy_bounds="policy-only",
        cpsat_split_shift_hint=True,
        cpsat_greedy_alap_slack="none",
        cpsat_symmetry_rows="none",
        asap_alap_tightening="simple",
        enable_scratch_tightening=False,
        cpsat_objective="makespan",
    )
    emission = expand_plan(plan, 16, 32, 10)
    args.output.mkdir(parents=True)
    with TemporaryDirectory(dir=args.output) as tmp, ExitStack() as sinks:
        scratch = Path(tmp)
        os.environ["CPSAT_EXPORT_MODEL"] = str(
            sinks.enter_context(compressed_sink(args.output / "model.pb.gz", scratch))
        )
        os.environ["SCHEDULER_EXPORT_ON_ERROR_PATH"] = str(
            sinks.enter_context(compressed_sink(args.output / "errors.json.gz", scratch))
        )
        ssa = sinks.enter_context(compressed_sink(args.output / "ssa.json.gz", scratch))
        tape, stats = build_kernel_with_args(emission_plan=emission, output_json=str(ssa), verbose=True, **options)
    save_kernel_to_json(tape, str(args.output / "kernel.json"), 10, 256, 16, 123)
    print(json.dumps({"profile": args.profile, "cycles": stats["cycles"]}), flush=True)


def verify_hint(args: argparse.Namespace) -> None:
    # Run separately from the native extension, which links its own OR-Tools.
    from ortools.sat import cp_model_pb2

    from scripts.research.cpsat_fix_check import full_hint_assignment
    from scripts.research.cpsat_proto_ops import index_ops

    with gzip.open(args.model, "rb") as source:
        model = cp_model_pb2.CpModelProto.FromString(source.read())
    receipt = load_receipt(args.receipt)
    hint = full_hint_assignment(model, model)
    ops, names = index_ops(model)
    source_ssa = receipt["ssa_ops"]
    if len(ops) != len(source_ssa):
        raise ValueError("native model and receipt contain different operation counts")

    lane_map = {int(op_id): lanes for op_id, lanes in receipt["shifted_alu_cycles"].items()}
    split = 0
    shifted = 0
    for index, op in enumerate(source_ssa):
        native = ops[index]
        if hint[native.c] != op["cycle"]:
            raise ValueError(f"op {op['id']} has different issue clocks")
        if native.shift is None or not hint[native.shift]:
            if op["id"] in lane_map:
                raise ValueError(f"op {op['id']} lost its shifted lanes")
            continue
        lanes = lane_map.get(op["id"], [op["cycle"]] * 8)
        if [hint[lane] for lane in native.lanes] != lanes:
            raise ValueError(f"op {op['id']} has different shifted lane clocks")
        shifted += 1
        split += len(set(lanes)) > 1
    if shifted != receipt["valu_shifted"]:
        raise ValueError("native model and receipt show different shift totals")
    print(json.dumps(dict(ops=len(ops), makespan_hint=hint[names["makespan"]], shifted=shifted, split=split)))


def memory_rows(model_path: Path | None, source_ssa: list[dict]):
    if model_path is None:
        index = {op["id"]: i for i, op in enumerate(source_ssa)}
        for dst, op in enumerate(source_ssa):
            for dep in op.get("mem_deps", ()):
                yield index[dep["source"]], dst, dep["latency"], dep["kind"]
        return

    from ortools.sat import cp_model_pb2

    with gzip.open(model_path, "rb") as source:
        model = cp_model_pb2.CpModelProto.FromString(source.read())
    for row in model.constraints:
        if not row.name.startswith("prec_mem_"):
            continue
        _, _, kind, dst, src = row.name.split("_")
        terms = {
            model.variables[index].name: coefficient
            for index, coefficient in zip(row.linear.vars, row.linear.coeffs, strict=True)
        }
        latency, upper = row.linear.domain
        if (
            row.enforcement_literal
            or len(row.linear.vars) != 2
            or terms != {f"c{src}": -1, f"c{dst}": 1}
            or upper != 2**63 - 1
        ):
            raise ValueError(f"unsupported memory row {row.name}")
        yield int(src), int(dst), latency, kind


def fixed_graph(args: argparse.Namespace):
    from scripts.kernel_lift import Graph, check_schedule, scratch_edges
    from scripts.research.scratch_order_cut import decode
    from verification.memory_alias import MemLayout

    tape = json.loads(args.kernel.read_bytes())
    receipt = load_receipt(args.receipt)
    ops = decode(tape["instrs"], split_binary=False)
    edges, raw = scratch_edges(ops)

    # Project each memory row through the unique matching physical issue in the receipt.
    clocks = defaultdict(list)
    for op in ops:
        clocks[op.cycle, op.engine, tuple(map(str, op.slot))].append(op.index)
    lowered = {op["id"]: op for op in receipt["ops"]}
    source_ssa = receipt["ssa_ops"]

    def physical_idx(index: int) -> int:
        source = source_ssa[index]
        issued = lowered[source["id"]]
        matches = clocks[issued["cycle"], issued["engine"], tuple(map(str, issued["slot"]))]
        if len(matches) != 1 or source["cycle"] != issued["cycle"]:
            raise ValueError(f"SSA op {source['id']} needs one physical issue at its original cycle")
        return matches[0]

    memory: dict[tuple[int, int], int] = {}
    for src, dst, latency, kind in memory_rows(args.model, source_ssa):
        if not 0 <= latency <= 1 or kind not in ("raw", "war", "waw"):
            raise ValueError(f"unsupported {kind} memory dependency {src} -> {dst} with latency {latency}")
        edge = physical_idx(src), physical_idx(dst)
        edges[edge] = max(latency, edges.get(edge, 0))
        memory[edge] = max(latency, memory.get(edge, 0))
        if kind == "raw":
            raw.add(edge)
    if not memory:
        raise ValueError("no native memory rows to project")

    graph = Graph(ops, edges, len(memory), raw, memory, MemLayout.from_metadata(tape, require_complete=True))
    if errors := check_schedule(graph, [op.cycle for op in ops]):
        raise ValueError(f"source schedule violates projected graph: {errors[0]}")
    return tape, graph


def fixed_bound(args: argparse.Namespace) -> None:
    from scripts.kernel_lift import NON_SHIFTABLE, asap, check_schedule, condense, heights, value_dependency_graph
    from scripts.reschedule_kernel import capacity_window_floor, greedy

    _, graph = fixed_graph(args)
    groups = condense(graph)
    head, height = asap(graph, groups), heights(graph, groups)
    eligible = {op.index for op in graph.ops if op.engine == "valu" and op.slot[0] not in NON_SHIFTABLE}
    virtual = value_dependency_graph(graph)
    virtual_groups = condense(virtual)
    virtual_head, virtual_height = asap(virtual, virtual_groups), heights(virtual, virtual_groups)
    list_schedules = {}
    for priority in ("original", "height"):
        clocks = greedy(graph, priority)
        if errors := check_schedule(graph, clocks):
            raise ValueError(f"list schedule violates projected graph: {errors[0]}")
        list_schedules[priority] = max(clocks) + 1
    print(
        json.dumps(
            {
                "memory_rows": len(graph.memory),
                "precedence_floor": max(head) + 1,
                "capacity_window": capacity_window_floor(graph, head, height, set()),
                "synchronous_shift_window": capacity_window_floor(graph, head, height, eligible),
                "without_scratch_reuse": {
                    "precedence_floor": max(virtual_head) + 1,
                    "capacity_window": capacity_window_floor(virtual, virtual_head, virtual_height, set()),
                },
                "list_schedules": list_schedules,
            }
        )
    )


def run_fixed(args: argparse.Namespace) -> None:
    from scripts.kernel_lift import check_schedule
    from scripts.research.core_guided_retiming import ExtendedHeader, check_frame
    from scripts.reschedule_kernel import cpsat, emit

    tape, graph = fixed_graph(args)
    args.output.mkdir(parents=True)
    source = [op.cycle for op in graph.ops]
    schedule, _, result = cpsat(graph, source, args.dtime, 900, workers=1)
    (args.output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    if schedule is None:
        raise ValueError(f"fixed search returned {result['status']}")
    if errors := check_schedule(graph, schedule):
        raise ValueError(f"fixed result violates projected graph: {errors[0]}")
    output = emit(graph, schedule)
    layout = graph.layout
    for viewed in (layout, ExtendedHeader(layout.forest_height, layout.batch_size, layout.rounds)):
        check_frame(output, viewed, [3, 7, 123, 8931])
    (args.output / "kernel.json").write_text(json.dumps({**tape, "instrs": output}))
    print(json.dumps(result), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    native = modes.add_parser("native")
    native.add_argument("profile", choices=("carried", "direct"))
    native.add_argument("receipt", type=Path)
    native.add_argument("output", type=Path)
    native.add_argument("--dtime", type=float, default=6)
    hint = modes.add_parser("verify-hint")
    hint.add_argument("model", type=Path)
    hint.add_argument("receipt", type=Path)
    bound = modes.add_parser("fixed-bound")
    fixed = modes.add_parser("fixed")
    for mode in (bound, fixed):
        mode.add_argument("model", type=Path)
        mode.add_argument("kernel", type=Path)
        mode.add_argument("receipt", type=Path)
    fixed.add_argument("output", type=Path)
    fixed.add_argument("--dtime", type=float, default=6)
    args = parser.parse_args()
    if args.mode == "verify-hint":
        verify_hint(args)
    elif args.mode == "fixed-bound":
        fixed_bound(args)
    else:
        if not math.isfinite(args.dtime) or args.dtime <= 0:
            parser.error("--dtime must be a positive finite number")
        (run_fixed if args.mode == "fixed" else run_native)(args)


if __name__ == "__main__":
    main()
