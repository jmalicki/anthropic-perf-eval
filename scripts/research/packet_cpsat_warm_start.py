"""Reproduce native packet hints and compare them on one CP-SAT model per fixture."""

from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


PAIRS = {
    "r9-linear": ("wavefront", "synchronous"),
    "r9-two-hop": ("wavefront", "when-full"),
    "r16-reserve": ("wavefront", "synchronous"),
}


@contextmanager
def compressed_sink(path: Path, scratch: Path):
    """Export through a FIFO so an uncompressed model never lands on disk."""
    fifo = scratch / path.with_suffix(".pipe").name
    os.mkfifo(fifo)
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    keeper = None
    try:
        keeper = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
        os.set_blocking(reader, True)
        with path.open("wb") as target:
            compressor = subprocess.Popen(["gzip", "-1c"], stdin=reader, stdout=target)
            os.close(reader)
            reader = None
            try:
                yield fifo
            finally:
                os.close(keeper)
                keeper = None
                if compressor.wait():
                    raise RuntimeError(f"compression failed for {path}")
    finally:
        if keeper is not None:
            os.close(keeper)
        if reader is not None:
            os.close(reader)


def read_ssa(path: Path) -> dict:
    with gzip.open(path, "rt") as source:
        return json.load(source)


def graph(ops: list[dict]) -> list[dict]:
    return [{key: val for key, val in op.items() if key != "cycle"} for op in ops]


