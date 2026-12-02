"""Choose which optional transform rules a plan should run: one boolean axis per rule,
every combination scored by its greedy-neighbourhood min.

    uv run python -m scripts.research.transform_axis [--plan PLAN.json]
        [--rules header-read pointer-increments hash-tail-fold] [--rounds 16] [--json OUT]

Some rules pay only in combination: on the 895 plan header-read alone ties (min 895),
pointer-increments alone loses (896), the pair gives 894 (one neighbourhood run per arm,
docs/research/endpoint-fill.md section 10; the rules land with #252). An additive per-rule model
(emission_rewrite_choices) misses that, so this search builds every subset of the
eligible rules (2^k trials; k is small). Each trial appends its rules, in registry order,
after the plan's own transform list, and is built over the justified points of the
`greedy_neighbourhood` neighbourhood; its score is the min cycles of PROVED and PASSED
builds (strict upstream is checked on the chosen kernel, not per trial), then total lanes,
then the number of points at the min. The empty subset is the
control. Ties go to the smaller subset.

Rule entries (RULES): `name -> Rule(requires=..., after=...)`.
* `requires`: build options that must hold for the rule to have sites (e.g. the hash-tail
  fold rewrites only the final restores of a values-only plan). A rule whose requirements
  fail is not an axis on that plan.
* A rule that rewrites 0 sites in its first trial is dropped from the search without
  building its other subsets (the trial equals the subset without it).

To add a rule, append an entry; order in RULES is the order rules are appended.
"""

from __future__ import annotations

import argparse
import itertools
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from scripts.research.greedy_neighbourhood import PLAN, ROOT, neighbourhood, run_arm


@dataclass(frozen=True)
class Rule:
    """One axis. A transform rule (default: `append=[name]`) or an option delta: `set`
    options, `extend` list options (de-duplicated). Axes sharing an `exclusive` group are
    never combined (e.g. alternative overlap site sets)."""

    requires: dict = field(default_factory=dict)
    note: str = ""
    append: tuple | None = None
    set: dict = field(default_factory=dict)
    extend: dict = field(default_factory=dict)
    exclusive: str | None = None


# W8's overlap site sets on the 895 plan ([round, group, 2] on child-first packets).
R15_8 = [[15, 31, 2], [15, 30, 2], [15, 26, 2], [15, 29, 2], [15, 24, 2], [15, 25, 2], [15, 27, 2], [15, 28, 2]]
R15_16 = R15_8 + [[15, 23, 2], [4, 30, 2], [4, 31, 2], [15, 16, 2], [15, 17, 2], [15, 20, 2], [15, 22, 2], [4, 20, 2]]
W16 = R15_8 + [[4, 30, 2], [4, 31, 2], [15, 16, 2], [15, 17, 2], [15, 22, 2], [4, 29, 2], [4, 21, 2], [15, 21, 2]]
R4_8 = [[4, 30, 2], [4, 31, 2], [4, 20, 2], [4, 24, 2], [4, 29, 2], [4, 21, 2], [4, 26, 2], [4, 0, 2]]
CHILD_FIRST = {"packet_layout": "child-first"}

RULES: dict[str, Rule] = {
    # Must run after packet-grandchild-bank and pure-cse (#252): appended last.
    "header-read": Rule(note="one header vload via the zero word; drop p + 0 addresses (#252)"),
    "pointer-increments": Rule(note="rebase B + 8k addresses by power-of-two steps (#252)"),
    # W3 (#254): sites only at the final restores of a values-only plan.
    "hash-tail-fold": Rule(requires={"values_only": True}, note="round-15 sole-reader fold (#254)"),
    # NW-B (#258). The "costs 3 cycles at 16" result is refuted: those arms had lost the
    # address forms. With forms carried, nine-constant VC takes the 892 recipe to 891
    # (tests/test_891_incumbent_pin.py, #291).
    "vector-constants": Rule(note="small constant vectors from one z == z (#258)"),
    "cached-pair": Rule(append=(), set={"cached_pair_high": "broadcast"}, note="#257"),
    "r15-8": Rule(
        append=(),
        set=CHILD_FIRST,
        extend={"packet_strided_selects": R15_8},
        exclusive="r15",
        note="W8 least-contended-8",
    ),
    "r15-16": Rule(
        append=(),
        set=CHILD_FIRST,
        extend={"packet_strided_selects": R15_16},
        exclusive="r15",
        note="W8 least-contended-16",
    ),
    "w16": Rule(
        append=(),
        set=CHILD_FIRST,
        extend={"packet_strided_selects": W16},
        exclusive="r15",
        note="W8 windowed chooser (window 32)",
    ),
    "r4-8": Rule(append=(), set=CHILD_FIRST, extend={"packet_strided_selects": R4_8}, note="W8 r4-8"),
}
# Order in which transform rules are appended (header-read after packet-grandchild-bank / pure-cse).
APPEND_ORDER = ["vector-constants", "hash-tail-fold", "header-read", "pointer-increments"]


