"""Native reduced coupled packet controls with matched layout and alternate calendars."""

import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from tests.test_coupled_child_continuation import coupled_records
from tests.test_packet_records import _options, _replay
from verification.kernel_dataflow import check, format_report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--mask", type=int, choices=range(4), default=0)
    p.add_argument("--mode", choices=["greedy", "cpsat", "export", "replay"], default="greedy")
    p.add_argument("--replay-dir", type=Path)
    p.add_argument("--budget", type=float, default=1)
    p.add_argument("--options", type=json.loads, default={})
    args = p.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    options = _options(3, 176)
    packets = coupled_records(False, [])
    users = [g for g in (0, 1) if args.mask & (1 << g)]
    packets[0]["anchor_banks"] = [{"offset": 0, "users": users, "demanded_views": True}] if users else []
    options["packet_strided_selects"] = [[4, 2, 2]]
    if args.mode != "greedy":
        options.update(
            use_greedy=False,
            cpsat_workers=1,
            cpsat_random_seed=0,
            cpsat_objective="makespan",
            force_zero_gap=True,
            cpsat_deterministic_time=args.budget,
        )
    options.update(args.options)
    schedule = out / "ssa.json"
    os.environ["SCHEDULER_EXPORT_ON_ERROR_PATH"] = str(out / "error.ssa.json")
    if args.mode in ("export", "cpsat"):
        os.environ["CPSAT_EXPORT_MODEL"] = str(out / "model.pb")
    if args.mode == "export":
        os.environ["CPSAT_EXPORT_ONLY"] = "1"
    if args.mode == "replay":
        os.environ["CPSAT_REPLAY_DIR"] = str(args.replay_dir.resolve())
    kwargs = args_to_build_kwargs(**options, packet_records=packets, output_json=str(schedule), liveness_detail="none")
    try:
        tape, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": True}))
    except RuntimeError as error:
        if args.mode == "export" and "export-only: model written without solving" in str(error):
            print(json.dumps({"model_sha256": sha256((out / "model.pb").read_bytes()).hexdigest()}))
            raise SystemExit(0)
        raise
    assert not stats["budget_exceeded"]
    _replay(tape, options, path_depth=5)
    data = json.loads(schedule.read_bytes())
    proof = check(tape, data)
    assert proof.ok, format_report(proof)
    save_kernel_to_json(tape, out / "kernel.json", 6, 176, 7, 123, memory_contract="frame-preserving")
    engines = Counter(e for b in tape for e, ops in b.items() for _ in ops)
    print(
        json.dumps(
            {
                "cycles": len(tape),
                "engines": engines,
                "peak": stats["peak_live"],
                "digest": sha256(json.dumps(tape, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
                "proof_and_both_layouts": True,
                "mode": args.mode,
                "mask": args.mask,
                "options": args.options,
                "lower": data.get("lb_cycles"),
                "dtime": stats.get("cpsat_deterministic_time"),
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
