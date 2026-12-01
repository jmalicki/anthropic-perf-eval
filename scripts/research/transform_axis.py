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
    requires: dict = field(default_factory=dict)
    note: str = ""


RULES: dict[str, Rule] = {
    # Must run after packet-grandchild-bank and pure-cse (#252): appended last.
    "header-read": Rule(note="one header vload via the zero word; drop p + 0 addresses (#252)"),
    "pointer-increments": Rule(note="rebase B + 8k addresses by power-of-two steps (#252)"),
    # W3 (#254): sites only at the final restores of a values-only plan.
    "hash-tail-fold": Rule(requires={"values_only": True}, note="round-15 sole-reader fold (#254)"),
}


def eligible(options: dict, names: list[str]) -> list[str]:
    return [n for n in names if all(options.get(k) == v for k, v in RULES[n].requires.items())]


def score(rows: dict) -> tuple:
    good = [r for r in rows.values() if r.get("proved") and r.get("passed")]
    if not good:
        return (10**9, 10**9, 0)
    best = min(r["cycles"] for r in good)
    return (best, min(r["lanes"] for r in good), -sum(r["cycles"] == best for r in good))


def search(plan: dict, names: list[str], rounds: int, out: Path, encoding: str | None) -> dict:
    base = dict(plan["build_options"])
    if encoding:  # same rule as greedy_neighbourhood.main: address forms imply a graded build
        base["execution_contract"] = "graded"
    points = neighbourhood(base, justified_only=True)
    names = eligible(base, names)
    dead: set[str] = set()
    zero: set[str] = set()
    failed: set[str] = set()
    trials = {}
    for k in range(len(names) + 1):
        for subset in itertools.combinations(names, k):
            if dead & set(subset):
                continue
            opts = dict(base, transform=list(base.get("transform") or []) + list(subset))
            tag = "+".join(subset) or "control"
            (out / tag).mkdir(parents=True, exist_ok=True)
            rows = run_arm(tag[:40], plan, opts, rounds, out / tag, encoding, points)
            built = [r for r in rows.values() if "error" not in r]
            if not built:
                # Every build failed (e.g. a rule this compiler does not have): an error, not
                # "zero sites". Record it and stop searching subsets with these rules.
                failed.add(tag)
                dead.update(subset)
            for name in subset:
                if built and all(r.get("transform_sites", {}).get(name, 0) == 0 for r in built):
                    zero.add(name)
                    dead.add(name)
            for r in rows.values():
                r.pop("instrs", None)
            trials[tag] = {"rules": list(subset), "score": score(rows),
                           "cycles": {lab: r.get("cycles") for lab, r in rows.items()}}
            print(f"{tag:45} min {trials[tag]['score'][0]}  lanes {trials[tag]['score'][1]}  "
                  f"points at min {-trials[tag]['score'][2]}", flush=True)
    best = min(trials.values(), key=lambda t: (t["score"], len(t["rules"])))
    return {"rules_searched": names, "dropped_zero_sites": sorted(zero), "failed_trials": sorted(failed),
            "trials": trials, "best": best}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--plan", type=Path, default=PLAN)
    ap.add_argument("--rules", nargs="*", default=list(RULES))
    ap.add_argument("--rounds", type=int, default=16)
    ap.add_argument("--address-encoding", default="aa" + "b" * 30)
    ap.add_argument("--out", type=Path,
                    default=ROOT / "artifacts" / "transform-axis" / time.strftime("run-%Y%m%d-%H%M%S"))
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()
    unknown = [r for r in args.rules if r not in RULES]
    if unknown:
        ap.error(f"unknown rules {unknown}; known: {list(RULES)}")
    plan = json.loads(args.plan.read_text())
    result = search(plan, args.rules, args.rounds, args.out, args.address_encoding or None)
    print("best:", result["best"]["rules"] or "(control)", "score", result["best"]["score"])
    if args.json:
        args.json.write_text(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