def options_for(base: dict, subset) -> dict:
    opts = json.loads(json.dumps(base))
    rules = []
    for name in subset:
        r = RULES[name]
        rules += list(r.append) if r.append is not None else [name]
        opts.update(r.set)
        for k, v in r.extend.items():
            merged = list(opts.get(k) or [])
            merged += [x for x in v if x not in merged]
            opts[k] = merged
    rules = sorted(set(rules), key=lambda n: APPEND_ORDER.index(n) if n in APPEND_ORDER else len(APPEND_ORDER))
    opts["transform"] = list(opts.get("transform") or []) + rules
    return opts


def compatible(subset) -> bool:
    groups = [RULES[n].exclusive for n in subset if RULES[n].exclusive]
    return len(groups) == len(set(groups))


def eligible(options: dict, names: list[str]) -> list[str]:
    return [n for n in names if all(options.get(k) == v for k, v in RULES[n].requires.items())]


def score(rows: dict) -> tuple:
    good = [r for r in rows.values() if r.get("proved") and r.get("passed")]
    if not good:
        return (10**9, 10**9, 0)
    best = min(r["cycles"] for r in good)
    return (best, min(r["lanes"] for r in good), -sum(r["cycles"] == best for r in good))


def search(
    plan: dict, names: list[str], rounds: int, out: Path, encoding: str | None, max_size: int | None = None
) -> dict:
    base = dict(plan["build_options"])
    if encoding:  # same rule as greedy_neighbourhood.main: address forms imply a graded build
        base["execution_contract"] = "graded"
    points = neighbourhood(base, justified_only=True)
    names = eligible(base, names)
    dead: set[str] = set()  # axes with zero sites: every subset containing them is skipped
    zero: set[str] = set()
    failed: set[str] = set()
    failed_sets: list[frozenset] = []  # a failed trial skips only its supersets
    trials = {}
    for k in range(min(len(names), max_size if max_size is not None else len(names)) + 1):
        for subset in itertools.combinations(names, k):
            if dead & set(subset) or not compatible(subset) or any(f <= set(subset) for f in failed_sets):
                continue
            opts = options_for(base, subset)
            tag = "+".join(subset) or "control"
            (out / tag).mkdir(parents=True, exist_ok=True)
            rows = run_arm(tag[:40], plan, opts, rounds, out / tag, encoding, points)
            built = [r for r in rows.values() if "error" not in r]
            if not built:
                # Every build failed (e.g. a rule this compiler does not have): an error, not
                # "zero sites". Record it and stop searching subsets with these rules.
                failed.add(tag)
                failed_sets.append(frozenset(subset))
            for name in subset:
                if RULES[name].append is not None:
                    continue  # option deltas report no transform sites of their own
                if built and all(r.get("transform_sites", {}).get(name, 0) == 0 for r in built):
                    zero.add(name)
                    dead.add(name)
            for r in rows.values():
                r.pop("instrs", None)
            trials[tag] = {
                "rules": list(subset),
                "score": score(rows),
                "cycles": {lab: r.get("cycles") for lab, r in rows.items()},
            }
            print(
                f"{tag:45} min {trials[tag]['score'][0]}  lanes {trials[tag]['score'][1]}  "
                f"points at min {-trials[tag]['score'][2]}",
                flush=True,
            )
    best = min(trials.values(), key=lambda t: (t["score"], len(t["rules"])))
    return {
        "rules_searched": names,
        "dropped_zero_sites": sorted(zero),
        "failed_trials": sorted(failed),
        "trials": trials,
        "best": best,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--plan", type=Path, default=PLAN)
    ap.add_argument(
        "--rules",
        nargs="*",
        default=["header-read", "pointer-increments", "hash-tail-fold"],
        help=f"axes to search (known: {', '.join(RULES)})",
    )
    ap.add_argument("--rounds", type=int, default=16)
    ap.add_argument("--max-size", type=int, help="largest subset to try (2^k grows fast)")
    ap.add_argument("--address-encoding", default="aa" + "b" * 30)
    ap.add_argument(
        "--out", type=Path, default=ROOT / "artifacts" / "transform-axis" / time.strftime("run-%Y%m%d-%H%M%S")
    )
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()
    unknown = [r for r in args.rules if r not in RULES]
    if unknown:
        ap.error(f"unknown rules {unknown}; known: {list(RULES)}")
    plan = json.loads(args.plan.read_text())
    result = search(plan, args.rules, args.rounds, args.out, args.address_encoding or None, args.max_size)
    print("best:", result["best"]["rules"] or "(control)", "score", result["best"]["score"])
    if args.json:
        args.json.write_text(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
