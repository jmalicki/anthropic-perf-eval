"""Compare pointer arithmetic, scalar field selection, and paired wide stores."""

import argparse
from collections import Counter, defaultdict
from itertools import combinations, product
import json
from pathlib import Path

from compare import Continuation, HOME, V, bank_columns, compile_arm, make_image, replay, schedule


class Permuted(Continuation):
    """An independent pointer-table workload with an irregular target permutation."""

    def pointer(self, ordinal, high, low):
        logical = 4 * ordinal + 2 * high + low
        return self.output + ((13 * logical + 7) % (4 * self.count)) * self.target_pitch


def prove_home_words(wide_lanes):
    """Compute all possible final owners conditional on the demanded lane's two bits."""
    sinks, _, _ = bank_columns(wide_lanes)
    bits = list(product(range(2), repeat=2))
    for target, fixed in product(range(V), bits):
        home = HOME + target
        possible = {None}
        for lane in [*wide_lanes, *(i for i in range(V) if i not in wide_lanes)]:
            after = set()
            for high, low in [fixed] if lane == target else bits:
                if lane not in wide_lanes:
                    writes = [
                        (HOME + lane if active else sinks[lane], field, 1)
                        for field, active in enumerate((True, low, high, high and low), 3)
                    ]
                else:
                    start = HOME + lane - low
                    writes = [(start, 3, V), (start if high else sinks[lane], 5, V)]
                winners = [(lane, field + home - addr) for addr, field, size in writes if addr <= home < addr + size]
                after.update(winners[-1:] or possible)
            possible = after
        assert possible == {(target, 3 + 2 * fixed[0] + fixed[1])}, (target, fixed, possible)


def allow_ordered_stores(program):
    # Baselines receive the same same-cycle issue capability as the paired form.
    order = defaultdict(set, {i: set(v) for i, v in getattr(program, "store_order", {}).items()})
    for i, op in enumerate(program.ops):
        if op.engine == "store":
            for j in tuple(op.parents):
                if program.ops[j].engine == "store":
                    order[i].add(j)
                    op.parents.remove(j)
    program.store_order = order


def placements():
    for count in range(1, V // 2 + 1):
        for chosen in combinations(range(V - 1), count):
            if all(b - a >= 2 for a, b in zip(chosen, chosen[1:])):
                yield chosen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", default=1.0, type=float)
    parser.add_argument("--solver-symmetry", default=0, type=int)
    parser.add_argument("--all-placements", action="store_true")
    parser.add_argument("--path-windows", action="store_true", help="retain path and port-count bounds only")
    parser.add_argument("--choice-floor", action="store_true")
    parser.add_argument("--only-open", action="store_true")
    parser.add_argument("--verify-placements-only", action="store_true")
    parser.add_argument("--model-dir", type=Path, help="export each open model for independent checking")
    args = parser.parse_args()
    if args.model_dir:
        args.model_dir.mkdir(parents=True, exist_ok=True)
    layouts = list(placements())
    for chosen in layouts:
        prove_home_words(chosen)
    if args.verify_placements_only:
        for transposed, paid in product((False, True), repeat=2):
            case = Permuted(2112, 512, 7, 8, 5, transposed_fields=transposed)
            for chosen in layouts:
                entry = compile_arm(case, "paired-bank", paid=paid, wide_lanes=chosen)
                tape = [{op.engine: [op.slot]} for op in entry[0].ops]
                replay(case, tape, entry, "paired-bank", 123)
        print(f"{len(layouts)} placements, two field orders, paid and ready, both ABIs")
        return
    for case_name, case, original in (
        ("affine", Continuation(2104, 400, 8, 8, 4), "arithmetic"),
        ("permuted", Permuted(2112, 512, 7, 8, 5), "scalar-select"),
        ("permuted-early-field", Permuted(2112, 512, 7, 8, 5, transposed_fields=True), "scalar-select"),
    ):
        for header in (7, 8):
            memory, _ = make_image(case, 123, header)
            assert case.discover(dict(enumerate(memory)), (header, len(memory)))
        for paid in (False, True):
            available = list(
                dict.fromkeys(
                    (original, "registers", "hybrid", "scalar-select", "bank-first", "bank", "wide-bank", "paired-bank")
                )
            )
            entries = {name: compile_arm(case, name, paid=paid) for name in available}
            route = {name: name for name in entries}
            if args.all_placements:
                for chosen in layouts:
                    if chosen == (0, 2, 4, 6):
                        continue
                    name = "paired-" + "-".join(map(str, chosen))
                    entries[name] = compile_arm(case, "paired-bank", paid=paid, wide_lanes=chosen)
                    route[name] = "paired-bank"
            for program, _, _ in entries.values():
                allow_ordered_stores(program)
            originals = [n for n in available if n in ("arithmetic", "scalar-select", "registers", "hybrid")]
            controls = [(name, [name]) for name in available if name != "paired-bank"]
            for arm, names in [
                ("original", originals),
                ("forced", ["paired-bank"]),
                *controls,
                ("open", list(entries)),
            ]:
                if args.only_open and arm != "open":
                    continue
                chosen, tape, metrics = schedule(
                    {name: entries[name][0] for name in names},
                    args.budget,
                    symmetry=args.solver_symmetry,
                    resource_windows=not args.path_windows,
                    choice_floor=args.choice_floor,
                    model_path=(args.model_dir / f"{case_name}-{int(paid)}.pb")
                    if args.model_dir and arm == "open"
                    else None,
                )
                entry = entries[chosen]
                for seed in (3, 123, 9241):
                    replay(case, tape, entry, route[chosen], seed)
                print(
                    json.dumps(
                        dict(
                            case=case_name,
                            charged_addresses=paid,
                            budget=args.budget,
                            arm=arm,
                            chosen=chosen,
                            ops=dict(Counter(op.engine for op in entry[0].ops)),
                            solver_symmetry=args.solver_symmetry,
                            resource_windows=not args.path_windows,
                            alternatives=len(names),
                            words_reserved=entry[0].next_word,
                            **metrics,
                        )
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    main()
