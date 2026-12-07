"""Check the resource separator against an independent exhaustive slot matcher."""

from importlib.util import module_from_spec, spec_from_file_location
from itertools import product
from pathlib import Path
import sys

PATH = Path(__file__).resolve().parents[1] / "docs/research/native-suffix-projection/hall.py"


def load_study():
    spec = spec_from_file_location("native_central_hall", PATH)
    module = module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def exhaustive(cohorts, calendars):
    allowed = [
        [(engine, tick) for engine, begin, end in row.windows for tick in range(begin, end)]
        for row in cohorts
        for _ in range(row.demand)
    ]
    for assignment in product(*allowed):
        if all(
            assignment.count((engine, tick)) <= cap
            for engine, slots in calendars.items()
            for tick, cap in enumerate(slots)
        ):
            return True
    return False


def test_hall_matches_small_exact_calendars():
    hall = load_study()
    windows = [
        (("alu", 0, 1),),
        (("alu", 0, 2),),
        (("valu", 0, 1),),
        (("alu", 1, 2), ("valu", 0, 1)),
    ]
    for selected in product(windows, repeat=3):
        cohorts = [hall.Cohort(1, band) for band in selected]
        for capacities in product(range(2), repeat=3):
            calendars = {"alu": list(capacities[:2]), "valu": list(capacities[2:])}
            result = hall.cover(cohorts, calendars)
            assert (result["routed"] == result["demand"]) == exhaustive(cohorts, calendars)
            if result["cut"]:
                assert result["cut"]["demand"] > result["cut"]["capacity"]


def test_two_engines_show_exact_overload_and_escape():
    hall = load_study()
    primary = hall.Cohort(2, (("alu", 1, 3),))
    alternate = hall.Cohort(1, (("alu", 1, 3), ("valu", 1, 2)))
    calendar = {"alu": [1, 1, 1, 1], "valu": [1, 0, 1, 1]}
    result = hall.cover([primary, alternate], calendar)
    assert result["cut"] == {
        "cohorts": [0, 1],
        "windows": {"alu": [[1, 3]], "valu": [[1, 2]]},
        "capacity": 2,
        "demand": 3,
    }
    assert hall.certify_windows([primary, alternate], calendar, result["cut"]["windows"]) == {
        "cohorts": 2,
        "capacity": 2,
        "demand": 3,
        "deficit": 1,
    }
    calendar["valu"][1] = 1
    assert hall.cover([primary, alternate], calendar)["routed"] == 3
