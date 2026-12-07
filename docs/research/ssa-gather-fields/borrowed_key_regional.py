"""Pinned borrowed-key dispatch regional controls; requires #743 study checkout."""

import argparse
from collections import Counter, defaultdict
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import ModuleType

STUDY_SHA = "1e20d8fdda38de9d0f89fe77655362552e96a0032f42cea4b45546841eaaa383"
RECEIPT_SHA = "694d54e916cd4830986fd9bb102c320420c5b2e4f57784138c51c12d0deae7a2"
BASE_SHA = "d282b6b6b705427dfad2ebf1f29a06e04421fc46de2663552d84b884ebb41213"
TAPE_SHA = (
    "a7c7070b10734a0b04ced5015265eb3a4de618a3af12a7a749d35f7b83c7f080",
    "007845cd0bb04bf1e356a07512aba3385f6a0e911027619bcead79f439dfd8f7",
)


def trial_stages(original, trial, receipt, study, retained=False):
    cut, shift = receipt["cut"], len(trial) - len(original)
    # The four contiguous 64-entry case tables end at the splice's old fixed exit PC.
    exit_pc = cut + shift
    first_case = exit_pc - 4 * 64
    entry_pc = first_case - 1
    if shift != 268 or len(original) != 883:
        raise ValueError("unexpected native dispatch splice layout")
    zero, _, _, pointer, offset = range(receipt["scratch_bases"]["scalars"], receipt["scratch_bases"]["scalars"] + 5)
    table = receipt["scratch_bases"]["table"]
    paid_setup = [
        {"load": [["const", zero, 0], ["const", pointer, 5]]},
        {"load": [["load", pointer, pointer], ["const", zero + 1, 7]]},
        {"load": [["vload", table, pointer]], "flow": [["add_imm", offset, pointer, 8]]},
        {"load": [["vload", table + 8, offset]], "flow": [["add_imm", offset, pointer, 16]]},
        {"load": [["vload", table + 16, offset]]},
    ]
    bootstrap = [{"load": [["const", zero, 0]]}] if retained else paid_setup
    if receipt["table_base_indices_relative"] != 0 or trial[cut : cut + len(bootstrap)] != bootstrap:
        raise ValueError("record-reader bootstrap differs from the pinned input")
    source = study.original_stages(original)
    removed = {tuple(ref) for ref in receipt["removed_source_slots"]}
    output = []
    for tick, stage in enumerate(source):
        if tick == cut:
            for pc in range(cut, first_case):
                output.append(
                    [replace(study.issue(f"d{pc}_{e}_{i}", e, s), pc_base=pc) for e, i, s in study.all_slots(trial[pc])]
                )
            for j in range(4):
                first = first_case + j * 64
                bodies = [
                    [study.issue(f"body{pc}_{e}_{i}", e, s) for e, i, s in study.all_slots(trial[pc])]
                    for pc in range(first, first + 64)
                ]
                writes = [frozenset().union(*(op.writes for op in b)) for b in bodies]
                uses = [Counter(op.engine for op in b) for b in bodies]
                if len(set(writes)) != 1 or any(u != uses[0] for u in uses):
                    raise ValueError("case family varies side effects or slot counts")
                if any(op.engine in ("load", "store") for b in bodies for op in b):
                    raise ValueError("expected scratch-only dynamic cases")
                control = {tuple(trial[pc]["flow"][0]) for pc in range(first, first + 64)}
                if len(control) != 1 or (j == 3 and control != {("jump", exit_pc)}):
                    raise ValueError("case family has unexpected control transfer")
                output.append(
                    [
                        study.Issue(
                            f"family_{j}",
                            tuple(sorted(uses[0].items())),
                            frozenset().union(*(op.reads for b in bodies for op in b)),
                            writes[0],
                            "",
                            (),
                            pc_base=first,
                        )
                    ]
                )
        aligned = trial[tick + shift * (tick >= cut)]
        kept = defaultdict(list)
        for op in stage:
            if op.orig not in removed or (op.engine == "flow" and tick == receipt["child_select_source_tick"]):
                kept[op.engine].append(op)
        if {e: len(a) for e, a in aligned.items() if a} != {e: len(xs) for e, xs in kept.items()}:
            raise ValueError("unexpected native operation-count difference")
        mapped = []
        for e, slots in aligned.items():
            for old, s in zip(kept[e], slots, strict=True):
                mapped.append(old if tuple(s) == old.slot else study.issue(f"edit_{old.key}", e, s, old.orig))
        output.append(mapped)
    return output, entry_pc, first_case, exit_pc


