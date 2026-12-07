"""Exact late-window control and dispatch activities from the pinned g31 splice."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import random
from typing import Any

from problem import SLOT_LIMITS
from scripts.inspect_schedule import slot_effects
from scripts.research.frame_provenance import bundle_effect
from solver.control_dispatch.boundary import BoundaryArm, bounds, check, longest, solve_region
from solver.control_dispatch.schedule import IssueGraph

BASE = "d282b6b6b705427dfad2ebf1f29a06e04421fc46de2663552d84b884ebb41213"
TRIAL = "4744e3d7be07db9edd2ef2e36aac2977b662d873ccda693cd1c3f96379441acd"
RETAINED_BASE = "17a1209841e0120f6c3b944a7927b726bb9a8c34907cb2c500ecc9ca2e1e881b"
RETAINED_TRIAL = "d2562407743dcb50315d76678710c9ba53e04f334489afedcb2d58137942ee9a"
PLACEMENT = "a2e2eea67890a35ad4f6e9fa8aecb4616e76b2528a3caa6a36a0690bce4bb59a"
PLACEMENT_FIELDS = (
    "cut",
    "removed_source_slots",
    "inserted_child_select_source_tick",
    "scratch_bases",
    "key_bases",
    "key_issue_dates",
    "table_base_indices_relative",
    "kernel_sha256",
    "trial_instrs_sha256",
)
CAPS = {engine: cap for engine, cap in SLOT_LIMITS.items() if engine != "debug"}


@dataclass(frozen=True)
class Issue:
    key: str
    demand: tuple
    reads: frozenset
    writes: frozenset
    engine: str
    slot: tuple
    orig: tuple | None = None
    memory: tuple | None = None
    pc_base: int | None = None


def words(ranges):
    return frozenset(x for base, width in ranges for x in range(base, base + width))


def issue(key, engine, slot, orig=None):
    slot = tuple(slot)
    writes, reads = map(words, slot_effects(engine, list(slot)))
    if engine == "flow" and slot[0] == "jump_indirect":
        reads = frozenset((slot[1],))
    return Issue(key, ((engine, 1),), reads, writes, engine, slot, orig)


def all_slots(bundle):
    return ((e, i, s) for e, slots in bundle.items() for i, s in enumerate(slots))


def original_stages(code):
    return [
        [issue(f"s{tick}_{engine}_{i}", engine, slot, (tick, engine, i)) for engine, i, slot in all_slots(bundle)]
        for tick, bundle in enumerate(code)
    ]


def trial_stages(original, trial, receipt, retained=False):
    cut, shift = receipt["cut"], len(trial) - len(original)
    # The four contiguous 64-entry case tables end at the splice's old fixed exit PC.
    exit_pc = cut + shift
    first_case = exit_pc - 4 * 64
    entry_pc = first_case - 1
    if shift != (268 if retained else 272) or len(original) != 883:
        raise ValueError("unexpected native dispatch splice layout")
    zero, _, _, pointer, offset = range(receipt["scratch_bases"]["scalars"], receipt["scratch_bases"]["scalars"] + 5)
    table = receipt["scratch_bases"]["table"]
    paid_setup = [
        {"load": [["const", zero, 0], ["const", pointer, 5]]},
        {"load": [["load", pointer, pointer]]},
        {"load": [["vload", table, pointer]], "flow": [["add_imm", offset, pointer, 8]]},
        {"load": [["vload", table + 8, offset]], "flow": [["add_imm", offset, pointer, 16]]},
        {"load": [["vload", table + 16, offset]]},
    ]
    bootstrap = [{"load": [["const", zero, 0]]}] if retained else paid_setup
    if receipt["table_base_indices_relative"] != 0 or trial[cut : cut + len(bootstrap)] != bootstrap:
        raise ValueError("record-reader bootstrap differs from the pinned input")
    source = original_stages(original)
    removed = {tuple(ref) for ref in receipt["removed_source_slots"]}
    output = []
    for tick, stage in enumerate(source):
        if tick == cut:
            for pc in range(cut, first_case):
                output.append([replace(issue(f"d{pc}_{e}_{i}", e, s), pc_base=pc) for e, i, s in all_slots(trial[pc])])
            for j in range(4):
                first = first_case + j * 64
                bodies = [
                    [issue(f"body{pc}_{e}_{i}", e, s) for e, i, s in all_slots(trial[pc])]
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
                        Issue(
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
            if op.orig not in removed or (op.engine == "flow" and tick == receipt["inserted_child_select_source_tick"]):
                kept[op.engine].append(op)
        if {e: len(a) for e, a in aligned.items() if a} != {e: len(xs) for e, xs in kept.items()}:
            raise ValueError("unexpected native operation-count difference")
        mapped = []
        for e, slots in aligned.items():
            for old, s in zip(kept[e], slots, strict=True):
                mapped.append(old if tuple(s) == old.slot else issue(f"edit_{old.key}", e, s, old.orig))
        output.append(mapped)
    return output, entry_pc, first_case, exit_pc


def is_memory(op):
    return op.engine == "store" or (op.engine == "load" and op.slot[0] != "const")


def old_addresses(code):
    path = Path(__file__).resolve().parents[1] / "scatter-alias-retiming" / "source_frame.py"
    spec = spec_from_file_location("native_dispatch_source_frame", path)
    if spec is None or spec.loader is None:
        raise ValueError("unable to load the existing source memory proof")
    frame = module_from_spec(spec)
    spec.loader.exec_module(frame)
    footprints = defaultdict(set)
    for header in (7, 8):

        def observe(tick, scratch, memory):
            for engine, index, slot in all_slots(code[tick]):
                if engine == "store" or (engine == "load" and slot[0] != "const"):
                    result = bundle_effect({engine: [slot]}, scratch, memory, tick=tick)
                    footprints[tick, engine, index].update(result.stores if engine == "store" else result.reads)

        frame.prove(code, header, observe=observe)
    return footprints


def assign_memory(stages, original, receipt):
    """Reuse original proven address sets only for operations with unmodified address provenance."""
    tainted = set()
    tainted_memory = False
    setup_loads = 0
    result = []
    for stage in stages:
        updates = {}
        new = []
        writes_tainted_memory = tainted_memory
        for op in stage:
            taint = op.key.startswith(("d", "edit_", "family_")) or bool(op.reads & tainted)
            if is_memory(op):
                if op.orig is None:
                    setup_loads += 1
                    if op.engine != "load" or not 1 <= setup_loads <= 4:
                        raise ValueError("unexpected memory effect in inserted fragment")
                    if setup_loads == 1:
                        if op.slot[0] != "load" or op.slot[1] != op.slot[2]:
                            raise ValueError("expected paid indirect header pointer read")
                        footprint = {5}
                    else:
                        if op.slot[0] != "vload":
                            raise ValueError("expected paid record table loads")
                        offset = receipt["table_base_indices_relative"] + (setup_loads - 2) * 8
                        footprint = {i + offset + lane for i in (2054, 2055) for lane in range(8)}
                else:
                    slot = op.slot
                    ptr = slot[1] if op.engine == "store" else slot[2] + (slot[3] if slot[0] == "load_offset" else 0)
                    old = original[op.orig]
                    footprint = None if ptr in tainted or op.key.startswith("edit_") else old
                op = replace(op, memory=("write" if op.engine == "store" else "read", footprint))
                if op.engine == "store":
                    writes_tainted_memory |= taint
                else:
                    taint |= tainted_memory
            for dest in op.writes:
                if dest in updates:
                    raise ValueError("multiple simultaneous physical definitions")
                updates[dest] = taint
            new.append(op)
        tainted.difference_update(updates)
        tainted.update(word for word, value in updates.items() if value)
        tainted_memory = writes_tainted_memory
        result.append(new)
    if setup_loads not in (0, 4):
        raise ValueError("incomplete physical record table load")
    return result


def graph(stages, *, begin, split_end, name):
    jobs = {op.key: op for stage in stages for op in stage}
    source_tick = {op.key: t for t, stage in enumerate(stages) for op in stage}
    if len(jobs) != sum(len(stage) for stage in stages):
        raise ValueError("repeated issue ID")
    region = [op for stage in stages[begin:split_end] for op in stage]
    ids = {op.key: i for i, op in enumerate(region)}
    edges = {}
    release = [0] * len(region)
    tail = [1] * len(region)
    crossings = Counter()
    memory = []
    latest = {}
    readers = defaultdict(set)

    def constrain(a, b, distance, kind):
        if a == b:
            return
        if a in ids and b in ids:
            pair = ids[a], ids[b]
            edges[pair] = max(edges.get(pair, distance), distance)
        elif b in ids and source_tick[a] < begin:
            release[ids[b]] = max(release[ids[b]], source_tick[a] - begin + distance)
            crossings["in_" + kind] += 1
        elif a in ids and source_tick[b] >= split_end:
            tail[ids[a]] = max(tail[ids[a]], distance + split_end - source_tick[b])
            crossings["out_" + kind] += 1

    for stage in stages:
        writes = {}
        for op in stage:
            for word in op.reads:
                if word in latest:
                    constrain(latest[word], op.key, 1, "RAW")
                readers[word].add(op.key)
            for word in op.writes:
                if word in writes:
                    raise ValueError("multiple simultaneous physical definitions")
                writes[word] = op.key
        for word, key in writes.items():
            if word in latest:
                constrain(latest[word], key, 1, "WAW")
            for user in readers.pop(word, ()):
                constrain(user, key, 0, "WAR")
            latest[word] = key
        memory.extend(sorted((op for op in stage if op.memory), key=lambda op: op.memory[0]))

    for i, prior in enumerate(memory):
        kind_a, maybe_a = prior.memory
        for later in memory[i + 1 :]:
            if (prior.key not in ids and later.key not in ids) or kind_a == later.memory[0] == "read":
                continue
            kind_b, maybe_b = later.memory
            if maybe_a is None or maybe_b is None or maybe_a & maybe_b:
                constrain(prior.key, later.key, int(kind_a == "write" and kind_b == "read"), "memory")

    controls = [
        op for op in region if op.engine == "flow" and op.slot[0] == "jump_indirect" or op.key.startswith("family_")
    ]
    for a, b in zip(controls, controls[1:]):
        constrain(a.key, b.key, 1, "case")
        constrain(b.key, a.key, -1, "case")
    arm = BoundaryArm(
        name,
        tuple(ids),
        IssueGraph(tuple(op.demand for op in region), tuple((a, b, v) for (a, b), v in sorted(edges.items()))),
        tuple(release),
        tuple(tail),
        tuple(t - begin for t in (source_tick[op.key] for op in region)),
    )
    return arm, region, crossings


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
    linear = calendar[: entry + 1] + calendar[entry + 5 :]
    if any(not bundle for bundle in linear):
        raise ValueError("dispatch calendar includes an unmaterialized idle tick")
    shift = len(trial) - len(tape)
    return tape[:begin] + calendar[: entry + 1] + cases + calendar[entry + 5 :] + trial[end + shift :]


def replay(source, chosen):
    import problem
    from upstream.tests import frozen_problem

    report = []
    simulators: tuple[Any, ...] = (problem, frozen_problem)
    for simulator in simulators:
        for seed in (0, 67, 123, 9241):
            rng = random.Random(seed)
            t = simulator.Tree(10, [rng.randrange(1 << 30) for _ in range(2047)])
            x = simulator.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
            mem = simulator.build_mem_image(t, x)
            reference = list(mem)
            for _ in simulator.reference_kernel2(reference):
                pass
            baseline = simulator.Machine(mem, source, simulator.DebugInfo({}))

            class ForwardMachine(simulator.Machine):
                def step(self, instr, core):
                    before = core.pc - 1
                    value = super().step(instr, core)
                    if core.pc <= before or core.pc > len(self.program):
                        raise ValueError("regional replay left the forward tape")
                    return value

            actual = ForwardMachine(mem, chosen, simulator.DebugInfo({}))
            for machine in (baseline, actual):
                machine.enable_pause = False
                machine.run()
            if actual.mem != baseline.mem:
                raise ValueError(f"diverged from original full memory on {simulator.__name__} seed {seed}")
            indices, values = mem[5], mem[6]
            if (
                actual.mem[values : values + 256] != reference[values : values + 256]
                or actual.mem[:indices] != mem[:indices]
                or actual.mem[values + 256 :] != mem[values + 256 :]
            ):
                raise ValueError("regional replay changed reference outputs or the protected frame")
            report.append({"abi": simulator.__name__, "seed": seed, "cycles": actual.cycle})
    return report


def key_release_audit(arm, issues, receipt, begin):
    """Ablate the direct dependency on the third bit vector for diagnosis."""
    release_tick = max(receipt["key_issue_dates"][-1])
    lanes = set(range(receipt["key_bases"][-1], receipt["key_bases"][-1] + 8))
    (writer,) = [i for i, op in enumerate(issues) if op.orig and op.orig[0] == release_tick and lanes <= op.writes]
    (consumer,) = [
        i
        for i, op in enumerate(issues)
        if op.pc_base is not None and op.engine == "valu" and op.slot[0] == "multiply_add" and lanes <= op.reads
    ]
    if (writer, consumer, 1) not in arm.graph.edges:
        raise ValueError("expected physical RAW from the late bit vector")
    earlier = tuple(edge for edge in arm.graph.edges if edge[:2] != (writer, consumer))
    relaxed = replace(arm, graph=replace(arm.graph, edges=earlier))
    head = longest(arm.graph.edges, arm.release)
    tail = longest(arm.graph.edges, arm.tail, reverse=True)
    return relaxed, {
        "source_writer": issues[writer].key,
        "fragment_consumer": issues[consumer].key,
        "source_writer_tick": release_tick,
        "earliest_writer_on_retimed_graph": begin + head[writer],
        "required_ticks_from_fragment_consumer_through_boundary": tail[consumer],
        "causal_span_via_late_bit": head[writer] + 1 + tail[consumer],
        "optimistic_floor_removing_only_this_RAW": bounds(relaxed, CAPS),
        "remaining_tight_path": critical_path(relaxed),
    }


def critical_path(arm):
    """Produce one directly checkable weighted path to a relative live-out deadline."""
    labels = longest(arm.graph.edges, arm.release)
    incoming = defaultdict(list)
    for a, b, lag in arm.graph.edges:
        if labels[a] + lag == labels[b]:
            incoming[b].append((a, lag))
    target = max(range(len(labels)), key=lambda i: labels[i] + arm.tail[i])
    pending: list[tuple[int, tuple[int, ...], tuple[int, ...]]] = [(target, (target,), ())]
    visited = set()
    while pending:
        node, path, lags = pending.pop()
        if node in visited:
            continue
        visited.add(node)
        if labels[node] == arm.release[node]:
            return {
                "issues": [arm.names[i] for i in reversed(path)],
                "lags": list(reversed(lags)),
                "release": arm.release[node],
                "tail": arm.tail[target],
                "width": labels[target] + arm.tail[target],
            }
        pending.extend((a, (*path, a), (*lags, lag)) for a, lag in incoming[node])
    raise ValueError("no source provenance for a longest regional path")


def single_tick_overloads(arm, finish, begin):
    """Count source issues whose two-sided bounds force the same clock."""
    release = longest(arm.graph.edges, arm.release)
    tail = longest(arm.graph.edges, arm.tail, reverse=True)
    cohorts = defaultdict(dict)
    for key, lo, late, demands in zip(arm.names, release, tail, arm.graph.demands, strict=True):
        if lo == finish - late:
            for engine, count in demands:
                cohorts[lo, engine][key] = count
    return [
        dict(engine=engine, tick=begin + tick, capacity=CAPS[engine], demand=sum(jobs.values()), jobs=jobs)
        for (tick, engine), jobs in sorted(cohorts.items())
        if sum(jobs.values()) > CAPS[engine]
    ]


def run(base_file, trial_file, receipt_file, begin, end, budget, solve, retained=False):
    base_bytes, trial_bytes, receipt_bytes = (p.read_bytes() for p in (base_file, trial_file, receipt_file))
    expected = (RETAINED_BASE, RETAINED_TRIAL) if retained else (BASE, TRIAL)
    if tuple(sha256(data).hexdigest() for data in (base_bytes, trial_bytes)) != expected:
        raise ValueError("unexpected source or trial tape digest")
    baseline = json.loads(base_bytes)
    if not retained:
        baseline = baseline["instrs"]
    trial = json.loads(trial_bytes)
    receipt = json.loads(receipt_bytes)
    placement = json.dumps({key: receipt[key] for key in PLACEMENT_FIELDS}, sort_keys=True, separators=(",", ":"))
    if sha256(placement.encode()).hexdigest() != PLACEMENT:
        raise ValueError("unexpected source placement receipt")
    if not 0 < begin < 851 < 874 <= end < len(baseline):
        raise ValueError("fixed cut must leave the complete original/transform difference inside")
    forced, _, _, exit_pc = trial_stages(baseline, trial, receipt, retained)
    memory = old_addresses(baseline)
    baseline_stages = assign_memory(original_stages(baseline), memory, receipt)
    trial_st = assign_memory(forced, memory, receipt)
    shift = len(forced) - len(baseline_stages)
    for a, b in zip(
        baseline_stages[:begin] + baseline_stages[end:], trial_st[:begin] + trial_st[end + shift :], strict=True
    ):
        if [(op.engine, op.slot) for op in a] != [(op.engine, op.slot) for op in b]:
            raise ValueError("the two arms do not have a common fixed exterior")
    arms = []
    regions = {}
    widths = {"original": end - begin, "dispatch": end + shift - begin}
    for name, stages, stop in (("original", baseline_stages, end), ("dispatch", trial_st, end + shift)):
        arm, ops, crossing = graph(stages, begin=begin, split_end=stop, name=name)
        arms.append(arm)
        regions[name] = ops
        check(arm, arm.hint, widths[name], CAPS)
        issue_counts = Counter()
        for op in ops:
            issue_counts.update(dict(op.demand))
        print(
            json.dumps(
                {
                    "arm": name,
                    "ops": len(ops),
                    "source_width": widths[name],
                    "boundary_edges": crossing,
                    "floor": bounds(arm, CAPS),
                    "issue_counts": issue_counts,
                    "tight_path": critical_path(arm),
                }
            ),
            flush=True,
        )
    _, causal = key_release_audit(arms[1], regions["dispatch"], receipt, begin)
    print(json.dumps({"key_release": causal}), flush=True)
    if retained:
        target = bounds(arms[1], CAPS)["precedence"]
        print(
            json.dumps({"target": target, "single_tick_overloads": single_tick_overloads(arms[1], target, begin)}),
            flush=True,
        )
    if solve:
        for fixed in ("original", "dispatch", None):
            result, dates = solve_region(arms, CAPS, horizon=max(widths.values()), budget=budget, fixed=fixed)
            if dates:
                tape = emit(
                    baseline,
                    trial,
                    regions[result["selected"]],
                    dates,
                    begin,
                    end,
                    exit_pc,
                    result["cycles"],
                    result["selected"] == "dispatch",
                )
                result["replays"] = replay(baseline, tape)
                result["tape_sha256"] = sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
                result["total_cycles"] = begin + result["cycles"] + len(baseline) - end
                if any(row["cycles"] != result["total_cycles"] for row in result["replays"]):
                    raise ValueError("logical calendar and Machine cycle counts differ")
                result["dispatch_timing"] = {
                    op.key: begin + tick
                    for op, tick in zip(regions[result["selected"]], dates, strict=True)
                    if op.pc_base is not None
                }
            print(json.dumps({"solve": fixed or "open", **result}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("trial", type=Path)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--begin", type=int, default=845)
    parser.add_argument("--end", type=int, default=874)
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--retained-table", action="store_true")
    parser.add_argument("--solve", action="store_true")
    args = parser.parse_args()
    run(args.base, args.trial, args.receipt, args.begin, args.end, args.budget, args.solve, args.retained_table)
