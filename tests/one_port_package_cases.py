"""Finite controls for conditional FLOW refunds and physical scalar select lowering."""

from itertools import combinations, permutations

import pytest

from scripts.kernel_lift import simulator_cycles
from scripts.research.one_port_packages import OnePort, Package
from scripts.research.scalar_select_calendar import analyze, flow_busy, materialize


def brute_force(port, chosen):
    windows = [window for i in chosen for window in port.packages[i].windows]
    free = set(range(port.horizon)) - port.busy
    free.update(port.packages[i].refund for i in chosen if port.packages[i].refund is not None)
    return any(
        all(start <= tick <= end for tick, (start, end) in zip(times, windows, strict=True))
        for times in permutations(free, len(windows))
    )


@pytest.mark.parametrize(
    "busy,packages",
    [
        ({0, 1}, {0: Package(((2, 2),), 0), 1: Package(((0, 0),), 1), 2: Package(((1, 1),))}),
        ({0, 1, 2}, {0: Package(((1, 1),), 0), 1: Package(((0, 0),), 1), 2: Package(((0, 2),), 2)}),
        ({0, 1}, {0: Package(((0, 2), (1, 3)), 0), 1: Package(((3, 2),), 1), 2: Package(((0, 3),))}),
        ({1, 2}, {0: Package((), 1), 1: Package(((1, 1),)), 2: Package(((2, 2),))}),
    ],
)
def test_hall_edf_and_time_indexed_equivalence(busy, packages):
    port = OnePort(4, busy, packages)
    rows = port.hall_rows()
    best = 0
    for count in range(len(packages) + 1):
        for chosen in combinations(packages, count):
            feasible = brute_force(port, chosen)
            projected = all(packages[i].viable for i in chosen) and all(
                sum(weight for i, weight in terms if i in chosen) <= capacity for terms, capacity in rows.items()
            )
            assert projected == feasible
            assert (port.assign(chosen) is not None) == feasible
            for mode in ("hall", "time-indexed"):
                result = port.solve(0.1, formulation=mode, fixed={i: i in chosen for i in packages})
                assert (result.chosen == chosen) == feasible
                if feasible:
                    assert result.upper_bound == len(chosen)
            if feasible:
                best = max(best, len(chosen))
    for mode in ("hall", "time-indexed"):
        result = port.solve(0.1, formulation=mode)
        assert result.chosen is not None
        assert len(result.chosen) == result.upper_bound == best


def test_budget_fallback_and_invalid_refund():
    port = OnePort(2, {0}, {0: Package(((0, 0),), 0), 1: Package(((1, 1),))})
    result = port.solve(0, warm=(0,))
    assert result.status == "BUDGET_EXHAUSTED"
    assert result.chosen == (0,)
    assert result.calendar == ((0, 0, 0),)
    assert result.deterministic_time == 0
    assert port.solve(0, fixed={1: True}, warm=(0,)).chosen is None
    with pytest.raises(ValueError, match="distinct busy tick"):
        OnePort(2, {0}, {0: Package((), 0), 1: Package((), 0)})
    with pytest.raises(ValueError, match="distinct busy tick"):
        OnePort(2, {0}, {0: Package((), 1)})


def select_tape():
    copies = [["+", 48 + i, 32 + i, 0] for i in range(16)]
    return {
        "forest_height": 10,
        "batch_size": 256,
        "rounds": 16,
        "instrs": [
            {"load": [["const", 100, 128], ["const", 101, 1]]},
            {"valu": [["vbroadcast", 8, 101], ["vbroadcast", 32, 100], ["vbroadcast", 40, 101]]},
            {"alu": copies[:12]},
            {"alu": copies[12:]},
            {"flow": [["vselect", 64, 8, 48, 56]]},
            {},
            {"alu": [], "flow": []},
            {"alu": []},
            {"alu": []},
            {"alu": []},
            {"alu": []},
            {"store": [["vstore", 100, 64]]},
        ],
    }


def test_real_client_requires_exclusive_arms_and_preserves_versions():
    tape = select_tape()
    ops, reads, offers = analyze(tape["instrs"])
    (offer_id,) = offers
    code = tape["instrs"]
    packages = {offer_id: offers[offer_id].versions}
    sparse = [bundle if any(bundle.values()) else {} for bundle in code]
    port = OnePort(len(sparse), flow_busy(sparse), packages)
    for formulation in ("hall", "time-indexed"):
        assert port.solve(0.1, formulation=formulation).chosen == ()

    port = OnePort(len(code), flow_busy(code), packages)
    result = port.solve(0.1)
    assert result.chosen == (offer_id,)
    assert len(result.calendar) == 8
    output, checked = materialize(tape, ops, reads, offers, result.chosen, result.calendar)
    assert checked > 24
    output_code = output["instrs"]
    assert [bool(row) for row in output_code] == [bool(row) for row in code]
    assert simulator_cycles(output_code) == simulator_cycles(code)
    assert any(tick == 4 for _, _, tick in result.calendar)
    uncharged = tuple((i, lane, 5 if tick == 4 else tick) for i, lane, tick in result.calendar)
    with pytest.raises(ValueError, match="charged source rows"):
        materialize(tape, ops, reads, offers, result.chosen, uncharged)
    assert sum(len(bundle.get("alu", ())) for bundle in output["instrs"]) == 0
    assert sum(len(bundle.get("flow", ())) for bundle in output["instrs"]) == 8

    incomplete = {field: value for field, value in tape.items() if field != "rounds"}
    with pytest.raises(ValueError, match="rounds"):
        materialize(incomplete, ops, reads, offers, result.chosen, result.calendar)
    with pytest.raises(ValueError, match="n_nodes"):
        materialize(tape | {"n_nodes": 1023}, ops, reads, offers, result.chosen, result.calendar)

    wrong = ((offer_id, 0, 1), *result.calendar[1:])
    with pytest.raises(ValueError, match="reaching scratch value"):
        materialize(tape, ops, reads, offers, result.chosen, wrong)

    tape["instrs"][5] = {"alu": [["+", 90, 48, 0]]}
    assert not analyze(tape["instrs"])[2]
