"""Lower certified-floor witnesses with the ordinary compiler and check their physical execution."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

from endpoint import require
from optional_pair_reduced_calibration import EXPORTS
from ortools.sat import cp_model_pb2
from solver.count_bounds.replay import simulate_samples
from staged_compiler_proof import checked_floor_export
from threshold_objective import makespan_index

ROOT = Path(__file__).resolve().parents[3]
RECIPES = {
    "native": [
        "--forest-height",
        "4",
        "--n-nodes",
        "31",
        "--batch-size",
        "32",
        "--rounds",
        "5",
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
        "--cpsat-greedy-alap-slack",
        "none",
        "--cpsat-symmetry-rows",
        "none",
    ],
    "sorted": [
        "--forest-height",
        "4",
        "--batch-size",
        "16",
        "--rounds",
        "3",
        "--cpsat-lane-model",
        "sorted",
        "--cpsat-random-seed",
        "0",
    ],
}


def check_tape(work, case, assignment, makespan):
    kernel_path = work / "kernel.json"
    tape = json.loads(kernel_path.read_bytes())
    schedule = json.loads((work / "schedule.json").read_bytes())
    log = (work / "log.txt").read_text()
    require(f"CP-SAT replay validated {len(assignment)} fixed values" in log, "missing native assignment validation")
    require(
        "PROVED - final stored words match the SSA program for all inputs" in log, "missing symbolic dataflow proof"
    )
    require("PASSED - memory contract frame-preserving holds on 4 samples" in log, "missing sampled frame replay")
    require(schedule["total_cycles"] == makespan and not schedule["budget_exceeded"], "unexpected native schedule")
    bundle_count = len(tape["instrs"])
    samples = simulate_samples(tape)
    require(all(sample["cycles"] == bundle_count for sample in samples["samples"]), "unexpected physical path length")
    counts = Counter()
    for bundle in tape["instrs"]:
        counts.update({engine: len(slots) for engine, slots in bundle.items()})
    return dict(
        case=case,
        model_sha256=sha256((work / "model.pb").read_bytes()).hexdigest(),
        assignment_sha256=sha256((work / "solution.json").read_bytes()).hexdigest(),
        kernel_sha256=sha256(kernel_path.read_bytes()).hexdigest(),
        scheduled_ticks=makespan,
        bundles=bundle_count,
        pause_instructions=sum(slot[0] == "pause" for b in tape["instrs"] for slot in b.get("flow", [])),
        issue_counts=dict(sorted(counts.items())),
        peak_live_words=schedule["peak_live_words"],
        symbolic_dataflow="proved",
        frame_samples="passed",
        simulator=samples,
    )


def witnesses(solver_output):
    if solver_output is not None:
        files = sorted(solver_output.glob("*.assignment.json"))
        require(bool(files), "no assignments found")
        for file in files:
            name = file.name.removesuffix(".assignment.json")
            result = json.loads((solver_output / (name + ".json")).read_bytes())
            yield name, result, file.read_bytes()
        return

    study = Path(__file__).resolve().parent
    receipts = json.loads((study / "floor-decision-results.json").read_bytes())
    with gzip.open(study / "floor-decision-assignments.json.gz", "rt") as stream:
        assignments = json.load(stream)
    for key, record in receipts["physical"].items():
        values = json.dumps(assignments[key]).encode()
        require(sha256(values).hexdigest() == key, "archived assignment differs")
        for name in record["runs"]:
            yield name, receipts["runs"][name], values


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("solver_output", type=Path, nargs="?", help="fresh search directory (default: committed witnesses)")
    ap.add_argument("output", type=Path, help="new directory for tapes and receipts")
    args = ap.parse_args()
    out = args.output.resolve()
    out.mkdir()
    report = {}
    for name, result, values in witnesses(args.solver_output):
        case = result["case"]
        identity = sha256(values).hexdigest()
        require(
            result["calls"][-1]["assignment_sha256"] == identity and result["lower"] == result["upper"],
            "expected the checked optimum assignment",
        )
        if identity in report:
            require(
                report[identity]["case"] == case and report[identity]["scheduled_ticks"] == result["upper"],
                "assignment reused on different source or horizon",
            )
            report[identity]["runs"].append(name)
            continue
        work = out / name
        work.mkdir()
        source_file, expected = EXPORTS[case]
        model = gzip.decompress(source_file.read_bytes())
        require(sha256(model).hexdigest() == result["source_sha256"] == expected, "source digest differs")
        (work / "solution.json").write_bytes(values)
        cmd = [
            sys.executable,
            str(ROOT / "generate_ssa_kernel.py"),
            *RECIPES[case],
            "--cpsat-workers",
            "1",
            "--cpsat-deterministic-time",
            "1",
            "--cpsat-objective",
            "makespan",
            "--output-json",
            str(work / "schedule.json"),
            "--save-kernel",
            str(work / "kernel.json"),
        ]
        # Check the fresh export against the archived search model before replay.
        path = work / "model.pb"
        export = subprocess.run(
            cmd,
            cwd=ROOT,
            env={**os.environ, "CPSAT_EXPORT_ONLY": "1", "CPSAT_EXPORT_MODEL": str(path)},
            capture_output=True,
            text=True,
        )
        require("CP-SAT export-only" in export.stderr, export.stderr)
        source = cp_model_pb2.CpModelProto.FromString(model)
        if case == "sorted":
            # The archived control capped clocks at greedy + 15. Accept only
            # wider intervals here. checked_floor_export checks every other
            # field against the source and the one additional floor row.
            current = cp_model_pb2.CpModelProto.FromString(path.read_bytes())
            for old, new in zip(source.variables, current.variables, strict=True):
                if old.domain != new.domain:
                    require(
                        len(new.domain) == 2 and new.domain[0] <= old.domain[0] and old.domain[-1] <= new.domain[-1],
                        "sorted clock domain did not relax",
                    )
                    old.domain[:] = new.domain
        checked_floor_export(source, path, makespan_index(source), result["source_floor"]["floor"])
        with (work / "log.txt").open("w") as log:
            subprocess.run(
                cmd,
                check=True,
                stdout=log,
                stderr=subprocess.STDOUT,
                cwd=ROOT,
                env={**os.environ, "CPSAT_REPLAY_DIR": str(work)},
            )
        report[identity] = check_tape(work, case, json.loads(values), result["upper"])
        report[identity]["runs"] = [name]
    if args.solver_output is None:
        study = Path(__file__).resolve().parent
        archived = json.loads((study / "floor-decision-results.json").read_bytes())
        require(report == archived["physical"], "physical replay differs from the archived receipt")
    (out / "receipt.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
