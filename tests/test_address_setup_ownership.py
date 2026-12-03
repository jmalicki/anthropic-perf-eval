"""Address setup credit requires every consumer of each physical issue to retire."""

from pathlib import Path
import os
import subprocess
import sys

from scripts.research.address_setup_ownership import exclusive_consumers


def test_shared_paths_and_surviving_reader():
    users = {0: [1, 2], 1: [4], 2: [5], 3: [4, 6], 4: [5]}
    owners = exclusive_consumers(users, {4, 5}, {0, 1, 2, 3, 7})
    assert owners == {0: {4, 5}, 1: {4}, 2: {5}, 4: {4}, 5: {5}}


def test_pricing_matches_independent_address_subsets():
    # Import pip OR-Tools in a process independent of the Rust scheduler.
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [sys.executable, str(Path(__file__).resolve())],
        check=True,
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(root)},
    )


if __name__ == "__main__":
    from itertools import combinations

    from scripts.research.address_setup_ownership import price_setup

    addresses = [(cycle, "valu", 0) for cycle in range(5)]
    requirements = [
        ({0, 1}, "valu", [5]),
        ({1, 2}, "alu", [5, 7]),
        ({1, 2, 3}, "valu", [7]),
        ({4}, "valu", [9]),
        ({4}, "flow", [9]),
    ]
    rows = [
        {
            "kind": "setup",
            "issue": (i, engine, 0),
            "rounds": rounds,
            "requires": [addresses[k] for k in sorted(required)],
        }
        for i, (required, engine, rounds) in enumerate(requirements)
    ]
    for rounds in ({5, 7}, {5, 7, 9}):
        for limit in range(6):
            result = price_setup(rows, rounds, limit, 1.0)

            def credit(subset):
                return sum(
                    (8 if engine == "valu" else 1)
                    for required, engine, owner in requirements
                    if engine != "flow" and set(owner) <= rounds and required <= subset
                )

            best = max(credit(set(items)) for items in combinations(range(5), limit))
            selected = {addresses.index(address) for address in result["selected"]}
            assert len(selected) <= limit
            assert result["status"] == "OPTIMAL"
            assert result["setup_lanes"] == result["upper_bound"] == credit(selected) == best
