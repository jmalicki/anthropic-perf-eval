"""Compare fixed physical CP-SAT with and without inferred cross-engine deadlines."""

import argparse
import json
from pathlib import Path

from scripts.kernel_lift import check_schedule
from scripts.research.constant_issue_repair import instruction_digest, verify_reference
from scripts.reschedule_kernel import cpsat, emit
from verify import physical


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--budget", type=float, default=2)
    args = parser.parse_args()
    code = json.loads(args.tape.read_bytes())
    tape = dict(instrs=code, forest_height=10, batch_size=256, rounds=16, values_only=True, seed=123)
    graph, audits = physical(tape)
    source = instruction_digest(code)
    hint = [op.cycle for op in graph.ops]
    args.output.mkdir()
    for enabled in (False, True):
        arm = "escape" if enabled else "baseline"
        times, shifted, info = cpsat(
            graph,
            hint,
            args.budget,
            120,
            workers=1,
            seed=0,
            log=False,
            use_mandatory_window_floor=True,
            use_window_escape=enabled,
            record_first_incumbent=True,
        )
        keys = (
            "status",
            "objective",
            "bound",
            "deterministic_time",
            "stop",
            "branches",
            "first_incumbent",
            "model_variables",
            "model_constraints",
            "window_escape",
        )
        report = {key: info[key] for key in keys if key in info}
        report.update(arm=arm, source_sha256=source, audits=audits, configured_deterministic_time=args.budget)
        if times is not None:
            if shifted or check_schedule(graph, times):
                raise ValueError("solver witness violates the fixed graph")
            candidate = emit(graph, times)
            verify_reference(tape | {"instrs": candidate}, tape)
            report.update(
                candidate_cycles=len(candidate), candidate_sha256=instruction_digest(candidate), symbolic_both_abis=True
            )
            if len(candidate) < len(code):
                with (args.output / f"{arm}-witness.json").open("x") as stream:
                    json.dump(candidate, stream, separators=(",", ":"))
        with (args.output / f"{arm}.json").open("x") as stream:
            json.dump(report, stream, indent=2)
        print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