def emit(tape, trial, region, dates, begin, end, exit_pc, finish, alternate):
    """Pack counted ticks and relocate the four dense, single-bundle case tables."""
    calendar = [{} for _ in range(finish)]
    family_ticks = {}
    targets = {}
    entry = None
    for op, tick in zip(region, dates, strict=True):
        if op.key.startswith("family_"):
            family_ticks[tick] = op.pc_base
            continue
        if op.engine == "flow" and op.slot[0] == "jump_indirect":
            entry = tick
        if alternate and op.pc_base is not None and op.engine == "load" and op.slot[0] == "const":
            if exit_pc - 256 <= op.slot[-1] < exit_pc and not (op.slot[-1] - exit_pc) % 64:
                targets[tick, op.slot] = (op.slot[-1] - (exit_pc - 256)) // 64
        calendar[tick].setdefault(op.engine, []).append(op.slot)
    if not alternate:
        if any(not bundle for bundle in calendar):
            raise ValueError("original schedule includes an unmaterialized idle tick")
        return tape[:begin] + calendar + tape[end:]
    if entry is None or sorted(family_ticks) != list(range(entry + 1, entry + 5)) or len(targets) != 4:
        raise ValueError("invalid logical native dispatch calendar")
    case_origin = begin + entry + 1
    new_exit = case_origin + 256
    for tick, bundle in enumerate(calendar):
        if "load" in bundle:
            bundle["load"] = [
                (s[0], s[1], case_origin + 64 * targets[tick, s]) if (tick, s) in targets else s for s in bundle["load"]
            ]
    cases = []
    for tick, first in sorted(family_ticks.items()):
        for bundle in trial[first : first + 64]:
            copied = {e: [tuple(s) for s in slots] for e, slots in bundle.items()}
            if copied["flow"][0] == ("jump", exit_pc):
                copied["flow"] = [("jump", new_exit)]
            for e, slots in calendar[tick].items():
                copied.setdefault(e, []).extend(slots)
            cases.append(copied)
    # Materialize each otherwise-empty executed tick as a value-preserving issue.
    calendar = [
        bundle if bundle or tick in family_ticks else {"flow": [("add_imm", 0, 0, 0)]}
        for tick, bundle in enumerate(calendar)
    ]
    shift = len(trial) - len(tape)
    return tape[:begin] + calendar[: entry + 1] + cases + calendar[entry + 5 :] + trial[end + shift :]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True)
    parser.add_argument("--kernel", type=Path, required=True)
    parser.add_argument("--trial", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--site", type=int, choices=(0, 1), required=True)
    parser.add_argument("--solve", action="store_true")
    args = parser.parse_args()
    root = args.study_root.resolve()
    path = root / "docs/research/native-dispatch-boundary-schedule/study.py"
    source_bytes = path.read_bytes()
    if sha256(source_bytes).hexdigest() != STUDY_SHA:
        raise ValueError("unexpected regional study source")
    sys.path.insert(0, str(root))
    sys.path.insert(0, str(path.parent))
    study = ModuleType("borrowed_key_authenticated_study")
    study.__file__ = str(path)
    sys.modules[study.__name__] = study
    exec(compile(source_bytes, str(path), "exec"), study.__dict__)

    # Local adapters are exact source copies with explicit borrowed-key changes.
    baseline_raw, trial_raw = args.kernel.read_bytes(), args.trial.read_bytes()
    if sha256(baseline_raw).hexdigest() != BASE_SHA or sha256(trial_raw).hexdigest() != TAPE_SHA[args.site]:
        raise ValueError("source tape digest mismatch")
    base = json.loads(baseline_raw)["instrs"]
    trial = json.loads(trial_raw)
    receipt_raw = args.receipt.read_bytes()
    if sha256(receipt_raw).hexdigest() != RECEIPT_SHA:
        raise ValueError("receipt digest mismatch")
    receipt = json.loads(receipt_raw)["entries"][args.site]
    if receipt["tape_sha256"] != TAPE_SHA[args.site]:
        raise ValueError("receipt tape digest mismatch")
    forced, _, _, exit_pc = trial_stages(base, trial, receipt, study)
    memory = study.old_addresses(base)
    a = study.assign_memory(study.original_stages(base), memory, receipt)
    b = study.assign_memory(forced, memory, receipt)
    begin, end = 32, 65
    shift = len(b) - len(a)
    for x, y in zip(a[:begin] + a[end:], b[:begin] + b[end + shift :], strict=True):
        if [(o.engine, o.slot) for o in x] != [(o.engine, o.slot) for o in y]:
            raise ValueError("exterior mismatch")
    arms, regions = [], {}
    for name, stages, stop in (("original", a, end), ("dispatch", b, end + shift)):
        arm, ops, crossing = study.graph(stages, begin=begin, split_end=stop, name=name)
        study.check(arm, arm.hint, stop - begin, study.CAPS)
        arms.append(arm)
        regions[name] = ops
        print(
            json.dumps(
                {
                    "arm": name,
                    "issues": len(ops),
                    "width": stop - begin,
                    "cross": crossing,
                    "floor": study.bounds(arm, study.CAPS),
                }
            ),
            flush=True,
        )
    if not args.solve:
        return
    for fixed in ("original", "dispatch", None):
        result, dates = study.solve_region(
            arms, study.CAPS, horizon=max(end - begin, end + shift - begin), budget=2, fixed=fixed
        )
        if dates:
            tape = emit(
                base,
                trial,
                regions[result["selected"]],
                dates,
                begin,
                end,
                exit_pc,
                result["cycles"],
                result["selected"] == "dispatch",
            )
            result["replays"] = study.replay(base, tape)
            expected = len(base) + result["cycles"] - (end - begin)
            if any(r["cycles"] != expected for r in result["replays"]):
                raise ValueError("physical timing does not match regional calendar")
            result["tape_sha256"] = sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
        print(json.dumps({"solve": fixed or "open", **result}), flush=True)


if __name__ == "__main__":
    main()
