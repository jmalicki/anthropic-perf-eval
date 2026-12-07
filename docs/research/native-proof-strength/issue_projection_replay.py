"""Regenerate the affine-select fixture and physically replay the projected schedules."""

import argparse
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path

from endpoint import require
from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import replay

HERE = Path(__file__).resolve().parent


def generate_model(options, path):
    os.environ["CPSAT_EXPORT_MODEL"] = str(path)
    os.environ["CPSAT_EXPORT_ONLY"] = "1"
    try:
        build_kernel_with_args(**options)
    except (RuntimeError, ValueError) as error:
        if "CP-SAT export-only" not in str(error):
            raise
    else:
        raise ValueError("expected export-only stopping point")
    finally:
        del os.environ["CPSAT_EXPORT_MODEL"]
        del os.environ["CPSAT_EXPORT_ONLY"]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("output", type=Path)
    ap.add_argument("--export-only", action="store_true", help="write the two solver inputs and stop")
    ap.add_argument("--search-output", type=Path, help="replay a fresh search instead of the archived assignments")
    args = ap.parse_args()
    out = args.output.resolve()
    out.mkdir()
    inputs = json.loads((HERE / "issue-projection-input.json").read_bytes())
    models = {}
    for arm in ("fixed", "open"):
        options = dict(inputs["compiler_options"], cpsat_boolean_select_fma=arm == "open")
        path = out / f"{arm}.pb"
        generate_model(options, path)
        require(sha256(path.read_bytes()).hexdigest() == inputs["models"][arm], "regenerated source differs")
        models[arm] = path
    if args.export_only:
        return
    if args.search_output:
        report = json.loads((args.search_output / "report.json").read_bytes())
        assignments = {
            name: (args.search_output / f"{name}.assignment.json").read_bytes()
            for name in report["arms"]
            if "assignment_sha256" in report["arms"][name]
        }
    else:
        report = json.loads((HERE / "issue-projection-results.json").read_bytes())["search"]
        with gzip.open(HERE / "issue-projection-assignments.json.gz", "rt") as stream:
            assignments = {name: json.dumps(values).encode() for name, values in json.load(stream).items()}
    physical = {}
    require("fixed" in assignments, "expected original-instruction witness")
    for name in sorted(assignments, key=lambda k: k != "fixed"):
        assignment = assignments[name]
        record = report["arms"][name]
        source = "fixed" if name == "fixed" else "open"
        work = out / name
        work.mkdir()
        require(sha256(assignment).hexdigest() == record["assignment_sha256"], "assignment differs from search")
        require(record["source_sha256"] == inputs["models"][source], "search used another model")
        (work / "model.pb").write_bytes(models[source].read_bytes())
        (work / "solution.json").write_bytes(assignment)
        options = dict(
            inputs["compiler_options"],
            cpsat_boolean_select_fma=source == "open",
            output_json=str(work / "schedule.json"),
        )
        os.environ["CPSAT_REPLAY_DIR"] = str(work)
        try:
            instructions, _ = build_kernel_with_args(**options)
        finally:
            del os.environ["CPSAT_REPLAY_DIR"]
        kernel = work / "kernel.json"
        save_kernel_to_json(
            instructions,
            str(kernel),
            options["forest_height"],
            options["batch_size"],
            options["rounds"],
            123,
            values_only=options["values_only"],
        )
        sample = replay(kernel, work / "schedule.json")
        schedule = json.loads((work / "schedule.json").read_bytes())
        require(
            len(instructions) == sample["cycles"] == schedule["total_cycles"] == record["makespan"],
            "physical makespan differs",
        )
        if name == "fixed":
            originals = {op["dest"] for op in schedule["ssa_ops"] if op["opcode"] == "vselect"}
        choices = sum(op["opcode"] == "multiply_add" and op.get("dest") in originals for op in schedule["ssa_ops"])
        physical[name] = dict(
            cycles=sample["cycles"],
            selected_fmas=choices,
            peak_live_words=schedule["peak_live_words"],
            tape_sha256=sha256(kernel.read_bytes()).hexdigest(),
            replay=sample,
        )
    if not args.search_output:
        published = json.loads((HERE / "issue-projection-results.json").read_bytes())["physical"]
        require(physical == published, "physical replay differs from archived evidence")
    (out / "physical.json").write_text(json.dumps(physical, indent=2) + "\n")


if __name__ == "__main__":
    main()
