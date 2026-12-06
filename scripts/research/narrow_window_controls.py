"""Matched fixed-calendar and scratch controls for a pinned narrowed tape."""

import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType

BASE_SHA = "d282b6b6b705427dfad2ebf1f29a06e04421fc46de2663552d84b884ebb41213"
TRIAL_SHA = "48f4bd6790aa1fb6b8fa4dff667a1d3d9dc13d0064b10435430c4b3f7484681c"
STUDY_SHA = "1e20d8fdda38de9d0f89fe77655362552e96a0032f42cea4b45546841eaaa383"


def authenticated_study(root):
    path = root / "docs/research/native-dispatch-boundary-schedule/study.py"
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != STUDY_SHA:
        raise ValueError("unexpected regional study")
    sys.path.insert(0, str(root))
    study = ModuleType("narrow_authenticated_study")
    study.__file__ = str(path)
    sys.modules[study.__name__] = study
    exec(compile(raw, str(path), "exec"), study.__dict__)  # noqa: S102 (digest-pinned source)
    return study


def census(study, code):
    live = set()
    rows = []
    for stage in reversed(study.original_stages(code)):
        reads = set().union(*(op.reads for op in stage))
        writes = set().union(*(op.writes for op in stage))
        after = live.copy()
        live = (live - writes) | reads
        rows.append((frozenset(live), len(live | after | writes)))
    return rows[::-1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True)
    parser.add_argument("--kernel", type=Path, required=True)
    parser.add_argument("--original", type=Path, required=True)
    parser.add_argument("--trial", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--solve", action="store_true")
    args = parser.parse_args()
    base_raw, trial_raw = args.kernel.read_bytes(), args.trial.read_bytes()
    if (
        sha256(base_raw).hexdigest() != BASE_SHA
        or sha256(trial_raw).hexdigest() != TRIAL_SHA
    ):
        raise ValueError("unexpected input bytes")
    study = authenticated_study(args.study_root.resolve())
    spec = spec_from_file_location(
        "narrow_scratch_repack", Path(__file__).with_name("scratch_repack.py")
    )
    if spec is None or spec.loader is None:
        raise ValueError("missing project scratch repacker")
    scratch_repack = module_from_spec(spec)
    sys.modules[spec.name] = scratch_repack
    spec.loader.exec_module(scratch_repack)

    base, trial = json.loads(base_raw)["instrs"], json.loads(trial_raw)
    if json.loads(args.original.read_bytes()) != base:
        raise ValueError("exported original differs from pinned kernel")
    original = study.original_stages(base)
    changed, changes = [], Counter()
    for tick, (a, b) in enumerate(zip(base, trial, strict=True)):
        if set(a) != set(b) or any(len(a[e]) != len(b[e]) for e in a):
            raise ValueError("changed issue topology")
        row = []
        for old in original[tick]:
            slot = b[old.engine][old.orig[2]]
            if tuple(slot) == old.slot:
                row.append(old)
            else:
                changes[old.slot[0], slot[0]] += 1
                row.append(study.issue("edit_" + old.key, old.engine, slot, old.orig))
        changed.append(row)
    if changes != Counter(
        {("vload", "load"): 512, ("const", "const"): 2, ("add_imm", "add_imm"): 1}
    ):
        raise ValueError("changed source operations differ")
    live_a, live_b = census(study, base), census(study, trial)
    live = {
        "different_live_sets": sum(
            a[0] != b[0] for a, b in zip(live_a, live_b, strict=True)
        )
    }
    for start, stop in ((0, len(base)), (760, 825)):
        live[f"{start}:{stop}"] = {
            "live_peak": [
                max(len(x[0]) for x in rows[start:stop]) for rows in (live_a, live_b)
            ],
            "live_area": [
                sum(len(x[0]) for x in rows[start:stop]) for rows in (live_a, live_b)
            ],
            "reservation_peak": [
                max(x[1] for x in rows[start:stop]) for rows in (live_a, live_b)
            ],
            "reservation_area": [
                sum(x[1] for x in rows[start:stop]) for rows in (live_a, live_b)
            ],
            "reservation_reduced_ticks": sum(
                y[1] < x[1]
                for x, y in zip(live_a[start:stop], live_b[start:stop], strict=True)
            ),
        }
    repacks = []
    for budget in (1124, 1118):
        for name, code in (("original", base), ("narrow", trial)):
            record = {"arm": name, "budget": budget}
            try:
                tape, cert = scratch_repack.repack(code, budget=budget)
            except ValueError as error:
                if (
                    str(error)
                    != f"Greedy placement failed within the {budget}-word scratch budget"
                ):
                    raise
                record.update(status="not_placed", reason=str(error))
            else:
                replays = study.replay(base, tape)
                record.update(status="placed", certificate=cert, replays=replays)
                if any(r["cycles"] != len(base) for r in replays):
                    raise ValueError("repacked tape changed timing")
            repacks.append(record)
    footprints = study.old_addresses(base)
    stages = [
        study.assign_memory(original, footprints, {}),
        study.assign_memory(changed, footprints, {}),
    ]
    begin, end = 760, 825
    arms, regions = [], {}
    regional = []
    for name, source in zip(("original", "narrow"), stages, strict=True):
        arm, ops, crossing = study.graph(source, begin=begin, split_end=end, name=name)
        study.check(arm, arm.hint, end - begin, study.CAPS)
        arms.append(arm)
        regions[name] = ops
        regional.append(
            {
                "arm": name,
                "issues": len(ops),
                "changed": sum(o.key.startswith("edit_") for o in ops),
                "cross": crossing,
                "floor": study.bounds(arm, study.CAPS),
            }
        )
    solved = []
    if args.solve:
        for fixed in ("original", "narrow", None):
            result, dates = study.solve_region(
                arms, study.CAPS, horizon=end - begin, budget=2, fixed=fixed
            )
            if dates:
                calendar = [{} for _ in range(result["cycles"])]
                for op, tick in zip(regions[result["selected"]], dates, strict=True):
                    calendar[tick].setdefault(op.engine, []).append(op.slot)
                if any(not row for row in calendar):
                    raise ValueError("unmaterialized regional tick")
                source = {"original": base, "narrow": trial}[result["selected"]]
                tape = source[:begin] + calendar + source[end:]
                result["replays"] = study.replay(base, tape)
                expected = len(base) + result["cycles"] - (end - begin)
                if any(r["cycles"] != expected for r in result["replays"]):
                    raise ValueError("regional timing mismatch")
                result["tape_sha256"] = sha256(
                    json.dumps(tape, separators=(",", ":")).encode()
                ).hexdigest()
            solved.append({"solve": fixed or "open", **result})
    receipt = {
        "base_sha256": BASE_SHA,
        "trial_sha256": TRIAL_SHA,
        "study_sha256": STUDY_SHA,
        "changes": [[list(k), v] for k, v in sorted(changes.items())],
        "scratch_census": live,
        "repacking": repacks,
        "regional": regional,
        "solver": solved,
    }
    with args.out.open("x") as out:
        json.dump(receipt, out, sort_keys=True, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()
