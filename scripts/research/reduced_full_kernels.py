"""Build and replay matched, root-start full kernels at configurable shapes."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import subprocess
import sys

from problem import VLEN
from solver.count_bounds.replay import SEEDS, simulate_samples

SHAPES = ((4, 8, 5), (4, 16, 5), (6, 8, 7), (6, 16, 7), (4, 32, 5), (6, 32, 7))
MODES = ("base", "twobit", "packet")
ENGINES = ("alu", "valu", "load", "store", "flow")
PACKET_STORED_WORDS = 24  # Eight D3 parents, three words per parent.
PACKET_READ_WORDS = 29  # The last eight-word load begins at index offset 21.


def shallow_visits(height, rounds):
    """Root-start rounds with both a D3 producer and a D4 consumer."""
    return range(3, rounds - 1, height + 1) if height >= 4 else ()


def shallow_providers(schedule):
    """Census the emitted D3/D4 providers, including packet work tagged as gather."""
    sites = defaultdict(Counter)
    for op in schedule["ssa_ops"]:
        region = op.get("region")
        if region and region["kind"].startswith("tree_access:") and region.get("depth") in (3, 4):
            if region.get("group") is not None:
                site = (region["round"], region["depth"], region["group"], region["kind"])
                sites[site][op["opcode"]] += 1

    parents = {
        (rnd, group)
        for (rnd, depth, group, kind), ops in sites.items()
        if depth == 3 and kind == "tree_access:gather" and ops["vload"] == VLEN
    }
    providers = defaultdict(Counter)
    for (rnd, depth, group, kind), ops in sorted(sites.items()):
        provider = kind.split(":")[1]
        if (rnd, group) in parents:
            provider = "packet-parent"
        if (
            (rnd - 1, group) in parents
            and depth == 4
            and provider == "gather"
            and ops["select_choice"] == 1
            and not (ops["load"] or ops["vload"])
        ):
            provider = "packet-child"
        providers[rnd, depth][provider] += 1
    return [{"round": rnd, "depth": depth, "groups": dict(groups)} for (rnd, depth), groups in providers.items()]


def run(out, height, batch, rounds, mode, *, seeds=SEEDS, scheduler_args=None):
    """scheduler_args: generator flags that replace --use-greedy (e.g. a CP-SAT configuration)."""
    stem = f"h{height}-b{batch}-r{rounds}-{mode}" + ("-cpsat" if scheduler_args else "")
    kernel, ssa = out / f"{stem}.kernel.json", out / f"{stem}.ssa.json"
    args = [
        sys.executable,
        "generate_ssa_kernel.py",
        "--forest-height",
        str(height),
        "--n-nodes",
        str((1 << (height + 1)) - 1),
        "--batch-size",
        str(batch),
        "--rounds",
        str(rounds),
        *(scheduler_args or ["--use-greedy"]),
        "--execution-contract",
        "graded",
        "--values-only",
        "--merge-hash-stages",
        "--index-form",
        "mirrored",
        "--cached-select",
        "bits-flow",
        "--select-bit-source",
        "path",
    ]
    visits = list(shallow_visits(height, rounds))
    if mode == "twobit":
        args += ["--transform", "two-bit-path"]
    elif mode == "packet":
        if not visits:
            return {"status": "refused", "last_error": "no complete D3/D4 visit"}
        args += ["--shallow-packet-groups", *([str(batch // VLEN)] * len(visits))]
    args += ["--validate", "--output-json", str(ssa), "--save-kernel", str(kernel)]
    if not scheduler_args:
        args.append("-q")  # CP-SAT runs keep the solver log ({stem}.log) for model size and dtime
    process = subprocess.run(args, capture_output=True, text=True)
    (out / f"{stem}.log").write_text(process.stdout + process.stderr)
    if process.returncode:
        last = process.stderr.strip().splitlines()[-1] if process.stderr.strip() else "no error output"
        if mode == "packet" and "shallow packets require 31 tree nodes" in last:
            return {"status": "refused", "last_error": last}
        raise RuntimeError(f"{stem}: build failed: {last}")
    if "PROVED" not in process.stdout or "PASSED (values only)" not in process.stdout:
        raise RuntimeError(f"{stem}: missing dataflow or reference validation")
    tape = json.loads(kernel.read_text())
    if any(
        slot[0] in ("jump", "jump_indirect", "cond_jump", "cond_jump_rel", "halt")
        for bundle in tape["instrs"]
        for slot in bundle.get("flow", ())
    ):
        raise RuntimeError(f"{stem}: static issue counts require straight-line control")

    schedule = json.loads(ssa.read_text())
    providers = shallow_providers(schedule)
    if mode == "packet":
        active = {(row["round"], row["depth"]): row["groups"] for row in providers}
        for rnd in visits:
            if active.get((rnd, 3)) != {"packet-parent": batch // VLEN} or active.get((rnd + 1, 4)) != {
                "packet-child": batch // VLEN
            }:
                raise RuntimeError(f"{stem}: missing emitted shallow-packet coverage at round {rnd}")
    measurement = simulate_samples(tape, seeds=seeds, index_store_words=PACKET_STORED_WORDS if mode == "packet" else 0)
    slots = {engine: sum(len(bundle.get(engine, ())) for bundle in tape["instrs"]) for engine in ENGINES}
    max_addr = schedule.get("max_addr")
    return {
        "status": "ok",
        **measurement,
        "slots": slots,
        "shallow_providers": providers,
        "index_backing_words": batch,
        "packet_table_read_words": PACKET_READ_WORDS if mode == "packet" else 0,
        "scratch_budget_words": schedule.get("scratch_size"),
        "peak_live_scratch_words": schedule.get("peak_live_words"),
        "allocated_scratch_words": max_addr + 1 if max_addr is not None else None,
        "dataflow_proved": True,
        "reference_passed": True,
        "write_frame_passed": True,
        "schedule_cycles": schedule.get("total_cycles"),
        "lb_cycles": schedule.get("lb_cycles"),
        "kernel": kernel.name,
        "ssa": ssa.name,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--shape",
        type=int,
        nargs=3,
        action="append",
        metavar=("HEIGHT", "BATCH", "ROUNDS"),
        help="repeat for each full shape; defaults to the historical reduced matrix",
    )
    parser.add_argument(
        "--mode", choices=MODES, action="append", help="repeat to limit the compiler modes; defaults to all three"
    )
    parser.add_argument("--seed", type=int, action="append", help="repeat to override reference replay seeds")
    args = parser.parse_args(argv)
    shapes = args.shape or SHAPES
    for height, batch, rounds in shapes:
        if min(height, batch, rounds) < 1 or batch % VLEN:
            parser.error(f"--shape requires positive dimensions and a batch divisible by {VLEN}")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    rows = {}
    for height, batch, rounds in shapes:
        for mode in args.mode or MODES:
            key = f"h{height}-b{batch}-r{rounds}-{mode}"
            row = run(out, height, batch, rounds, mode, seeds=args.seed or SEEDS)
            rows[key] = row
            (out / "report.json").write_text(json.dumps(rows, indent=2) + "\n")
            print(key, row["status"], row.get("cycles"), row.get("allocated_scratch_words"), flush=True)


if __name__ == "__main__":
    main()
