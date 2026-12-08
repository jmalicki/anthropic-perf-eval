"""Retiming independent record continuations through one physical issue calendar."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import combinations_with_replacement, product
import json
import random

from ortools.sat.python import cp_model

import problem
from scripts.inspect_schedule import slot_effects
from scripts.research.fixed_issue_bounds import issue_windows
from scripts.research.issue_capacity_windows import _overload
from upstream.tests import frozen_problem

from compare import HOME, SINK, V, bank_columns, compile_arm, make_image, precedences
from paired import Permuted, allow_ordered_stores, prove_home_words

MODES = ("scalar-select", "registers", "hybrid", "bank", "paired-bank")
CAP = problem.SLOT_LIMITS
WORD_MASK = (1 << 32) - 1
BANK_MODES = ("bank", "paired-bank")


def groups(number):
    return [
        (Permuted(1720 + i * 72, 400 + i * 192, 7, V, 5, transposed_fields=True), 2140 + i * 100) for i in range(number)
    ]


def layout_columns(mode, placement):
    if mode == "bank":
        return [range(HOME, HOME + V), range(SINK, SINK + V)]
    if mode == "paired-bank":
        return bank_columns(placement)
    return []


def relocate(op, offset, bank_offset, mode):
    opcode, *args = op.slot
    if opcode == "const":
        address, literal = args
        if mode in BANK_MODES and HOME - 1 <= literal < SINK + V * V:
            literal += bank_offset
        return opcode, address + offset, literal
    if opcode not in {"&", "^", "|", "select", "vselect", "vbroadcast", "vload", "store", "vstore"}:
        raise ValueError(f"unexpected physical opcode {opcode}")
    return opcode, *(address + offset for address in args)


def compile_group(entries, mode, base, offset, template_columns, placement, setup):
    program, address, _ = entries[mode]
    columns = layout_columns(mode, placement)
    ops, edges, producer = [], [], {}
    first = 3 if mode == "bank" else 4
    initialized = set(range(offset, offset + 3 * V))
    if setup == "supplied":
        initialized.update(range(offset + first * V, offset + (first + len(columns)) * V))
    initialized.update(word for base, _ in template_columns.get(mode, ()) for word in range(base, base + V))

    def add(engine, slot, prior):
        seq = len(ops)
        writes, reads = slot_effects(engine, slot)
        read_words = [x for first, width in reads for x in range(first, first + width)]
        if set(read_words) - initialized - producer.keys():
            raise ValueError(f"unstaged scratch read in {mode}: {slot}")
        linked = {producer[x]: 1 for x in read_words if x in producer}
        for word, width in writes:
            for x in range(word, word + width):
                if x in producer:
                    raise ValueError(f"duplicate scratch writer for {x}")
                producer[x] = seq
        ops.append((engine, slot))
        edges.append(prior | linked)

    external = {}
    shared_setup = setup in ("relative", "image") and columns
    if shared_setup:
        literal = offset + program.next_word
        vector = literal + 1
        add("load", ("const", literal, base), {})
        add("valu", ("vbroadcast", vector, literal), {})
        for i, (template, producers) in enumerate(template_columns[mode]):
            external[len(ops)] = (mode, producers)
            add("valu", ("+", offset + (first + i) * V, vector, template), {})
    prefix = len(ops)
    for i, op in enumerate(program.ops):
        parents = {j + prefix: delay for j, delay in precedences(program, i).items()}
        add(op.engine, relocate(op, offset, base - HOME, mode), parents)
    outputs = tuple(tuple(offset + x for x in addresses) for addresses, _ in program.outputs)
    return dict(
        ops=ops,
        edges=edges,
        inputs=offset,
        addresses=offset + address,
        outputs=outputs,
        external=external,
    )


def bind(number, setup, placement):
    fixtures = groups(number)
    tables = [
        {mode: compile_arm(case, mode, paid=(setup == "literal"), wide_lanes=placement) for mode in MODES}
        for case, _ in fixtures
    ]
    for entries in tables:
        primary = entries["bank"][0]
        alternative = compile_arm(fixtures[0][0], "bank-first", paid=(setup == "literal"))[0]
        assert primary.ops == alternative.ops, "transposed fixture should already use the earlier bank predicate"
        for program, _, _ in entries.values():
            allow_ordered_stores(program)
    stride = max(program.next_word for table in tables for program, _, _ in table.values()) + (
        V + 1 if setup in ("relative", "image") else 0
    )
    cursor = stride * number
    template_columns = {mode: [] for mode in BANK_MODES}
    template_issues = {}
    image = {}
    if setup in ("relative", "image"):
        for family, mode in enumerate(BANK_MODES):
            issues = template_issues[mode] = []
            for i, column in enumerate(layout_columns(mode, placement)):
                start = len(issues)
                words = [(word - HOME) & WORD_MASK for word in column]
                if setup == "image":
                    base = 1320 + family * 64 + i * V
                    image.update({base + lane: word for lane, word in enumerate(words)})
                    issues.append(("load", ("const", cursor + V, base), {}))
                    issues.append(("load", ("vload", cursor, cursor + V), {start: 1}))
                    producers = (start + 1,)
                else:
                    for lane, word in enumerate(words):
                        issues.append(("load", ("const", cursor + lane, word), {}))
                    producers = tuple(range(start, start + V))
                template_columns[mode].append((cursor, producers))
                cursor += V
                if setup == "image":
                    cursor += 1
    if cursor > problem.SCRATCH_SIZE:
        raise ValueError("combined program exceeds machine scratch")
    arms = [
        {mode: compile_group(table, mode, base, group * stride, template_columns, placement, setup) for mode in MODES}
        for group, ((_, base), table) in enumerate(zip(fixtures, tables, strict=True))
    ]
    return fixtures, arms, template_issues, image, cursor


def list_schedule(ops, edges, priority):
    busy = Counter()
    out = {}
    children = defaultdict(list)
    degree = [len(row) for row in edges]
    for i, row in enumerate(edges):
        for j in row:
            children[j].append(i)
    ready = {i for i, n in enumerate(degree) if not n}
    while ready:

        def earliest(i):
            start = max((out[j] + lag for j, lag in edges[i].items()), default=0)
            while busy[start, ops[i][0]] >= CAP[ops[i][0]]:
                start += 1
            return start

        time, n = min((earliest(i), priority(i)) for i in ready)
        i = n[-1]
        ready.remove(i)
        out[i] = time
        busy[time, ops[i][0]] += 1
        for child in children[i]:
            degree[child] -= 1
            if not degree[child]:
                ready.add(child)
    assert len(out) == len(ops)
    return out


def chosen_graph(arms, names, templates):
    ops, edges, keys = [], [], []
    template_roots = {}
    for mode, values in templates.items():
        if mode in names:
            template_roots[mode] = len(ops)
            for i, (engine, slot, parents) in enumerate(values):
                keys.append(("table", mode, i))
                ops.append((engine, slot))
                edges.append({j + template_roots[mode]: delay for j, delay in parents.items()})
    for g, mode in enumerate(names):
        entry = arms[g][mode]
        start = len(ops)
        for i, (op, row) in enumerate(zip(entry["ops"], entry["edges"], strict=True)):
            nodes = {start + j: lag for j, lag in row.items()}
            if i in entry["external"]:
                label, producers = entry["external"][i]
                nodes.update({template_roots[label] + j: 1 for j in producers})
            keys.append((g, mode, i))
            ops.append(op)
            edges.append(nodes)
    return ops, edges, keys


def perturbed_priorities(keys, tails, count, number):
    rng = random.Random(19231)
    for _ in range(count):
        group_order = list(range(number))
        rng.shuffle(group_order)
        gravity = {i: rng.choice((0, 3, 5, 7, 9, 12)) for i in range(number)}
        jitter = rng.choice((1, 2, 3, 4, 5, 7, 10))
        scores = [-tail + rng.randrange(jitter) + gravity.get(key[0], 0) for tail, key in zip(tails, keys, strict=True)]
        rank = {group: i for i, group in enumerate(group_order)}
        yield [(score, rank.get(key[0], 0), i) for i, (score, key) in enumerate(zip(scores, keys, strict=True))]


def warm_start(arms, available, templates, hint_trials=0):
    best = None
    portfolios = [
        names
        for names in combinations_with_replacement(MODES, len(available))
        if all(mode in menu for mode, menu in zip(names, available, strict=True))
    ]
    for names in portfolios:
        ops, edges, keys = chosen_graph(arms, names, templates)
        tails = [0] * len(ops)
        for i in reversed(range(len(ops))):
            for j, lag in edges[i].items():
                tails[j] = max(tails[j], tails[i] + lag)
        for rule in (lambda i: (-tails[i], i), lambda i: (i,), lambda i: (-tails[i], -i, i)):
            chosen = list_schedule(ops, edges, rule)
            horizon = max(chosen.values()) + 1
            if best is None or horizon < best[0]:
                best = (horizon, names, {keys[i]: tick for i, tick in chosen.items()})
        # Apply the same seed and candidate count to each forced comparison.
        for ranks in perturbed_priorities(keys, tails, hint_trials, len(arms)) if len(portfolios) == 1 else ():
            chosen = list_schedule(ops, edges, ranks.__getitem__)
            horizon = max(chosen.values()) + 1
            if horizon < best[0]:
                best = (horizon, names, {keys[i]: tick for i, tick in chosen.items()})
    return best


def fixed_floor(ops, edges, upper):
    engines = [engine for engine, _ in ops]
    heads, tails, floor = issue_windows(edges, engines, CAP)
    for horizon in range(floor, upper + 1):
        by_engine = defaultdict(list)
        for i, (head, tail, engine) in enumerate(zip(heads, tails, engines, strict=True)):
            by_engine[engine].append((head, horizon - 1 - tail, i))
        if all(_overload(jobs, CAP[engine]) is None for engine, jobs in by_engine.items()):
            return horizon, heads, tails
    raise ValueError("a capacity window excludes the witnessed schedule")


def portfolio_floor(arms, templates):
    floors = {}
    for names in combinations_with_replacement(MODES, len(arms)):
        ops, edges, _ = chosen_graph(arms, names, templates)
        ticks = list_schedule(ops, edges, lambda i: (i,))
        floors[names], _, _ = fixed_floor(ops, edges, max(ticks.values()) + 1)
    lowest = min(floors.values())
    return dict(
        count=len(floors),
        floor=lowest,
        could_attain_floor=[modes for modes, bound in floors.items() if bound == lowest],
        paired_floor=min(bound for modes, bound in floors.items() if "paired-bank" in modes),
    )


def schedule(arms, available, templates, budget, bounds, limit=None, hint_trials=0):
    starting, hint_modes, hint_ticks = warm_start(arms, available, templates, hint_trials)
    horizon = starting if limit is None else min(starting, limit)
    model = cp_model.CpModel()
    makespan = model.new_int_var(1, horizon, "makespan")
    selected, ticks, resources = {}, {}, defaultdict(list)
    model.add_hint(makespan, horizon)

    def issue(engine, activate, key):
        tick = ticks[key] = model.new_int_var(0, horizon - 1, repr(key))
        model.add(makespan >= tick + 1).only_enforce_if(activate)
        model.add_hint(tick, min(horizon - 1, hint_ticks.get(key, 0)))
        resources[engine].append((activate, model.new_optional_fixed_size_interval_var(tick, 1, activate, repr(key))))
        return tick

    for mode, values in templates.items():
        active = selected["table", mode] = model.new_bool_var(f"table:{mode}")
        model.add_hint(active, mode in hint_modes)
        for i, (engine, _, parents) in enumerate(values):
            clock = issue(engine, active, ("table", mode, i))
            for j, lag in parents.items():
                model.add(clock >= ticks["table", mode, j] + lag).only_enforce_if(active)

    for g, allowed in enumerate(available):
        menu = []
        for mode in allowed:
            active = selected[g, mode] = model.new_bool_var(f"group:{g}:{mode}")
            menu.append(active)
            model.add_hint(active, mode == hint_modes[g])
            entry = arms[g][mode]
            engines = [engine for engine, _ in entry["ops"]]
            clocks = [issue(engine, active, (g, mode, i)) for i, engine in enumerate(engines)]
            for i, row in enumerate(entry["edges"]):
                for j, lag in row.items():
                    model.add(clocks[i] >= clocks[j] + lag).only_enforce_if(active)
            for i, (label, producers) in entry["external"].items():
                for j in producers:
                    model.add(clocks[i] >= ticks["table", label, j] + 1).only_enforce_if(active)
            if bounds != "path":
                heads, tails, floor = issue_windows(entry["edges"], engines, CAP)
                model.add(makespan >= floor).only_enforce_if(active)
                for i, clock in enumerate(clocks):
                    model.add(clock >= heads[i]).only_enforce_if(active)
                    model.add(makespan >= clock + tails[i] + 1).only_enforce_if(active)
        model.add_exactly_one(menu)
    for mode in templates:
        active = selected["table", mode]
        users = [selected[g, mode] for g, menu in enumerate(available) if mode in menu]
        for user in users:
            model.add_implication(user, active)
        model.add(sum(users) >= active)
    # Admission, precedence and cost are invariant under a permutation of the disjoint groups.
    # Order only their route labels, so every mixed portfolio has a representative.
    for g in range(len(available) - 1):
        model.add(
            sum(MODES.index(m) * selected[g, m] for m in available[g])
            <= sum(MODES.index(m) * selected[g + 1, m] for m in available[g + 1])
        )
    for engine, terms in resources.items():
        model.add_cumulative([interval for _, interval in terms], [1] * len(terms), CAP[engine])
        model.add(CAP[engine] * makespan >= sum(active for active, _ in terms))
    static_floor = None
    if all(len(menu) == 1 for menu in available):
        fixed, edges, keys = chosen_graph(arms, hint_modes, templates)
        static_floor, heads, tails = fixed_floor(fixed, edges, starting)
        if bounds == "global":
            model.add(makespan >= static_floor)
            for key, head, tail in zip(keys, heads, tails, strict=True):
                model.add(ticks[key] >= head)
                model.add(makespan >= ticks[key] + tail + 1)
    if limit is None:
        model.minimize(makespan)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.symmetry_level = 0
    solver.parameters.cp_model_probing_level = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = 180
    status = solver.solve(model)
    if limit is not None and status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        return (
            None,
            None,
            dict(
                horizon=limit,
                static_floor=static_floor,
                status=solver.status_name(status),
                deterministic=solver.response_proto.deterministic_time,
                starting_cycles=starting,
            ),
        )
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL, cp_model.UNKNOWN):
        raise ValueError(
            f"{solver.status_name(status)} at {solver.response_proto.deterministic_time} deterministic time"
        )
    if status == cp_model.UNKNOWN:
        names = hint_modes
        length = horizon
        ops, edges, keys = chosen_graph(arms, names, templates)
        chosen = [hint_ticks[k] for k in keys]
    else:
        names = tuple(next(m for m in allowed if solver.value(selected[g, m])) for g, allowed in enumerate(available))
        length = solver.value(makespan)
        ops, edges, keys = chosen_graph(arms, names, templates)
        chosen = [solver.value(ticks[k]) for k in keys]
    tape = [{} for _ in range(length)]
    for i, ((engine, slot), tick) in enumerate(zip(ops, chosen, strict=True)):
        assert all(chosen[j] + lag <= tick for j, lag in edges[i].items())
        bundle = tape[tick].setdefault(engine, [])
        bundle.append(slot)
        assert len(bundle) <= CAP[engine]
    counts = Counter(engine for engine, _ in ops)
    return (
        names,
        tape,
        dict(
            cycles=len(tape),
            horizon=limit,
            bound=max(solver.best_objective_bound, static_floor or 0),
            solver_bound=solver.best_objective_bound,
            static_floor=static_floor,
            status=solver.status_name(status),
            deterministic=solver.response_proto.deterministic_time,
            starting_cycles=starting,
            ops=dict(counts),
            port_floor=max((n + CAP[e] - 1) // CAP[e] for e, n in counts.items()),
        ),
    )


def certify_regions(fixtures, memory, header, image):
    assert all(header <= address < len(memory) for address in image)
    owned = set(range(header)) | image.keys()
    for case, home in fixtures:
        assert case.discover(dict(enumerate(memory)), (header, len(memory)))
        source = {case.source + i * case.source_pitch + lane for i, lane in product(range(case.count), range(V))}
        target = {
            case.pointer(i, high, low) + lane
            for i, high, low, lane in product(range(case.count), range(2), range(2), range(V))
        }
        bank = set(range(home - 1, home + SINK - HOME + V * V))
        assert 0 <= min(bank) and max(bank) < len(memory)
        assert not (source & target or source & bank or target & bank)
        footprint = source | target | bank
        assert not footprint & owned
        owned.update(footprint)


def setup_machine(scratch, memory, case, home, entry, mode, setup, placement, rows, high, low, rng):
    start = entry["inputs"]
    scratch[start : start + V] = [case.source + row * case.source_pitch for row in rows]
    for lane, row in enumerate(rows):
        source = case.source + row * case.source_pitch
        scratch[start + V + lane] = (rng.getrandbits(32) & ~1) | (high[lane] ^ (memory[source] & 1))
        scratch[start + 2 * V + lane] = (rng.getrandbits(32) & ~1) | (low[lane] ^ (memory[source + 1 + high[lane]] & 1))
    if setup == "supplied":
        first = 3 if mode == "bank" else 4
        for i, column in enumerate(layout_columns(mode, placement)):
            a = start + (first + i) * V
            scratch[a : a + V] = [value + home - HOME for value in column]


def expected_stores(expected, memory, case, home, mode, placement, rows, high, low):
    sink = home + SINK - HOME
    if mode == "paired-bank":
        for lane in placement:
            first = case.source + rows[lane] * case.source_pitch
            second = case.source + rows[lane + 1] * case.source_pitch
            pair = memory[first : first + V] + memory[second : second + V]
            dest = home + lane - low[lane]
            expected[dest : dest + V] = pair[3 : 3 + V]
            dest = dest if high[lane] else sink + lane * V
            expected[dest : dest + V] = pair[5 : 5 + V]
    if mode in BANK_MODES:
        for lane, row in enumerate(rows):
            if mode == "paired-bank" and lane in placement:
                continue
            discard = sink + lane * (V if mode == "paired-bank" else 1)
            for field, active in enumerate((True, low[lane], high[lane], high[lane] and low[lane])):
                target = home + lane if active else discard
                expected[target] = case.in_slot(row, field)


def replay(fixtures, arms, chosen, tape, placement, setup, image, seeds):
    trials = 0
    for header, machine_model in ((7, frozen_problem), (8, problem)):
        for seed in seeds:
            memory, _ = make_image(fixtures[0][0], seed, header)
            for case, _ in fixtures:
                for row, high, low in product(range(case.count), range(2), range(2)):
                    memory[case.source + row * case.source_pitch + case.field(high, low)] = case.pointer(row, high, low)
            for address, word in image.items():
                memory[address] = word
            certify_regions(fixtures, memory, header, image)
            rng = random.Random(seed)
            for ordinal, h, l in product(range(fixtures[0][0].count), range(2), range(2)):
                machine = machine_model.Machine(memory.copy(), tape, machine_model.DebugInfo({}))
                scratch = machine.cores[0].scratch
                expected = memory.copy()
                samples = []
                for group, (case, home) in enumerate(fixtures):
                    rows = [(ordinal + 3 * group + lane) % case.count for lane in range(V)]
                    high = [h ^ (lane & 1) ^ (group & 1) for lane in range(V)]
                    low = [l ^ ((lane >> 1) & 1) ^ ((group >> 1) & 1) for lane in range(V)]
                    mode = chosen[group]
                    active = arms[group][mode]
                    setup_machine(scratch, memory, case, home, active, mode, setup, placement, rows, high, low, rng)
                    bank_high, bank_low = (low, high) if case.transposed_fields else (high, low)
                    expected_stores(expected, memory, case, home, mode, placement, rows, bank_high, bank_low)
                    samples.append((case, active, rows, high, low))
                machine.run()
                for case, active, rows, high, low in samples:
                    for lane, row in enumerate(rows):
                        address = case.pointer(row, high[lane], low[lane])
                        assert scratch[active["addresses"] + lane] == address
                        parent = active["outputs"][0][lane]
                        original = case.source + row * case.source_pitch
                        assert scratch[parent : parent + V] == memory[original : original + V]
                        child = active["outputs"][-1][lane]
                        assert scratch[child : child + V] == memory[address : address + V]
                assert machine.cycle == len(tape)
                assert machine.mem == expected
                trials += 1
    return trials


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--groups", type=int, nargs="+", default=[2, 3, 4], choices=range(2, 5))
    parser.add_argument(
        "--setup",
        nargs="+",
        default=["literal", "relative", "supplied", "image"],
        choices=["literal", "relative", "supplied", "image"],
    )
    parser.add_argument("--bounds", choices=["global", "windows", "path"], default="global")
    parser.add_argument("--budget", type=float, default=1)
    parser.add_argument("--limit", type=int, help="solve a fixed-horizon feasibility decision")
    parser.add_argument("--hint-trials", type=int, default=0, help="additional priority candidates for each forced arm")
    parser.add_argument("--portfolio-floor", action="store_true", help="check all mixed scope bounds without solving")
    parser.add_argument(
        "--cover", action="append", choices=("original", "registers", "hybrid", "bank", "paired-bank", "mixed", "open")
    )
    parser.add_argument("--seeds", nargs="+", type=int, default=[3, 123, 9241])
    args = parser.parse_args()
    placement = (0, 2, 4, 6)
    prove_home_words(placement)
    for number, setup in product(args.groups, args.setup):
        fixtures, arms, templates, image, reserved = bind(number, setup, placement)
        if args.portfolio_floor:
            print(json.dumps(dict(groups=number, setup=setup, **portfolio_floor(arms, templates))), flush=True)
            continue
        for cover, names in (
            ("original", [("scalar-select",)] * number),
            ("registers", [("registers",)] * number),
            ("hybrid", [("hybrid",)] * number),
            ("bank", [("bank",)] * number),
            ("paired-bank", [("paired-bank",)] * number),
            ("mixed", [("bank",)] * (number // 2) + [("paired-bank",)] * (number - number // 2)),
            ("open", [MODES] * number),
        ):
            if args.cover and cover not in args.cover:
                continue
            chosen, tape, metrics = schedule(
                arms, names, templates, args.budget, args.bounds, args.limit, args.hint_trials
            )
            trials = replay(fixtures, arms, chosen, tape, placement, setup, image, args.seeds) if tape else 0
            digest = (
                sha256(json.dumps(tape, sort_keys=True, separators=(",", ":")).encode()).hexdigest() if tape else None
            )
            print(
                json.dumps(
                    dict(
                        groups=number,
                        setup=setup,
                        cover=cover,
                        chosen=chosen,
                        scratch=reserved,
                        replays=trials,
                        memory_template_words=len(image),
                        tape_sha256=digest,
                        bounds=args.bounds,
                        budget=args.budget,
                        hint_trials=args.hint_trials if cover != "open" else 0,
                        **metrics,
                    )
                ),
                flush=True,
            )


if __name__ == "__main__":
    main()
