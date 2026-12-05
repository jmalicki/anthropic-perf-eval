"""Build and compare the real compiler's pure-CSE off/on programs."""

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--fixed-cpsat", action="store_true", help="Run fixed-tape CP-SAT (requires solver slot S)")
    parser.add_argument("--reallocate", action="store_true", help="Greedily retime and allocate the b32/r3 tapes")
    args = parser.parse_args()
    root = args.repo.resolve()
    with tempfile.TemporaryDirectory(prefix="pure-cse-shapes-") as tmp:
        out = Path(tmp)
        for batch, rounds in ((32, 3), (16, 5)):
            files = []
            for enabled in (False, True):
                path = out / f"b{batch}-r{rounds}-{'on' if enabled else 'off'}.json"
                tape_path = path.with_suffix(".tape.json")
                cmd = [
                    sys.executable,
                    "generate_ssa_kernel.py",
                    "--forest-height",
                    "10",
                    "--batch-size",
                    str(batch),
                    "--rounds",
                    str(rounds),
                    "--values-only",
                    "--memory-contract",
                    "graded",
                    "--use-greedy",
                    "--no-validate",
                    "--quiet",
                    "--output-json",
                    str(path),
                    "--save-kernel",
                    str(tape_path),
                ]
                if enabled:
                    cmd += ["--transform", "pure-cse"]
                subprocess.run(cmd, cwd=root, check=True)
                raw = path.read_bytes()
                data = json.loads(raw)
                print(
                    json.dumps(
                        {
                            "shape": [batch, rounds],
                            "cse": enabled,
                            "sha256": hashlib.sha256(raw).hexdigest(),
                            "ssa_ops": len(data["ssa_ops"]),
                            "scheduled_ops": data["total_ops"],
                            "native_schedule_ticks": data["total_cycles"],
                            "peak_live_words": data["peak_live_words"],
                            "pure_cse": data.get("pure_cse"),
                        }
                    ),
                    flush=True,
                )
                files.append(str(path))
                if args.fixed_cpsat or (args.reallocate and (batch, rounds) == (32, 3)):
                    tape = json.loads(tape_path.read_text())
                    pause = {"flow": [["pause"]]}
                    if tape["instrs"][0] != pause or tape["instrs"][-1] != pause:
                        raise ValueError("expected exactly two boundary pauses")
                    tape["instrs"] = tape["instrs"][1:-1]
                    if any(pause == bundle for bundle in tape["instrs"]):
                        raise ValueError("unexpected interior pause")
                    tape_path.write_text(json.dumps(tape))
                if args.reallocate and (batch, rounds) == (32, 3):
                    sys.path.insert(0, str(root))
                    from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
                    from scripts.research.prefix_fixed_native import replay
                    from scripts.research.slice_realloc import reallocate
                    from verification.memory_alias import MemLayout

                    layout = MemLayout.from_metadata(tape, require_complete=True)
                    graph = lift_tape(tape["instrs"], [layout, ExtendedHeader(layout.forest_height, batch, rounds)])
                    allocated = reallocate(graph)
                    cycles = replay(tape, allocated["bundles"])
                    print(
                        json.dumps(
                            {
                                "shape": [batch, rounds],
                                "cse": enabled,
                                "reallocated_cycles": cycles,
                                "scratch_words": allocated["words_used"],
                            }
                        ),
                        flush=True,
                    )
                if args.fixed_cpsat:
                    run = subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "scripts.research.prefix_fixed_native",
                            str(tape_path),
                            "--dtime",
                            "2",
                            "--workers",
                            "1",
                            "--seed",
                            "0",
                        ],
                        cwd=root,
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                    result = json.loads(run.stdout)
                    fixed = result["fixed_cpsat"]
                    fixed.pop("bundles", None)
                    print(
                        json.dumps(
                            {
                                "shape": [batch, rounds],
                                "cse": enabled,
                                "source_sha256": result["source_sha256"],
                                "fixed_cpsat": fixed,
                            }
                        ),
                        flush=True,
                    )
            subprocess.run(
                [sys.executable, "-m", "verification.ssa_equivalence", *files, "--temporal-memory", "--values-only"],
                cwd=root,
                check=True,
            )


if __name__ == "__main__":
    main()
