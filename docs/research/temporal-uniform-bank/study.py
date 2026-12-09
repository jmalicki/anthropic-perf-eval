"""Paid fixed-calendar uniform banks within disposable Index memory."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from copy import deepcopy
import argparse
import json
from pathlib import Path
from hashlib import sha256
from types import SimpleNamespace

from ortools.sat.python import cp_model

from scripts.memory_contract_report import report
from scripts.research.affine_select_repack import issue, layouts
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms

from scripts.research.frame_provenance import Word, bundle_effect, commit, constant
from scripts.research.frozen_region import FrozenRegion
from upstream.tests import frozen_problem as isa


def trace(tape, header_size, *, record_values=False):
    indices = header_size + 2047
    header = [16, 2047, 256, 10, header_size, indices, indices + 256, indices + 512]
    memory = [constant(x) for x in header[:header_size]] + [Word(origin=i) for i in range(header_size, indices + 512)]
    memory[indices : indices + 256] = [constant(0)] * 256
    scratch = [constant(0)] * isa.SCRATCH_SIZE
    readers, writers, definite = (defaultdict(list) for _ in range(3))
    values = {}
    for tick, bundle in enumerate(tape):
        if record_values:
            for j, slot in enumerate(bundle.get("valu", ())):
                if slot[0] == "vbroadcast":
                    values[tick, "valu", j] = scratch[slot[2]].const
        event = bundle_effect(bundle, scratch, memory, tick=tick)
        for mapping, words in ((readers, event.reads), (writers, event.stores), (definite, event.definite)):
            for word in words:
                mapping[word].append(tick)
        commit(event, scratch, memory)
    return readers, writers, definite, values


def last_protected_read(trace_data, word, reload_tick, length):
    """Earliest safe write, honoring reads before a definite original overwrite."""
    readers, writers, definite, _ = trace_data
    following = bisect_left(definite.get(word, ()), reload_tick)
    end = definite.get(word, ())[following] if following < len(definite.get(word, ())) else length
    prior_load_count = bisect_right(readers.get(word, ()), end)
    if prior_load_count and readers.get(word, ())[prior_load_count - 1] >= reload_tick:
        return length
    last_read = readers.get(word, ())[prior_load_count - 1] if prior_load_count else -1
    prior_store_count = bisect_left(writers.get(word, ()), reload_tick)
    last_store = writers.get(word, ())[prior_store_count - 1] if prior_store_count else -1
    return max(last_read, last_store + 1)


def find_scratch(graph, start, finish, excluded, width=1):
    def available(word):
        if word in excluded:
            return False
        next_write = next((ref[0] for ref in graph.writers.get(word, ()) if ref[0] >= start), len(graph.issue))
        return next_write > finish and not any(start < ref[0] <= next_write for ref in graph.readers.get(word, ()))

    for word in range(isa.SCRATCH_SIZE - width, 0, -1):
        if all(available(lane) for lane in range(word, word + width)):
            return word
    return None


def restore_plan(
    all_load, all_store, graph, traces, ref, excluded, reload_tick, dest, source, source_start, source_end
):
    value = traces[0][3][ref]
    can_reload_scalar = value is not None and value == traces[1][3][ref]
    restore = next((tick for tick in all_store if tick >= reload_tick), None)
    if restore is None:
        return None
    for literal in (False, True):
        if literal and not can_reload_scalar:
            continue
        amount = isa.VLEN + literal
        # Try the latest backup first to restrict both register lifetime and the
        # memory lease. The values of other original LOADs remain pinned.
        for backup in reversed(sorted(set(i for i in all_load if i < reload_tick))):
            start_tick = max(backup + 1, source_start if not literal else 0)
            end_tick = reload_tick - 1 if literal else min(source_end, reload_tick - 1)
            possible = [i for i in all_store if start_tick <= i <= end_tick]
            if len(possible) < isa.VLEN:
                continue
            stores = possible[: isa.VLEN]
            preps = [i for i in all_load if i < backup][-amount:]
            if len(preps) != amount:
                continue
            protected = find_scratch(graph, backup, restore, excluded, isa.VLEN)
            if protected is None:
                continue
            blocked = set()
            for reads, writes, _, _ in traces:
                for table, lower in ((reads, stores[0] + 1), (writes, backup)):
                    for word, clocks in table.items():
                        hit = bisect_left(clocks, lower)
                        if hit < len(clocks) and clocks[hit] <= restore:
                            blocked.add(word)
            for start in range(8, 2054 - isa.VLEN + 1):
                if any(w in blocked for w in range(start, start + isa.VLEN)):
                    continue
                exclude = excluded | set(range(protected, protected + isa.VLEN))
                staging = dict(zip(range(start, start + isa.VLEN), stores, strict=True))
                pointers = {}
                for (word, store), prep in zip(staging.items(), preps[: isa.VLEN], strict=True):
                    finish = restore if word == start else store
                    register = find_scratch(graph, prep, finish, exclude)
                    if register is None:
                        break
                    exclude.add(register)
                    pointers[word] = prep, register, finish
                if len(pointers) != isa.VLEN:
                    continue
                scalar = None
                if literal:
                    register = find_scratch(graph, preps[-1], stores[-1], exclude)
                    if register is None:
                        continue
                    scalar = preps[-1], register, stores[-1], value
                return {
                    "ref": ref,
                    "bank": start,
                    "value_word": scalar[1] if scalar else source,
                    "scalar": scalar,
                    "dest": dest,
                    "reload": reload_tick,
                    "staging": staging,
                    "pointers": pointers,
                    "restore": (backup, restore, protected),
                }
    return None


def plans(tape, graph, traces, refs):
    all_load = [
        tick for tick, bundle in enumerate(tape) for _ in range(isa.SLOT_LIMITS["load"] - len(bundle.get("load", ())))
    ]
    all_store = [
        tick for tick, bundle in enumerate(tape) for _ in range(isa.SLOT_LIMITS["store"] - len(bundle.get("store", ())))
    ]
    excluded = set()
    for tick, engine, slot in refs:
        dest, source = tape[tick][engine][slot][1:]
        excluded.update(range(dest, dest + isa.VLEN))
        excluded.add(source)
    windows, recipes = {}, {}
    for ref in refs:
        tick, engine, slot = ref
        dest, source = tape[tick][engine][slot][1:]
        uses = tuple(graph.with_selection([ref], start=0, stop=len(tape)).live_outs())
        earliest = max(out.first_issue for out in uses)
        latest = min(out.last_issue for out in uses)
        vacancies = sorted(set(i for i in all_load if earliest <= i <= latest))
        source_version = graph.source(source, tick)
        source_start = source_version[0] + 1 if source_version else 0
        source_end = next(
            (op[0] for op in graph.writers.get(source, ()) if op[0] >= tick),
            len(tape),
        )
        windows[ref] = [earliest, latest, len(vacancies)]
        recipes[ref] = []
        for reload_tick in reversed(vacancies):
            # Look for a contiguous frame-disposable bank with eight legal store slots.
            # These are independently paid templates. The master checks conflicts.
            for start in range(2055, 2310 - isa.VLEN + 1):
                release = {
                    word: max(last_protected_read(tr, word, reload_tick, len(tape)) for tr in traces)
                    for word in range(start, start + isa.VLEN)
                }
                # Use the original scalar where possible. A new literal issue
                # is otherwise permitted only when both ABI analyses prove it.
                value = traces[0][3][ref]
                can_reload_scalar = value is not None and value == traces[1][3][ref]
                for literal in (False, True):
                    if literal and not can_reload_scalar:
                        continue
                    amount = isa.VLEN + literal
                    if len(all_load) < amount:
                        continue
                    start_tick = max(all_load[amount - 1] + 1, source_start if not literal else 0)
                    end_tick = reload_tick - 1 if literal else min(source_end, reload_tick - 1)
                    stores = [i for i in all_store if start_tick <= i <= end_tick]
                    dates = {}
                    for word in sorted(release, key=release.get):
                        hit = bisect_left(stores, release[word])
                        if hit == len(stores):
                            break
                        dates[word] = stores.pop(hit)
                    if len(dates) != isa.VLEN:
                        continue
                    preps = [i for i in all_load if i < min(dates.values())][-amount:]
                    scratch = {}
                    exclude = excluded.copy()
                    for word, prep in zip(sorted(dates), preps[: isa.VLEN], strict=True):
                        finish = reload_tick if word == start else dates[word]
                        register = find_scratch(graph, prep, finish, exclude)
                        if register is None:
                            break
                        exclude.add(register)
                        scratch[word] = (prep, register, finish)
                    if len(scratch) != isa.VLEN:
                        continue
                    scalar = None
                    if literal:
                        prep = preps[-1]
                        finish = max(dates.values())
                        register = find_scratch(graph, prep, finish, exclude)
                        if register is None:
                            continue
                        scalar = prep, register, finish, value
                    break
                else:
                    continue
                recipes[ref].append(
                    {
                        "ref": ref,
                        "bank": start,
                        "value_word": scalar[1] if scalar else source,
                        "scalar": scalar,
                        "dest": dest,
                        "reload": reload_tick,
                        "staging": dates,
                        "pointers": scratch,
                    }
                )
                # One reproducible physical lease per reload. Infeasibility below is
                # scoped to this finite template list, never all possible banks.
                break
            reversible = restore_plan(
                all_load, all_store, graph, traces, ref, excluded, reload_tick, dest, source, source_start, source_end
            )
            if reversible is not None:
                recipes[ref].append(reversible)
    return windows, recipes


def solve(tape, recipes, mode):
    model = cp_model.CpModel()
    entries = []
    by_issue, by_scratch, by_memory = (defaultdict(list) for _ in range(3))
    for ref, candidates in recipes.items():
        selected = []
        for plan in candidates:
            choice = model.new_bool_var(f"use_{len(entries)}")
            entries.append((choice, plan))
            selected.append(choice)
            for word, (tick, scratch, finish) in plan["pointers"].items():
                by_issue[tick, "load"].append(choice)
                for date in range(tick, finish + 1):
                    by_scratch[date, scratch].append(choice)
                by_issue[plan["staging"][word], "store"].append(choice)
                # Conservatively keep the cell exclusive for the rest of this run.
                by_memory[word].append(choice)
            if plan["scalar"]:
                tick, scratch, finish, _ = plan["scalar"]
                by_issue[tick, "load"].append(choice)
                for date in range(tick, finish + 1):
                    by_scratch[date, scratch].append(choice)
            if "restore" in plan:
                backup, restore, scratch = plan["restore"]
                by_issue[backup, "load"].append(choice)
                by_issue[restore, "store"].append(choice)
                for date in range(backup, restore + 1):
                    for lane in range(scratch, scratch + isa.VLEN):
                        by_scratch[date, lane].append(choice)
            by_issue[plan["reload"], "load"].append(choice)
        model.add_at_most_one(selected)
    for (tick, engine), literals in by_issue.items():
        model.add(sum(literals) <= isa.SLOT_LIMITS[engine] - len(tape[tick].get(engine, ())))
    for occupancy in (by_scratch, by_memory):
        for literals in occupancy.values():
            if len(literals) > 1:
                model.add_at_most_one(literals)
    count = sum(choice for choice, _ in entries)
    if mode == "original":
        model.add(count == 0)
    elif mode == "forced":
        model.add(count >= 1)
    model.maximize(count)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = 0.1
    status = solver.solve(model)
    selected = [
        plan for choice, plan in entries if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) and solver.value(choice)
    ]
    return {
        "status": solver.status_name(status),
        "count": len(selected),
        "bound": solver.best_objective_bound,
        "deterministic_time": solver.response_proto.deterministic_time,
        "plans": selected,
    }


def apply(tape, selected):
    result = deepcopy(tape)
    for tick, engine, index in sorted((plan["ref"] for plan in selected), reverse=True):
        del result[tick][engine][index]
        if not result[tick][engine]:
            del result[tick][engine]
    for plan in selected:
        if plan["scalar"]:
            tick, register, _, value = plan["scalar"]
            result[tick].setdefault("load", []).append(["const", register, value])
        for word, (tick, ptr, _) in plan["pointers"].items():
            result[tick].setdefault("load", []).append(["const", ptr, word])
            result[plan["staging"][word]].setdefault("store", []).append(["store", ptr, plan["value_word"]])
        ptr = plan["pointers"][plan["bank"]][1]
        result[plan["reload"]].setdefault("load", []).append(["vload", plan["dest"], ptr])
        if "restore" in plan:
            backup, restore, scratch = plan["restore"]
            result[backup].setdefault("load", []).append(["vload", scratch, ptr])
            result[restore].setdefault("store", []).append(["vstore", ptr, scratch])
    return result


def verify(record, candidate, plans):
    original = record["instrs"]
    chosen = {plan["ref"] for plan in plans}
    allowed = {word for plan in plans if "restore" not in plan for word in range(plan["bank"], plan["bank"] + isa.VLEN)}
    if not allowed <= set(range(2055, 2310)):
        raise ValueError("lease outside common disposable memory")
    original_graph = FrozenRegion(original, (), start=0, stop=len(original))
    equality_words = []
    for layout in layouts(record):
        trace(candidate, layout.forest_p)
        terms = AliasTerms()
        expected = _WrittenMemory(terms, layout.header())
        actual = _WrittenMemory(terms, layout.header())
        baseline_scratch = [terms.const(0)] * isa.SCRATCH_SIZE
        edited_scratch = baseline_scratch.copy()
        for tick, (baseline, edited) in enumerate(zip(original, candidate, strict=True)):
            for engine, slots in baseline.items():
                for j in range(len(slots)):
                    ref = (tick, engine, j)
                    if ref in chosen:
                        continue
                    for address in original_graph.effects[ref][1]:
                        if baseline_scratch[address] != edited_scratch[address]:
                            raise ValueError(f"changed operand at {ref} / scratch {address}")
            for memory, scratch, bundle in ((expected, baseline_scratch, baseline), (actual, edited_scratch, edited)):
                issue(
                    terms,
                    memory,
                    scratch,
                    [SimpleNamespace(engine=engine, slot=slot) for engine, slots in bundle.items() for slot in slots],
                )
        observed = (actual.written | expected.written) - allowed
        if any(expected.load(terms.const(w)) != actual.load(terms.const(w)) for w in observed):
            raise ValueError("changed final word outside disposable Index lease")
        equality_words.append([layout.forest_p, len(observed)])
    return equality_words


def instruction_hash(instrs):
    return sha256(json.dumps(instrs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def index_census(tape, traces, windows):
    slots = {
        tick
        for start, end, _ in windows.values()
        for tick in range(start, end + 1)
        if len(tape[tick].get("load", ())) < isa.SLOT_LIMITS["load"]
    }
    common = range(2055, 2310)
    untouched = [
        word for word in common if all(not reads.get(word) and not writes.get(word) for reads, writes, _, _ in traces)
    ]
    valid_ticks = []
    for tick in sorted(slots):
        live = {word for word in common if all(last_protected_read(tr, word, tick, len(tape)) < tick for tr in traces)}
        if any(all(word in live for word in range(start, start + isa.VLEN)) for start in common):
            valid_ticks.append(tick)
    return {"absolute_untouched_words": untouched, "reload_ticks_with_bank_ignoring_store_capacity": valid_ticks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("refs", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    tape = json.loads(args.source.read_bytes())
    instrs = tape["instrs"]
    if (tape["forest_height"], tape["batch_size"], tape["rounds"]) != (10, 256, 16) or not tape["values_only"]:
        raise ValueError("expected the full height-10 Values-only native source")
    if instruction_hash(instrs) != "5163a4a34700387ec295d6ca72ea3cf19a7b9c04054323a5416a1466a6bfe8fb":
        raise ValueError("unexpected source instructions")
    refs = tuple(tuple(ref) for ref in json.loads(args.refs.read_text()))
    graph = FrozenRegion(instrs, (), start=0, stop=len(instrs))
    traces = [trace(instrs, h, record_values=True) for h in (7, 8)]
    windows, catalog = plans(instrs, graph, traces, refs)
    receipt = {
        "source": instruction_hash(instrs),
        "windows": [[ref, window, len(catalog[ref])] for ref, window in windows.items()],
        "index_census": index_census(instrs, traces, windows),
        "arms": {},
    }
    args.output.mkdir(exist_ok=True, parents=True)
    for mode in ("original", "forced", "open"):
        arm = solve(instrs, catalog, mode)
        if arm["plans"] or mode == "original":
            candidate = apply(instrs, arm["plans"])
            counts = Counter(engine for b in candidate for engine, slots in b.items() for _ in slots)
            arm["counts"] = dict(sorted(counts.items()))
            arm["instructions"] = instruction_hash(candidate)
            arm["symbolic_final_words"] = verify(tape, candidate, arm["plans"])
            output = args.output / f"{mode}.json"
            output.write_text(json.dumps({**tape, "instrs": candidate}) + "\n")
            replay = report(output, spec="frame-preserving", layouts="all")
            if not replay["ok"]:
                raise ValueError(replay["violations"])
            arm["replay"] = replay["summary"]
            arm["cycles"] = len(candidate)
        receipt["arms"][mode] = arm
    (args.output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")


if __name__ == "__main__":
    main()
