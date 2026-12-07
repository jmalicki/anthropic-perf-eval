"""Replay the seven-tick startup and ten-tick drain with one source mode assignment."""

import argparse
import gzip
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path

from ortools.sat.python import cp_model

import k5_reverse as tail

HERE = Path(__file__).resolve().parent
HEAD = HERE.parent / "native-k5-startup"
SOURCE = HERE.parent / "native-proof-strength/native-control.pb.gz"
ARCHIVE = HERE / "joined-w7-w10.json.gz"


def load_startup():
    spec = spec_from_file_location("native_joint_startup", HEAD / "study.py")
    tail.require(spec is not None and spec.loader is not None, "missing startup projector")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    receipt = HEAD / "w7-witness.json.gz"
    symbols, values = module.read_hint(receipt, 7)
    source = module.build(7, True, True)[1]
    resources, loads = module.calendar(source, symbols, 7, values)
    return symbols, values, resources, loads, source[-1]


def setup(startup=None):
    head_symbols, head_values, head_use, head_work, tasks = load_startup() if startup is None else startup
    raw = tail.read_model(SOURCE)
    model, _, *data = tail.build(raw, 10, (HERE / "k5-reverse-zero-seed.json").read_bytes())
    prior = json.loads(gzip.decompress((HERE / "k5-reverse-w10-zero-witness.json.gz").read_bytes()))
    tail.require(tail.replay(model, data, prior["assignment"]) == prior["calendar"], "reference drain changed")
    symbols, charged, *_ = data
    for (job, tick), event in head_symbols["issues"].items():
        engine, _, guard = tasks[job]
        if engine == "cumul_valu" and guard in charged and head_values[event.index]:
            head_work[tick] += 8
    tail.require(head_work == [8, 9, 55, 60, 59, 60, 60], "startup counted work differs")
    shared = head_symbols["guards"].keys() & symbols["guards"].keys()
    fixed = {symbols["guards"][i].index: head_values[head_symbols["guards"][i].index] for i in sorted(shared)}
    for event in symbols["issues"].values():
        if prior["assignment"][event.index]:
            tail.require(event.index not in fixed, "drain issue aliases an original mode bit")
            fixed[event.index] = 1
    model.clear_hints()
    return model, data, prior["assignment"], fixed, head_use, sha256(raw).hexdigest(), len(shared)


def checked_report(model, data, values, fixed, head_use, digest, guard_count):
    tail.require(all(values[i] == value for i, value in fixed.items()), "an endpoint or shared mode changed")
    calendar = tail.replay(model, data, values)
    tail.require(
        (calendar["X"], calendar["actual_drain_weight"], calendar["actual_middle_weight"]) == (0, 64, 420),
        "drain lost counted work",
    )
    head_vectors = sum(tick["cumul_valu"] for tick in head_use)
    last_vectors = sum(row["core_valu"] for row in calendar["calendar"])
    middle_vectors = 6 * (882 - len(head_use) - len(calendar["calendar"]))
    # Every global middle tick needs six counted VALUs under K=5. The
    # projected endpoint calendars therefore need this many total shifts.
    shifts = 6177 + len(calendar["selected_charged_mode_ids"]) - head_vectors - last_vectors - middle_vectors
    tail.require(shifts == 910, "unexpected joined endpoint vector balance")
    return {
        "source_sha256": digest,
        "shared_original_guards": guard_count,
        "preserved_tail_issues": len(fixed) - guard_count,
        "required_total_shifts": shifts,
        "head_usage": head_use,
        "calendar": calendar,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--solve-output", type=Path, help="run a fresh two-unit solve into a new archive")
    args = parser.parse_args()
    model, data, prior, fixed, head_use, digest, shared = setup()
    if args.solve_output is None:
        archived = json.loads(gzip.decompress(ARCHIVE.read_bytes()))
        report = checked_report(model, data, archived["assignment"], fixed, head_use, digest, shared)
        tail.require(report == archived["report"], "joined witness report differs")
        print(json.dumps(report))
        return

    for i, value in sorted(fixed.items()):
        model.add(model.get_int_var_from_proto_index(i) == value)
    for i, value in enumerate(prior):
        model.add_hint(model.get_int_var_from_proto_index(i), fixed.get(i, value))
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.linearization_level = 2
    p.max_deterministic_time = 2
    status = solver.solve(model)
    response = solver.response_proto
    print(json.dumps({"status": solver.status_name(status), "deterministic_time": response.deterministic_time}))
    if not response.solution:
        return
    values = list(response.solution)
    report = checked_report(model, data, values, fixed, head_use, digest, shared)
    archive = {"report": report, "assignment": values, "deterministic_time": response.deterministic_time}
    with args.solve_output.open("xb") as stream:
        stream.write(gzip.compress(json.dumps(archive).encode(), mtime=0))


if __name__ == "__main__":
    main()
