"""Compare the Hall interval bounds against exhaustive calendars in an isolated process."""

from pathlib import Path
import subprocess
import sys


def test_flank_hall_bounds():
    subprocess.run([sys.executable, __file__], check=True)


if __name__ == "__main__":
    from itertools import combinations_with_replacement, product

    root = Path(__file__).resolve().parents[1]
    research = root / "docs/research"
    sys.path[:0] = [
        str(root),
        str(root / "packages/cpsat_lab"),
        str(research / "native-flow-flank-repairs"),
        str(research / "native-proof-strength"),
        str(research / "native-terminal-resource-fans"),
    ]
    import constant_arm

    constant_arm.HORIZON = 3
    intervals = list(combinations_with_replacement(range(3), 2))
    for engine in ("cumul_flow", "cumul_load"):
        capacity = constant_arm.CAPACITY[engine]
        jobs = [(engine, i) for i in range(3)]
        for windows in combinations_with_replacement(intervals, 3):
            schedules = [
                dates
                for dates in product(*(range(r, d + 1) for r, d in windows))
                if max(dates.count(t) for t in dates) <= capacity
            ]
            bounds = [r for r, _ in windows] + [-d for _, d in windows]
            try:
                changes = constant_arm.resource_bounds(bounds, jobs, 3)
            except ValueError:
                assert not schedules, windows
                continue
            assert schedules, windows
            for i, lower in changes.items():
                assert all((dates[i] if i < 3 else -dates[i - 3]) >= lower for dates in schedules), (windows, changes)
