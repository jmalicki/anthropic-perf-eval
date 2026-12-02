"""Choose reusable vector repairs and in-place rewrites for actual address readers."""

from collections import defaultdict
from dataclasses import dataclass

from ortools.sat.python import cp_model

from scripts.research import address_bias_lowering as r
from scripts.research.frozen_frame_envelope import words as span


@dataclass
class Placement:
    keys: tuple
    source: int
    home: int
    issue: int
    last: int
    inserted: bool
    in_place: bool


def mask(words):
    return sum(1 << w for w in words)


def intervals(tape, requests, instructions, usage, producers, ones, calendar, reserved):
    writes, live = calendar
    forbidden = mask({r.ZERO, r.ONE} | span(ones))
    write_masks = list(map(mask, writes))
    live_masks = list(map(mask, live))
    reserved_masks = list(map(mask, reserved))
    by_producer = defaultdict(list)
    operands = {id(user): op for op in instructions for user in op.operands}
    for key, uses in requests.items():
        versions, shifts = key
        if len(versions) != 1 or shifts != (1,):
            continue
        (v,) = versions
        op = producers.get(v)
        if op is None or len(op.writes) != r.WIDTH:
            continue
        if not all(r.addresses(use.slot, use.engine) == o.pos for use, o in uses):
            continue
        by_producer[op.tick, op.writes[0][1]].append(key)

    def candidate_homes(issue, last, inserted, limit=4):
        blocked = forbidden
        for tick in range(issue, last + 1):
            blocked |= write_masks[tick] | reserved_masks[tick]
            if tick > issue or inserted:
                blocked |= live_masks[tick]
        free = ((1 << len(r.WORDS)) - 1) ^ blocked
        starts = free
        for offset in range(1, r.WIDTH):
            starts &= free >> offset
        homes = []
        while starts and len(homes) < limit:
            word = (starts & -starts).bit_length() - 1
            homes.append(word)
            # Diversify by disjoint homes.
            starts &= ~((1 << (word + r.WIDTH)) - 1)
        return homes

    catalog = []
    for (ready, source), keys in by_producer.items():
        if len(keys) < 3:
            continue
        keys.sort(key=lambda key: min(op.tick for op, _ in requests[key]))
        for start in range(len(keys) - 2):
            for end in range(start + 3, len(keys) + 1):
                group = tuple(keys[start:end])
                first = min(op.tick for key in group for op, _ in requests[key])
                last = max(op.tick for key in group for op, _ in requests[key])
                if last - first > 72:
                    continue
                redirected = {id(user) for key in group for _, user in requests[key]}
                use_after = max(
                    (
                        operands[id(user)].tick
                        for lane in range(r.WIDTH)
                        for user in usage[ready, source + lane]
                        if id(user) not in redirected
                    ),
                    default=-1,
                )
                for issue in range(first, max(first - 9, ready), -1):
                    inserted = issue == first
                    if not inserted and len(tape[issue].get("valu", ())) >= r.CAPACITY["valu"]:
                        continue
                    source_mask = mask(span(source))
                    old_use_finished = use_after < issue if inserted else use_after <= issue
                    source_intact = all(
                        not (source_mask & write_masks[tick]) for tick in range(ready + 1, issue + (not inserted))
                    )
                    unreserved = all(not (source_mask & reserved_masks[tick]) for tick in range(issue, last + 1))
                    if old_use_finished and source_intact and unreserved:
                        catalog.append(Placement(group, source, source, issue, last, inserted, True))
                    catalog.extend(
                        Placement(group, source, home, issue, last, inserted, False)
                        for home in candidate_homes(issue, last, inserted)
                    )
    return catalog, by_producer


def select(tape, requests, instructions, usage, producers, ones, calendar, reserved):
    options, groups = intervals(tape, requests, instructions, usage, producers, ones, calendar, reserved)
    model = cp_model.CpModel()
    picked = [model.new_bool_var(f"p{i}") for i in range(len(options))]
    by_word, by_key, by_issue = defaultdict(list), defaultdict(list), defaultdict(list)
    objective = []
    for i, (choice, use) in enumerate(zip(options, picked, strict=True)):
        for key in choice.keys:
            by_key[key].append(use)
        if not choice.inserted:
            by_issue[choice.issue].append(use)
        interval = model.new_optional_fixed_size_interval_var(
            choice.issue, choice.last - choice.issue + 1, use, f"i{i}"
        )
        for word in span(choice.home):
            by_word[word].append(interval)
        # Giving up one existing correction is worth one cost unit. A pack
        # coissued in body slack has zero added cost. In-place is a tie-break.
        benefit = len(choice.keys) - int(choice.inserted)
        objective.append((100 * benefit + int(choice.in_place)) * use)
    for members in by_key.values():
        model.add_at_most_one(members)
    for memberships in by_word.values():
        model.add_no_overlap(memberships)
    for issue, members in by_issue.items():
        model.add(sum(members) <= r.CAPACITY["valu"] - len(tape[issue].get("valu", ())))
    model.maximize(sum(objective))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 20
    solver.parameters.num_workers = 1
    status = solver.solve(model)
    chosen = [
        choice
        for choice, use in zip(options, picked, strict=True)
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) and solver.value(use)
    ]
    report = {
        "groups": len(groups),
        "options": len(options),
        "selected": len(chosen),
        "folded_requests": sum(len(choice.keys) for choice in chosen),
        "coissued": sum(not choice.inserted for choice in chosen),
        "in_place": sum(choice.in_place for choice in chosen),
        "status": solver.status_name(status),
        "objective": solver.objective_value,
        "bound": solver.best_objective_bound,
    }
    return chosen, report


def apply(tape, requests, choices, ones, splits, reserved):
    for p in choices:
        if p.inserted:
            bundles = splits[p.issue].setdefault("extra", [])
            if not bundles or len(bundles[-1].get("valu", ())) >= r.CAPACITY["valu"]:
                bundles.append({})
            bundle = bundles[-1]
        else:
            bundle = tape[p.issue]
        r.new_slot(bundle, "valu", ["+", p.home, p.source, ones])
        for key in p.keys:
            versions, _ = key
            (version,) = versions
            for use, operand in requests.pop(key):
                use.slot[operand.pos] = p.home + version[1] - p.source
        for tick in range(p.issue, p.last + 1):
            reserved[tick].update(span(p.home))
