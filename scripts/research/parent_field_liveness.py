"""Check optional physical homes for shared packet fields on a fixed straight-line schedule."""

import argparse
import collections
import json
import random
from copy import deepcopy
from pathlib import Path

from ortools.sat.python import cp_model

from problem import SCRATCH_SIZE
from scripts.inspect_schedule import slot_effects


def vid(row):
    return int(row["dest"][1:].split("_")[0])


def cases(schedule, round_id):
    ssa = schedule["ssa_ops"]
    children = collections.defaultdict(list)
    for row in ssa:
        for i, src in enumerate(row["srcs"]):
            if "VReg" in src:
                children[src["VReg"]["id"]].append((row, i))
    groups = collections.defaultdict(list)
    lower = {o["id"]: o for o in schedule["ops"]}
    for row in ssa:
        tag = row.get("source_info") or {}
        if tag.get("round") != round_id or row["opcode"] != "vload":
            continue
        fields = schedule["vector_group_lanes"].get(str(vid(row)), [])
        if len(fields) != 8 or children[vid(row)]:
            continue
        users = [children[f] for f in fields]
        if any(
            len(u) != 1 or u[0][0]["opcode"] != "^" or u[0][0]["engine"] != "alu"
            for u in users[:3]
        ) or any(users[3:]):
            continue
        groups[tag["group"]].append((row, [u[0] for u in users[:3]]))
    result = []
    for group, rows in groups.items():
        if len(rows) != 8:
            continue
        masks = {row["id"]: 1 << i for i, (row, _) in enumerate(rows)}
        for row in ssa:
            mask = masks.get(row["id"], 0)
            for parent in row["dep_ids"]:
                mask |= masks.get(parent, 0)
            masks[row["id"]] = mask
        if not all(masks[u["id"]] == 255 for _, users in rows for u, _ in users[1:]):
            continue

        def meta(row):
            o = lower[row["id"]]
            assert o["opcode"] == row["opcode"] and o["cycle"] == row["cycle"]
            return (
                o["cycle"],
                o["engine"],
                (o["opcode"], *map(int, o["slot"][1:])),
            )

        result.append(
            (group, [(meta(p), [(meta(u), i) for u, i in users]) for p, users in rows])
        )
    return result


def read_positions(engine, slot):
    if engine in ("alu", "valu"):
        return list(range(2, len(slot)))
    if engine == "store":
        return [1, 2]
    if engine == "load":
        return [] if slot[0] == "const" else [2]
    if engine == "flow":
        if slot[0] == "add_imm":
            return [2]
        if slot[0] in ("select", "vselect"):
            return [2, 3, 4]
        if slot[0] in ("pause", "halt"):
            return []
    raise ValueError(f"unsupported instruction {engine}/{slot}")


class Calendar:
    def __init__(self, code, scratch_size=SCRATCH_SIZE):
        self.scratch_size = scratch_size
        self.rows = []
        self.effects = {}
        self.events = []
        self.order = {}
        self.uses = collections.defaultdict(list)
        state = [0] * self.scratch_size
        serial = 0
        for t, b in enumerate(code):
            bundle = []
            events = collections.defaultdict(set)
            pending = {}
            for e, slots in b.items():
                for j, s in enumerate(slots):
                    key = (t, e, tuple(s))
                    if key in self.effects:
                        raise ValueError("duplicate slot")
                    writes, reads = slot_effects(e, s)
                    tokens = []
                    for position, (a, n) in enumerate(reads):
                        toks = tuple(state[a : a + n])
                        tokens.append((a, toks))
                        for w, tok in enumerate(toks, a):
                            events[w].add("R")
                            self.uses[tok].append((key, position))
                    new = []
                    for a, n in writes:
                        for word in range(a, a + n):
                            serial += 1
                            new.append(serial)
                            pending[word] = serial
                            events[word].add("W")
                    self.effects[key] = (new, tokens)
                    self.order[key] = j
                    bundle.append((key, j, read_positions(e, s), tokens, new, writes))
            for w, tok in pending.items():
                state[w] = tok
            self.events.append(events)
            self.rows.append(bundle)

    def free_block(self, start, end, width):
        touched = set()
        for row in self.events[start : end + 1]:
            touched.update(row)
        remaining = set(range(self.scratch_size)) - touched
        safe = set()
        for row in self.events[end + 1 :]:
            seen = remaining.intersection(row)
            safe.update(w for w in seen if "R" not in row[w])
            remaining -= seen
        safe.update(remaining)
        return next(
            (a for a in sorted(safe) if all(w in safe for w in range(a, a + width))),
            None,
        )

    def rehome(self, move):
        state = [0] * self.scratch_size
        edits = {}
        for t, bundle in enumerate(self.rows):
            pending = {}
            for key, j, positions, reads, new, writes in bundle:
                _, e, raw = key
                s = list(raw)
                for pos, (first, tokens) in zip(positions, reads, strict=True):
                    physical = [
                        move.get(token, first + i) for i, token in enumerate(tokens)
                    ]
                    if any(a != physical[0] + i for i, a in enumerate(physical)):
                        return None, "a vector input would be scattered"
                    if any(state[a] != token for a, token in zip(physical, tokens)):
                        return None, "a physical input would be overwritten"
                    s[pos] += physical[0] - first
                if writes:
                    [(a, _n)] = writes
                    physical = [move.get(token, a + i) for i, token in enumerate(new)]
                    if any(q != physical[0] + i for i, q in enumerate(physical)):
                        return None, "a vector output would be scattered"
                    s[1] += physical[0] - a
                    pending.update(zip(physical, new))
                if tuple(s) != raw:
                    edits[t, e, j] = s
            for a, token in pending.items():
                state[a] = token
        return edits, None


