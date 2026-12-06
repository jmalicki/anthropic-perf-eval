"""Rebuild full-tape dispatch targets and fuse adjacent native register cases."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from dataclasses import asdict, replace
import gzip
from hashlib import sha256
import json
from pathlib import Path
import random

import problem
from scripts.inspect_schedule import slot_effects
from scripts.research.dispatch_rungs import list_schedule
from solver.control_dispatch.fusion import fuse_register_cases
from upstream.tests import frozen_problem

BASE = "17a1209841e0120f6c3b944a7927b726bb9a8c34907cb2c500ecc9ca2e1e881b"
TRIAL = "d2562407743dcb50315d76678710c9ba53e04f334489afedcb2d58137942ee9a"
CAPS = problem.SLOT_LIMITS
PAIR_CASES = 64


def digest(value):
    return sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def arm_digest(arm):
    fields = asdict(arm)
    del fields["name"]
    return sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def read_pinned(path, sha):
    raw = path.read_bytes()
    if raw.startswith(b"\x1f\x8b"):
        raw = gzip.decompress(raw)
    if sha256(raw).hexdigest() != sha:
        raise ValueError(f"unexpected source digest for {path}")
    return json.loads(raw)


def slots(bundles):
    for bundle in bundles:
        for engine, operations in bundle.items():
            for slot in operations:
                yield engine, slot


def access(engine, slot):
    if engine == "flow" and slot[0] in ("jump_indirect", "jump"):
        return ({slot[1]} if slot[0] == "jump_indirect" else set()), set()
    writes, reads = slot_effects(engine, slot)
    words = lambda spans: {word for base, width in spans for word in range(base, base + width)}
    return words(reads), words(writes)


def straight_exterior(code):
    for engine, slot in slots(code):
        if engine == "flow" and slot[0] not in ("add_imm", "select", "vselect"):
            raise ValueError("absolute PC in unchanged exterior")


def live_at_entry(code):
    seen, live = set(), set()
    for bundle in code:
        written = set()
        for engine, slot in slots([bundle]):
            reads, writes = access(engine, slot)
            live.update(reads - seen)
            written.update(writes)
        seen.update(written)
    return live


def discover(trial, receipt):
    cut = receipt["cut"]
    entry = next(pc for pc in range(cut, len(trial)) if trial[pc].get("flow"))
    assert trial[entry]["flow"][0][0] == "jump_indirect"
    first = entry + 1
    old_bases = [first + PAIR_CASES * i for i in range(4)]
    end = first + PAIR_CASES * len(old_bases)
    families = [trial[pc : pc + PAIR_CASES] for pc in old_bases]
    targets = [trial[entry]["flow"][0][1]] + [family[0]["flow"][0][1] for family in families[:-1]]
    exits = [("jump_indirect", r) for r in targets[1:]] + [("jump", end)]
    for family, jump in zip(families, exits, strict=True):
        assert len(family) == PAIR_CASES and all(
            set(case) == {"alu", "flow"} and len(case["alu"]) == 6 and [tuple(s) for s in case["flow"]] == [jump]
            for case in family
        )

    raw_key = receipt["scratch_bases"]["key"]
    mask_reg = receipt["scratch_bases"]["scalars"] + 1
    mask_tick = next(
        pc
        for pc in range(cut, entry)
        if any(s[0] == "&" and s[2] == raw_key and s[3] == mask_reg for s in trial[pc].get("alu", ()))
    )
    keep = trial[:mask_tick]
    suffix = trial[end:]
    straight_exterior(keep)
    straight_exterior(suffix)
    mask_definition = None
    for engine, slot in slots(keep):
        if mask_reg in access(engine, slot)[1]:
            mask_definition = engine, tuple(slot)
    assert mask_definition == ("load", ("const", mask_reg, 7))
    masks = trial[mask_tick]["alu"]
    key_by_lane = {source - raw_key: dst for op, dst, source, mask in masks if op == "&" and mask == mask_reg}
    assert len(masks) == 8 and key_by_lane.keys() == set(range(8))
    keys = [key_by_lane[lane] for lane in range(8)]
    assert len(set(keys)) == len(keys)
    replaced = trial[mask_tick:entry]
    assert {e for e, _ in slots(replaced)} <= {"alu", "load"}
    bases = {}
    for engine, slot in slots(replaced):
        if engine == "load":
            kind, dst, constant = slot
            assert kind == "const" and constant not in bases
            bases[constant] = dst
    assert bases.keys() == set(old_bases)
    temporary = set().union(*(access(e, s)[1] for e, s in slots(replaced))) - set(keys)
    case_inputs = set()
    case_outputs = set()
    for family in families:
        per_case_writes = set()
        for case in family:
            reads, writes = map(
                lambda i: set().union(*(access(e, s)[i] for e, s in slots([case]) if e != "flow")), (0, 1)
            )
            case_inputs.update(reads)
            if not per_case_writes:
                per_case_writes = writes
            assert writes == per_case_writes
        assert case_outputs.isdisjoint(per_case_writes)
        case_outputs.update(per_case_writes)
    assert case_outputs.isdisjoint(case_inputs)
    assert temporary.isdisjoint(case_inputs | case_outputs | live_at_entry(suffix))
    assert max(temporary | set(keys) | case_inputs | case_outputs) < problem.SCRATCH_SIZE
    return dict(
        keep=keep,
        masks=masks,
        suffix=suffix,
        raw_key=raw_key,
        mask_reg=mask_reg,
        keys=keys,
        temporary=temporary,
        families=families,
        old_bases=old_bases,
        base_regs=[bases[b] for b in old_bases],
        targets=targets,
        replaced=replaced,
        case_inputs=case_inputs,
        case_outputs=case_outputs,
    )


def build_targets(info, width, first_case):
    keys, n = info["keys"], len(info["keys"]) // width
    bases = info["base_regs"][:n]
    targets = info["targets"][:n]
    free = sorted(info["temporary"] - set(bases) - set(targets))
    shifts = {amount: word for amount, word in zip(range(3, width * 3, 3), [*targets, *free][: width - 1], strict=True)}
    shifted_words = iter(word for word in free if word not in shifts.values())
    operations = [("alu", tuple(slot)) for slot in info["masks"]]
    operations.extend(("load", ("const", addr, amount)) for amount, addr in shifts.items())
    operations.extend(("load", ("const", word, first_case + (8**width) * i)) for i, word in enumerate(bases))
    groups = []
    for family, base_word in enumerate(bases):
        digits = keys[width * family : width * (family + 1)]
        parts = []
        for offset, key_word in enumerate(digits[:-1]):
            word = next(shifted_words)
            operations.append(("alu", ("<<", word, key_word, shifts[3 * (width - 1 - offset)])))
            parts.append(word)
        operations.append(("alu", ("+", base_word, base_word, digits[-1])))
        parts.append(base_word)
        groups.append(parts)
    for parts, result in zip(groups, targets, strict=True):
        while len(parts) > 1:
            merged = []
            for left, right in zip(parts[::2], parts[1::2], strict=True):
                out = result if len(parts) == 2 else left
                operations.append(("alu", ("+", out, left, right)))
                merged.append(out)
            parts = merged
    calendar = list_schedule(operations)
    calendar.append({"flow": [("jump_indirect", targets[0])]})
    return calendar, targets


def verify_targets(info, setup, targets, bases, width):
    import z3

    raw = {info["raw_key"] + i: z3.BitVec(f"raw_key_{i}", 32) for i in range(8)}
    regs = raw | {info["mask_reg"]: z3.BitVecVal(7, 32)}
    for bundle in setup:
        updates = {}
        for engine, slot in slots([bundle]):
            op, *args = slot
            if engine == "flow":
                assert op == "jump_indirect"
                continue
            dest = args[0]
            if op == "const":
                result = z3.BitVecVal(args[1], 32)
            else:
                left, right = (regs[word] for word in args[1:])
                result = {"+": lambda: left + right, "&": lambda: left & right, "<<": lambda: left << right}[op]()
            assert dest not in updates
            updates[dest] = result
        regs.update(updates)
    claims = []
    for i, (target, base) in enumerate(zip(targets, bases, strict=True)):
        digits = [z3.Extract(2, 0, raw[info["raw_key"] + j]) for j in range(i * width, (i + 1) * width)]
        claims.append(regs[target] == base + z3.ZeroExt(32 - width * 3, z3.Concat(*digits)))
    proof = z3.SolverFor("QF_BV")
    proof.add(z3.Not(z3.And(claims)))
    if proof.check() != z3.unsat:
        raise ValueError("concrete target setup differs from the source key order")
    return len(claims)


def relink(info, width):
    provisional, _ = build_targets(info, width, 0)
    first_case = len(info["keep"]) + len(provisional)
    setup, targets = build_targets(info, width, first_case)
    assert len(setup) == len(provisional)
    length = 8**width
    bases = [first_case + length * i for i in range(len(targets))]
    end = first_case + length * len(bases)
    target_checks = verify_targets(info, setup, targets, bases, width)
    original_target_checks = verify_targets(info, info["replaced"], info["targets"], info["old_bases"], 2)
    assert set(targets).isdisjoint(info["case_outputs"])
    new = info["keep"] + setup
    for i in range(len(targets)):
        jump = ("jump_indirect", targets[i + 1]) if i + 1 < len(targets) else ("jump", end)
        if width == 2:
            new.extend({"alu": case["alu"], "flow": [jump]} for case in info["families"][i])
        else:
            first, second = info["families"][2 * i : 2 * i + 2]
            cases = fuse_register_cases(first, second, next_jump=jump, scratch_access=access, capacity=CAPS)
            for key, case in enumerate(cases):
                a, b = divmod(key, PAIR_CASES)
                assert case == {"alu": first[a]["alu"] + second[b]["alu"], "flow": [jump]}
            new.extend(cases)
        assert len(new) == bases[i] + length

    changed = set().union(*(access(e, s)[1] for e, s in slots(setup))) - set(info["keys"])
    assert changed <= info["temporary"]
    assert changed.isdisjoint(info["case_inputs"] | info["case_outputs"] | live_at_entry(info["suffix"]))
    new.extend(info["suffix"])
    assert all(len(sequence) <= CAPS[e] for b in new for e, sequence in b.items())
    return new, dict(
        width=width,
        setup_bundles=len(setup),
        setup_issues=dict(Counter(e for e, _ in slots(setup))),
        case_bases=bases,
        case_count=length * len(bases),
        path_cases=len(bases),
        verified_target_expressions=target_checks,
        verified_old_target_expressions=original_target_checks,
        changed_scratch_words=sorted(changed),
        suffix_live_words=len(live_at_entry(info["suffix"])),
        static_bundles=len(new),
        tape_sha256=digest(new),
    )


def replay(tapes, case_bases, case_spans):
    result = []
    for model in (problem, frozen_problem):
        for seed in (0, 1, 67, 123, 9241):
            rng = random.Random(seed)
            tree = model.Tree(10, [rng.getrandbits(30) for _ in range(2047)])
            values = model.Input([0] * 256, [rng.getrandbits(30) for _ in range(256)], 16)
            memory = model.build_mem_image(tree, values)
            reference = list(frozen_problem.reference_kernel2(memory.copy()))[-1]
            initial_values = memory[6]
            common_memory = None
            for arm, tape in tapes.items():
                counts, path = Counter(), []

                class Trace(model.Machine):
                    def step(self, bundle, core):
                        pc = core.pc - 1
                        counts.update({e: len(ss) for e, ss in bundle.items()})
                        for start in case_bases[arm]:
                            if start <= pc < start + case_spans[arm]:
                                path.append((start, pc - start))
                        super().step(bundle, core)

                vm = Trace(memory.copy(), tape, model.DebugInfo({}))
                vm.enable_debug = vm.enable_pause = False
                vm.run()
                assert vm.mem[: initial_values - 256] == memory[: initial_values - 256]
                assert vm.mem[initial_values + 256 :] == memory[initial_values + 256 :]
                assert vm.mem[initial_values : initial_values + 256] == reference[initial_values : initial_values + 256]
                if common_memory is None:
                    common_memory = vm.mem
                assert common_memory == vm.mem
                assert [start for start, _ in path] == case_bases[arm]
                result.append(
                    dict(arm=arm, abi=model.__name__, seed=seed, cycles=vm.cycle, issues=dict(counts), path=path)
                )
    return result


def boundary_study():
    from importlib.util import module_from_spec, spec_from_file_location
    import sys

    path = Path(__file__).resolve().parents[2] / "docs/research/native-dispatch-boundary-schedule/study.py"
    spec = spec_from_file_location("native_dispatch_boundary_study", path)
    if spec is None or spec.loader is None:
        raise ValueError("missing pinned boundary study")
    module = module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def replacement_stages(study, old, code, mask, bases, span):
    """Replace the source arithmetic and dispatch issues, keeping every mapped exterior issue."""
    start = next(i for i, stage in enumerate(old) if any(op.pc_base == mask for op in stage))
    stop = 1 + max(i for i, stage in enumerate(old) if any(op.key.startswith("family_") for op in stage))
    setup = [
        [
            replace(study.issue(f"dwide_{pc}_{engine}_{i}", engine, slot), pc_base=pc)
            for engine, i, slot in study.all_slots(code[pc])
        ]
        for pc in range(mask, bases[0])
    ]
    for j, base in enumerate(bases):
        reads, writes = set(), set()
        first = code[base]
        per_case = Counter(e for e, _ in slots([first]))
        for case in code[base : base + span]:
            assert Counter(e for e, _ in slots([case])) == per_case
            assert case["flow"] == first["flow"]
            for engine, slot in slots([case]):
                used, defined = access(engine, slot)
                reads.update(used)
                writes.update(defined)
        assert set(per_case) == {"alu", "flow"}
        setup.append(
            [
                study.Issue(
                    f"family_{j}",
                    tuple(sorted(per_case.items())),
                    frozenset(reads),
                    frozenset(writes),
                    "",
                    (),
                    pc_base=base,
                )
            ]
        )
    return old[:start] + setup + old[stop:]


def emit_regional(info, original, source, regions, dates, finish, begin, end, bases, span, width):
    """Relocate the solved dispatch region, duplicating common work onto each case."""
    if width is None:
        calendar = [{} for _ in range(finish)]
        for op, tick in zip(regions, dates, strict=True):
            calendar[tick].setdefault(op.engine, []).append(op.slot)
        assert all(calendar)
        return original[:begin] + calendar + original[end:]
    calendar, key_setup = ([{} for _ in range(finish)] for _ in range(2))
    families, entry = {}, None
    for op, tick in zip(regions, dates, strict=True):
        if op.key.startswith("family_"):
            families[tick] = op.pc_base
        elif op.engine == "flow" and op.slot[0] == "jump_indirect":
            entry = tick
    assert entry is not None
    assert sorted(families) == list(range(entry + 1, entry + 1 + len(bases)))
    assert [families[tick] for tick in sorted(families)] == bases
    new_bases = [begin + entry + 1 + span * i for i in range(len(bases))]
    target_map = dict(zip(bases, new_bases, strict=True))
    relocated = set()
    mask = len(info["keep"])
    for op, tick in zip(regions, dates, strict=True):
        if op.key.startswith("family_"):
            continue
        slot = op.slot
        if op.pc_base is not None and op.engine == "load" and slot[0] == "const" and slot[-1] in target_map:
            relocated.add(slot[-1])
            slot = (*slot[:-1], target_map[slot[-1]])
        if op.pc_base is not None and op.pc_base >= mask:
            key_setup[tick].setdefault(op.engine, []).append(slot)
        calendar[tick].setdefault(op.engine, []).append(slot)
    assert relocated == set(bases)
    assert all(calendar[t] for t in range(finish) if t not in families)

    targets = [calendar[entry]["flow"][0][1]]
    targets.extend(source[base]["flow"][0][1] for base in bases[:-1])
    verify_targets(info, key_setup, targets, new_bases, width)
    cases = []
    for tick, base in sorted(families.items()):
        for body in source[base : base + span]:
            case = {e: [tuple(s) for s in ss] for e, ss in body.items()}
            if case["flow"][0] == ("jump", bases[-1] + span):
                case["flow"] = [("jump", new_bases[-1] + span)]
            for e, ss in calendar[tick].items():
                case.setdefault(e, []).extend(ss)
            assert all(len(ss) <= CAPS[e] for e, ss in case.items())
            cases.append(case)
    return original[:begin] + calendar[: entry + 1] + cases + calendar[entry + 1 + len(bases) :] + original[end:]


def fixed_entry_windows(arm, entry, horizon):
    """Try an independently checkable interval overload for each possible entry tick."""
    from solver.control_dispatch.boundary import longest

    edges = arm.graph.edges
    head = longest(edges, arm.release)
    tail = longest(edges, arm.tail, reverse=True)
    rows = []
    for tick in range(head[entry], horizon - tail[entry] + 1):
        release, latest = list(head), list(tail)
        release[entry] = tick
        latest[entry] = horizon - tick
        lo = longest(edges, release)
        hi = [horizon - x for x in longest(edges, latest, reverse=True)]
        impossible = next((i for i, (a, b) in enumerate(zip(lo, hi, strict=True)) if a > b), None)
        if impossible is not None:
            rows.append(
                dict(entry=tick, conflict=arm.names[impossible], earliest=lo[impossible], latest=hi[impossible])
            )
            continue
        best = None
        groups = defaultdict(list)
        for key, a, b, demand in zip(arm.names, lo, hi, arm.graph.demands, strict=True):
            for engine, units in demand:
                groups[engine].append((a, b, units, key))
        for engine, group in groups.items():
            cap = CAPS[engine]
            for a in {item[0] for item in group}:
                eligible = [item for item in group if item[0] >= a]
                for b in {item[1] for item in eligible}:
                    forced = [(u, k) for _, finish, u, k in eligible if finish <= b]
                    total = sum(u for u, _ in forced)
                    excess = total - cap * (b - a + 1)
                    if excess > 0 and (best is None or excess > best["excess"]):
                        best = dict(
                            engine=engine,
                            begin=a,
                            end_inclusive=b,
                            excess=excess,
                            capacity=cap,
                            demand=total,
                            forced=forced,
                        )
        rows.append(dict(entry=tick, overload=best))
    return rows


def cutoff_width4(info, arm, region, source, original, bases, span, begin, end, out):
    from solver.control_dispatch.boundary import solve_region
    from solver.control_dispatch.order_encoding import decide_slots

    horizon = 33
    (entry,) = [i for i, op in enumerate(region) if op.engine == "flow" and op.slot[0] == "jump_indirect"]
    energy = fixed_entry_windows(arm, entry, horizon)
    print(
        json.dumps(
            {
                "cutoff": horizon,
                "entries": [[row["entry"], row.get("conflict") or bool(row.get("overload"))] for row in energy],
            }
        ),
        flush=True,
    )
    solved = []
    # The existing optimizer accepts a fixed horizon. Clip its heuristic hint
    # here since the serial calendar cannot itself fit that horizon.
    arm = replace(arm, hint=tuple(min(t, horizon - 1) for t in arm.hint))
    for budget in (2, 8):
        result, dates = solve_region([arm], CAPS, horizon=horizon, budget=budget, fixed=arm.name, metrics=True)
        result["budget"] = budget
        solved.append(result)
        print(
            json.dumps(
                {
                    "cutoff": horizon,
                    "budget": budget,
                    "status": result["status"],
                    "region": result["cycles"],
                    "deterministic_time": result["deterministic_time"],
                }
            ),
            flush=True,
        )
        if dates is not None:
            emitted = emit_regional(info, original, source, region, dates, result["cycles"], begin, end, bases, span, 4)
            actual_bases = [begin + dates[entry] + 1 + i * span for i in range(len(bases))]
            actual = replay(
                {"original": original, "selected": emitted},
                {"original": [], "selected": actual_bases},
                {"original": 0, "selected": span},
            )
            witnesses = [row for row in actual if row["arm"] == "selected"]
            expected = len(original) - (end - begin) + result["cycles"]
            assert all(row["cycles"] == expected for row in witnesses)
            result.update(total_cycles=expected, replays=witnesses, tape_sha256=digest(emitted))
            (out / "regional-width4-cutoff.json").write_text(json.dumps(emitted, separators=(",", ":")))
            break
        if result["status"] == "INFEASIBLE" or all(row.get("overload") or row.get("conflict") for row in energy):
            break
    decisions = []
    for limit in (horizon, horizon + 1):
        decision, clocks = decide_slots(arm, CAPS, horizon=limit, budget=2)
        if clocks is not None:
            finish = max(t + tail for t, tail in zip(clocks, arm.tail, strict=True))
            emitted = emit_regional(info, original, source, region, clocks, finish, begin, end, bases, span, 4)
            addresses = [begin + clocks[entry] + 1 + i * span for i in range(len(bases))]
            witnesses = replay(
                {"original": original, "selected": emitted},
                {"original": [], "selected": addresses},
                {"original": 0, "selected": span},
            )
            decision.update(tape_sha256=digest(emitted), replays=[r for r in witnesses if r["arm"] == "selected"])
            assert all(r["cycles"] == len(original) - (end - begin) + finish for r in decision["replays"])
        decisions.append(decision)
    return dict(horizon=horizon, entry_windows=energy, solved=solved, slot_decisions=decisions)


def regional(study, info, tapes, bases, spans, placement, out, *, cutoff):
    from solver.control_dispatch.boundary import bounds, check, solve_region

    begin, end = 845, 874
    original, retained = (tapes[name] for name in ("original", "retained"))
    proved_memory = study.old_addresses(original)
    orig = study.assign_memory(study.original_stages(original), proved_memory, placement)
    prior, _, _, _ = study.trial_stages(original, retained, placement, retained=True)
    matched = {"original": orig, "retained": study.assign_memory(prior, proved_memory, placement)}
    for name in ("width2", "width4"):
        replacement = replacement_stages(study, prior, tapes[name], len(info["keep"]), bases[name], spans[name])
        matched[name] = study.assign_memory(replacement, proved_memory, placement)
    arms, regions, sources = [], {}, {}
    exterior = orig[:begin] + orig[end:]
    for name, stages in matched.items():
        stop = end + len(stages) - len(orig)
        exterior_arm = stages[:begin] + stages[stop:]
        for expected, candidate in zip(exterior, exterior_arm, strict=True):
            assert [(op.engine, op.slot) for op in expected] == [(op.engine, op.slot) for op in candidate]
        arm, region, crossing = study.graph(stages, begin=begin, split_end=stop, name=name)
        arms.append(arm)
        regions[name] = region
        check(arm, arm.hint, stop - begin, study.CAPS)
        floor = bounds(arm, study.CAPS)
        sources[name] = dict(
            arm_sha256=arm_digest(arm),
            seed_cycles=stop - begin,
            floor=floor,
            boundary_edges=crossing,
            tight_path=study.critical_path(arm),
            single_tick_overloads=study.single_tick_overloads(arm, floor["precedence"], begin),
        )

    results = []
    horizon = max(source["seed_cycles"] for source in sources.values())
    widths = {"original": None, "retained": 2, "width2": 2, "width4": 4}
    for fixed in ("original", "retained", "width2", "width4", None):
        result, dates = solve_region(arms, study.CAPS, horizon=horizon, budget=2, fixed=fixed, metrics=True)
        if dates is not None:
            chosen = result["selected"]
            width = widths[chosen]
            emitted = emit_regional(
                info,
                original,
                tapes[chosen],
                regions[chosen],
                dates,
                result["cycles"],
                begin,
                end,
                bases[chosen],
                spans[chosen],
                width,
            )
            expected = len(original) - (end - begin) + result["cycles"]
            # Identify actual linked case bases from the solved entry. Full replay
            # checks all writes and observes one visit to each family in order.
            chosen_bases = []
            if width is not None:
                (entry,) = [
                    tick
                    for op, tick in zip(regions[chosen], dates, strict=True)
                    if op.engine == "flow" and op.slot[0] == "jump_indirect"
                ]
                chosen_bases = [begin + entry + 1 + i * spans[chosen] for i in range(len(bases[chosen]))]
            replay_result = replay(
                {"original": original, "selected": emitted},
                {"original": [], "selected": chosen_bases},
                {"original": 0, "selected": spans[chosen]},
            )
            witnesses = [row for row in replay_result if row["arm"] == "selected"]
            assert all(w["cycles"] == expected for w in witnesses)
            result.update(
                total_cycles=expected,
                tape_sha256=digest(emitted),
                replays=witnesses,
                eligible_case_clocks={
                    op.key: begin + clock
                    for op, clock in zip(regions[chosen], dates, strict=True)
                    if op.pc_base is not None
                },
            )
            file = out / f"regional-{fixed or 'open'}.json"
            file.write_text(json.dumps(emitted, separators=(",", ":")))
        results.append(dict(arm=fixed or "open", **result))
        print(
            json.dumps(
                {
                    "regional": fixed or "open",
                    "chosen": result["selected"],
                    "region": result["cycles"],
                    "bound": result["bound"],
                    "deterministic_time": result["deterministic_time"],
                }
            ),
            flush=True,
        )
    measured = dict(begin=begin, end=end, deterministic_budget=2, horizon=horizon, sources=sources, results=results)
    if cutoff:
        arm = next(arm for arm in arms if arm.name == "width4")
        measured["width4_cutoff"] = cutoff_width4(
            info, arm, regions["width4"], tapes["width4"], original, bases["width4"], spans["width4"], begin, end, out
        )
    return measured


def main():
    if not __debug__:
        raise ValueError("run this evidence checker without disabling assertions")
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("retained", type=Path)
    parser.add_argument("placement", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--regional", action="store_true")
    parser.add_argument("--width4-cutoff", action="store_true")
    args = parser.parse_args()
    original = read_pinned(args.original, BASE)
    retained = read_pinned(args.retained, TRIAL)
    study = boundary_study()
    placement_raw = args.placement.read_bytes()
    placement = json.loads(placement_raw)
    projected = json.dumps(
        {key: placement[key] for key in study.PLACEMENT_FIELDS}, sort_keys=True, separators=(",", ":")
    ).encode()
    if sha256(projected).hexdigest() != study.PLACEMENT:
        raise ValueError("unexpected pinned placement projection")
    info = discover(retained, placement)
    tapes = {"original": original, "retained": retained}
    bases = {"original": [], "retained": info["old_bases"]}
    spans = {"original": 0, "retained": PAIR_CASES}
    arms = {}
    for width in (2, 4):
        name = f"width{width}"
        tapes[name], arms[name] = relink(info, width)
        bases[name] = arms[name]["case_bases"]
        spans[name] = 8**width
    samples = replay(tapes, bases, spans)
    args.out.mkdir()
    for name in arms:
        (args.out / f"{name}.json").write_text(json.dumps(tapes[name], separators=(",", ":")))
    receipt = dict(
        original_sha256=BASE,
        retained_sha256=TRIAL,
        source_placement_sha256=sha256(placement_raw).hexdigest(),
        placement_projection_sha256=study.PLACEMENT,
        arms=arms,
        samples=samples,
    )
    if args.regional or args.width4_cutoff:
        receipt["regional"] = regional(study, info, tapes, bases, spans, placement, args.out, cutoff=args.width4_cutoff)
    (args.out / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
