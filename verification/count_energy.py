"""Regenerate/check the offline Stage 2 -> Stage 1 interval-energy proof manifest."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from z3 import And, Bool, If, Ints, Not

from verification.rewrites import _refute

PATH = Path(__file__).resolve().parents[1] / "solver/count_bounds/interval_energy.json"


def obligations():
    a, b, c, d, price, bg, cap = Ints("a b c d price bg cap")
    head, start, tail, r, q, m, upper = Ints("head start tail r q m upper")
    selected = Bool("selected")
    # Each formula describes a counterexample. Induct the sum step over each finite
    # collection (operations, engines, cycles), starting from 0 <= 0.
    return {
        "mode-lower-charge": If(a <= b, a, b) > If(selected, a, b),
        "eligible-issue-contained": And(
            head <= start,
            start + 1 + tail <= m,
            m <= upper,
            r <= head,
            q <= tail,
            Not(And(r <= start, start < upper - q)),
        ),
        "drop-unselected-charge": And(a >= 0, If(selected, a, 0) > a),
        "weighted-capacity": And(price >= 0, a + bg <= cap, price * a > price * (cap - bg)),
        "sum-induction": And(a <= b, c <= d, a + c > b + d),
    }


def prove():
    checked = {}
    for name, counterexample in obligations().items():
        _, result, _, _ = _refute(name, counterexample)
        if result != "unsat":
            raise ValueError(f"{name}: {result}")
        checked[name] = hashlib.sha256(counterexample.sexpr().encode()).hexdigest()
    return {
        "rule": "count-bounds/interval-energy@1",
        "target": "count-bounds-v1, unit issue, latency 1, makespan = last issue + 1",
        "vector_lanes": 8,
        "assumptions": [
            "One physical mode per present op; each consumes its slots in its issue cycle.",
            "Every engine price is a nonnegative integer and fixed background counts against capacity.",
            "Each included op has head <= issue and issue + 1 + tail <= makespan <= inclusive upper.",
            "Each selected op is counted once; shared setup presence is its consumer OR or external.",
        ],
        "consequence": "For head >= r and tail >= q, total selected minimum mode charge <= weighted free capacity in [r, upper - q).",
        "counterexample_sha256_unsat": checked,
    }


def check_registered_rule():
    record = prove()
    result = "unsat" if record == json.loads(PATH.read_bytes()) else "manifest mismatch"
    return "CE1-interval-energy", result, 0.0, {}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="write the regenerated manifest")
    args = parser.parse_args()
    record = prove()
    raw = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode()
    if args.write:
        PATH.write_bytes(raw)
    elif PATH.read_bytes() != raw:
        raise SystemExit("checked proof differs from registered manifest")
    print(
        f"{len(record['counterexample_sha256_unsat'])} obligations UNSAT; manifest sha256 {hashlib.sha256(raw).hexdigest()}"
    )


if __name__ == "__main__":
    main()