def pack_starts(records, slot_order, frozen_overwrite):
    # Old fields 1 and 2 stay live across all eight loads; field 0 may die early.
    ordered = sorted(records, key=lambda row: (row[0][0], slot_order[row[0]]))
    model = cp_model.CpModel()
    starts = [model.new_int_var(0, 56, f"packet{i}") for i in range(8)]
    span = model.new_int_var(8, 64, "extent")
    for i, (load, users) in enumerate(ordered):
        model.add(starts[i] + 8 <= span)
        for j in range(i + 1, 8):
            later = ordered[j][0]
            before = model.new_bool_var(f"low{i}_{j}")
            min_low = 7 if users[0][0][0] <= later[0] else 8
            if load[0] == later[0] and not frozen_overwrite:
                low = high = 8
            else:
                low, high = min_low, 3
            model.add(starts[j] + low <= starts[i]).only_enforce_if(before)
            model.add(starts[j] >= starts[i] + high).only_enforce_if(before.Not())
    model.minimize(span)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    # Irrespective of order, every start is at least three words from every other.
    model.add(span >= 29)
    if solver.solve(model) != cp_model.OPTIMAL:
        raise RuntimeError("packet footprint minimization did not prove optimality")
    return solver.value(span), {
        row[0]: solver.value(s) for row, s in zip(ordered, starts)
    }


def study(kernel, schedule, round_id):
    cal = Calendar(kernel["instrs"])
    baseline, error = cal.rehome({})
    if error or baseline:
        raise ValueError("failed to replay baseline scratch versions")
    matched = cases(schedule, round_id)
    rows = []
    witnesses = []
    for g, recs in sorted(
        matched,
        key=lambda p: max(k[0] for _, users in p[1] for k, _ in users),
        reverse=True,
    ):
        loads = [l for l, u in recs]
        last_load = max(k[0] for k in loads)
        last_child = max(k[0] for _, u in recs for k, _ in u[1:])
        first_child = min(k[0] for _, u in recs for k, _ in u[1:])
        if first_child <= last_load:
            continue
        # Check exact physical provenance, including whole-vector aliases and
        # uses that might be absent from the exported SSA metadata.
        if any(
            cal.uses[tok] != ([users[field]] if field < 3 else [])
            for load, users in recs
            for field, tok in enumerate(cal.effects[load][0])
        ):
            continue
        physical_home = {}
        for load, users in recs:
            xor, i = users[0]
            tok = cal.effects[load][0][0]
            _, reads = cal.effects[xor]
            assert reads[i][1] == (tok,)
            parent_home = reads[1 - i][0]
            output = cal.effects[xor][0][0]
            physical_home[output] = parent_home
        edits, reason = cal.rehome(physical_home)
        # Count distinct physical words used by this one group's packet writes,
        # incoming hash-state reads and new parent XOR writes. Other live values
        # can use the same addresses at disjoint times.
        packet_words = {word for k in loads for word in range(k[2][1], k[2][1] + 8)}
        incoming = set(physical_home.values())
        destinations = {users[0][0][2][1] for _, users in recs}
        original_extent = len(packet_words | incoming | destinations)
        alias_gain = sum(
            users[0][0][2][1] != home
            for (_, users), home in zip(recs, physical_home.values(), strict=True)
        )
        if edits is not None:
            witnesses.append(
                (
                    "state",
                    g,
                    edits,
                    original_extent - len(packet_words | incoming),
                    alias_gain,
                )
            )
        strict, placements = pack_starts(recs, cal.order, False)
        loose, _ = pack_starts(recs, cal.order, True)
        a = cal.free_block(min(k[0] for k in loads), last_child, strict)
        if a is not None:
            moves = {
                tok: a + placements[k] + i
                for k in loads
                for i, tok in enumerate(cal.effects[k][0])
            }
            packed, _failed = cal.rehome(moves)
            if packed is not None:
                packed_words = set(moves.values())
                witnesses.append(
                    (
                        "packed",
                        g,
                        packed,
                        original_extent - len(packed_words | incoming | destinations),
                        0,
                    )
                )
                if edits is not None:
                    both, _err = cal.rehome(moves | physical_home)
                    if both is not None:
                        witnesses.append(
                            (
                                "combined",
                                g,
                                both,
                                original_extent - len(packed_words | incoming),
                                alias_gain,
                            )
                        )
        else:
            packed = None
        rows.append(
            {
                "group": g,
                "first_load": min(k[0] for k in loads),
                "last_load": last_load,
                "first_child": first_child,
                "last_child": last_child,
                "in_place": edits is not None,
                "in_place_reason": reason,
                "packed_extent": strict,
                "tail_overlap_extent": loose,
                "original_site_words": original_extent,
                "packed_base": a,
                "packed": packed is not None,
            }
        )
    return rows, witnesses