def run(args: argparse.Namespace) -> None:
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import build_kernel_with_args
    from scripts.research.greedy_neighbourhood import resolve_address_encoding
    from scripts.research.packet_enqueue_control import fixtures, policies
    from solver.emission_plan import expand_plan

    _, plan, defaults, rounds, encoding = next(row for row in fixtures(8) if row[0] == args.fixture)
    options = defaults | policies()[args.policy]
    height = options.get("forest_height", plan.get("forest_height", 10))
    batch = options.get("batch_size", 8 * plan.get("groups", 32))
    options.update(forest_height=height, batch_size=batch, rounds=rounds)
    emission = expand_plan(plan, rounds, batch // 8, height)
    tag = f"{args.fixture}-{args.policy}-{'native' if args.greedy else 'cpsat'}"
    args.out.mkdir(parents=True, exist_ok=True)
    ssa = args.out / f"{tag}.ssa.json.gz"
    with TemporaryDirectory(dir=args.out) as directory:
        scratch = Path(directory)
        if encoding:
            baseline = scratch / "address-materialization.json"
            forms, _ = resolve_address_encoding(emission, options, baseline, encoding, len(encoding))
            baseline.unlink()
            options.update(forms)
        options["use_greedy"] = args.greedy
        if not args.greedy:
            # Keep both choices available while holding the model constant across hints.
            options.update(
                cpsat_greedy_bounds="policy-only",
                cpsat_split_shift_hint=True,
                cpsat_greedy_alap_slack="none",
                precedence_neutral_horizon=True,
                cpsat_symmetry_rows="none",
                asap_alap_tightening="simple",
                enable_scratch_tightening=False,
                cpsat_objective="makespan",
                cpsat_workers=1,
                cpsat_deterministic_time=args.dtime,
                cpsat_time_limit=180,
            )
            if any(
                options.get(key, "optimize") != "optimize" for key in ("const_choice", "select_choice", "valu_shift")
            ):
                raise ValueError("the study requires all three optimizer choices to remain open")
        with ExitStack() as sinks:
            export = sinks.enter_context(compressed_sink(ssa, scratch))
            error = sinks.enter_context(compressed_sink(args.out / f"{tag}.error.json.gz", scratch))
            os.environ["SCHEDULER_EXPORT_ON_ERROR_PATH"] = str(error)
            if not args.greedy:
                model = sinks.enter_context(compressed_sink(args.out / f"{tag}.pb.gz", scratch))
                os.environ["CPSAT_EXPORT_MODEL"] = str(model)
            kernel, stats = build_kernel_with_args(
                emission_plan=emission, output_json=str(export), verbose=True, **options
            )
        kernel_path = args.out / f"{tag}.kernel.json"
        save_kernel_to_json(kernel, str(kernel_path), height, batch, rounds, 123)
    proof = [
        sys.executable,
        "-m",
        "verification.kernel_dataflow",
        "--kernel",
        str(kernel_path),
        "--scheduler",
        "/dev/stdin",
    ]
    with subprocess.Popen(proof, stdin=subprocess.PIPE) as child:
        if child.stdin is None:
            raise RuntimeError("dataflow verifier input pipe was not opened")
        with gzip.open(ssa, "rb") as source, child.stdin as target:
            shutil.copyfileobj(source, target)
        if child.wait():
            raise RuntimeError(f"symbolic dataflow proof failed for {tag}")
    subprocess.run([sys.executable, "-m", "generate_ssa_kernel", "--validate-only", str(kernel_path)], check=True)
    print(json.dumps({"tag": tag, "scheduled_cycles": stats["cycles"]}))


def compare(args: argparse.Namespace) -> None:
    # This command runs in a fresh process. The Python solver and scheduler extension
    # link different OR-Tools builds.
    from ortools.sat import cp_model_pb2

    from scripts.research.cpsat_fix_check import full_hint_assignment
    from scripts.research.cpsat_proto_ops import index_ops

    policies = PAIRS[args.fixture]
    models = []
    tapes = []
    for policy in policies:
        tag = f"{args.fixture}-{policy}"
        with gzip.open(args.out / f"{tag}-cpsat.pb.gz", "rb") as source:
            models.append(cp_model_pb2.CpModelProto.FromString(source.read()))
        tapes.append(read_ssa(args.out / f"{tag}-native.ssa.json.gz"))
    operations = graph(tapes[0]["ssa_ops"])
    for policy in policies:
        for mode in ("native", "cpsat"):
            tape = read_ssa(args.out / f"{args.fixture}-{policy}-{mode}.ssa.json.gz")
            if operations != graph(tape["ssa_ops"]):
                raise ValueError(f"SSA changed in {policy} {mode}")
    for index, (policy, model, tape) in enumerate(zip(policies, models, tapes, strict=True)):
        values = full_hint_assignment(models[1 - index], model)
        indices, names = index_ops(model)
        lane_map = {int(op_id): lane_cycles for op_id, lane_cycles in tape.get("shifted_alu_cycles", {}).items()}
        if len(indices) != len(tape["ssa_ops"]):
            raise ValueError(f"CP-SAT and native SSA lengths differ in {policy}")
        shifted = 0
        fragmented = 0
        for i, op in enumerate(tape["ssa_ops"]):
            enc = indices[i]
            if values[enc.c] != op["cycle"]:
                raise ValueError(f"{policy} op {op['id']} has a different cycle in the hint")
            if enc.shift is None or not values[enc.shift]:
                if op["id"] in lane_map:
                    raise ValueError(f"{policy} op {op['id']} lost its shift in the hint")
                continue
            expected = lane_map.get(op["id"], [op["cycle"]] * 8)
            if [values[v] for v in enc.lanes] != expected:
                raise ValueError(f"{policy} op {op['id']} has different lane clocks in the hint")
            shifted += 1
            fragmented += len(set(expected)) > 1
        if shifted != tape["valu_shifted"]:
            raise ValueError(f"{policy} has a different number of shifted ops in the hint")
        print(
            json.dumps(
                {
                    "policy": policy,
                    "ssa_ops": len(operations),
                    "variables": len(values),
                    "shifted": shifted,
                    "fragmented": fragmented,
                    "makespan_hint": values[names["makespan"]],
                }
            )
        )
    for model in models:
        model.ClearField("solution_hint")
    if models[0] != models[1]:
        raise ValueError("CP-SAT models differ after removing solution hints")
    print("model without hints:", hashlib.sha256(models[0].SerializeToString(deterministic=True)).hexdigest())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("run", "compare"):
        sub = commands.add_parser(command)
        sub.add_argument("fixture", choices=PAIRS)
        sub.add_argument("--out", type=Path, required=True)
        if command == "run":
            sub.add_argument("policy")
            sub.add_argument("--greedy", action="store_true")
            sub.add_argument("--dtime", type=float, default=2.0)
    args = parser.parse_args()
    if args.command == "compare":
        compare(args)
    else:
        if args.policy not in PAIRS[args.fixture]:
            parser.error(f"use a policy from {PAIRS[args.fixture]} for {args.fixture}")
        if not math.isfinite(args.dtime) or args.dtime <= 0:
            parser.error("--dtime must be a positive finite value")
        run(args)


if __name__ == "__main__":
    main()