def select(plans, objective):
    """Choose baseline or one verified cohort; combined layouts undergo joint replay."""
    model = cp_model.CpModel()
    options = [("baseline", None, {}, 0, 0), *plans]
    flags = [model.new_bool_var(f"form_{i}") for i in range(len(options))]
    model.add_exactly_one(flags)
    # All candidates have the baseline's engine counts and bundle times.
    # On ties prefer the baseline, then the earliest candidate in the list.
    n = len(options)
    credits = [
        0 if objective == "time" else p[3 if objective == "footprint" else 4]
        for p in options
    ]
    model.maximize(
        sum(
            (n * credit - i) * flag
            for i, (credit, flag) in enumerate(zip(credits, flags))
        )
    )
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    if solver.solve(model) != cp_model.OPTIMAL:
        raise RuntimeError("single-cohort placement selection was not solved")
    return next(p for p, flag in zip(options, flags) if solver.boolean_value(flag))


def compare(original, candidate, seed_count):
    import problem
    from upstream.tests import frozen_problem

    for machine in (frozen_problem, problem):
        for seed in range(seed_count):
            random.seed(seed)
            tree = machine.Tree.generate(10)
            inputs = machine.Input.generate(tree, 256, 16)
            image = machine.build_mem_image(tree, inputs)
            outputs = []
            for body in (original, candidate):
                cpu = machine.Machine(image, body["instrs"], machine.DebugInfo({}))
                cpu.enable_pause = False
                cpu.run()
                outputs.append((cpu.cycle, cpu.mem))
            if outputs[0] != outputs[1]:
                raise ValueError(
                    f"differential full-memory replay failed for {machine.__name__}, seed {seed}"
                )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kernel", type=Path)
    p.add_argument("schedule", type=Path)
    p.add_argument("--round", type=int, default=14)
    p.add_argument("--out", type=Path)
    p.add_argument("--report", type=Path)
    p.add_argument(
        "--objective", choices=["time", "footprint", "state-alias"], default="time"
    )
    p.add_argument("--compare-memory-seeds", type=int, default=0)
    args = p.parse_args()
    kernel = json.loads(args.kernel.read_bytes())
    sched = json.loads(args.schedule.read_bytes())
    rows, plans = study(kernel, sched, args.round)
    report = {
        "groups": len(rows),
        "rows": rows,
        "solutions": dict(collections.Counter(p[0] for p in plans)),
    }
    kind, g, edits, credit, alias = select(plans, args.objective)
    report["selected"] = {
        "kind": kind,
        "group": g,
        "changed_slots": len(edits),
        "site_words_saved": credit,
        "additional_results_in_previous_state_words": alias,
    }
    candidate = deepcopy(kernel)
    for (t, engine, j), inst in edits.items():
        candidate["instrs"][t][engine][j] = inst
    if args.compare_memory_seeds:
        compare(kernel, candidate, args.compare_memory_seeds)
    if args.out:
        args.out.write_text(json.dumps(candidate, separators=(",", ":")))
    if args.report:
        args.report.write_text(json.dumps(report, indent=2))
    print({k: v for k, v in report.items() if k != "rows"})
