"""Small placement and alias controls; executed in a child process."""

from itertools import product
from pathlib import Path
import sys

from solver.retained_payloads import Payload, allocate

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "docs" / "research" / "ssa-gather-fields"))
from packed_forwarding import certify_rebinding, rebind, stage_versions  # noqa: E402
from packed_placement import Physical, PlacementError  # noqa: E402
from types import SimpleNamespace


def exact(payloads, reads, busy):
    # Enumerate register locations and check conflicts one register/tick at a time.
    best = sum(cost for _, cost in reads)
    for bases in product(*(range(len(busy) - p.width + 1) for p in payloads)):
        locations = [set(range(base, base + p.width)) for base, p in zip(bases, payloads, strict=True)]
        if sum(map(len, locations)) != len(set.union(*locations)):
            continue
        missed = sum(
            cost
            for t, cost in reads
            if any(
                (busy[word] >> tick) & 1
                for p, regs in zip(payloads, locations, strict=True)
                for word in regs
                for tick in range(p.start, t + 1)
            )
        )
        best = min(best, missed)
    return best


def storage_controls():
    payloads = [Payload(1, 2), Payload(2, 1)]
    reads = [(3, 2), (5, 3)]
    for busy in ([0, 0, 0], [0, 0, 1 << 4], [0, 0], [0, 1 << 1, 0], [1 << 1, 0, 0, 1 << 5]):
        result = allocate(payloads, reads, busy, mode="open", budget=1)
        assert result["cost"] == result["bound"] == exact(payloads, reads, busy)
        assert result["status"] == "OPTIMAL"
    assert allocate(payloads, reads, [0, 0, 1 << 4], mode="open", budget=1)["keep"] == [True, False]
    assert allocate(payloads, reads, [0, 0], mode="retain", budget=1)["status"] == "INFEASIBLE"


def binding_controls():
    # An unrelated grayscale block: eight computed components are staged through
    # one original store. A later writer overwrites the old source bank.
    tape = [
        {"alu": [("+", 16 + i, 40 + i, 60) for i in range(8)]},
        {"store": [("vstore", 1, 16)]},
        {"alu": [("^", 16, 71, 70)]},
        {"alu": [("+", 72, 16, 70)]},
    ]
    ops = [
        {"id": n, "cycle": t, "slot": slot, "engine": e}
        for n, (t, e, slot) in enumerate(
            (t, e, slot) for t, b in enumerate(tape) for e, slots in b.items() for slot in slots
        )
    ]
    f = Physical({"ssa_ops": [], "vreg_to_addr": {}, "ops": ops}, tape)
    offer = SimpleNamespace(candidate={"all_table_word_writers": [[8]] * 8})
    banks = stage_versions(f, offer)
    words, edits = rebind(f, banks, [100])
    assert certify_rebinding(f, edits, banks, words, {3})["checked_dispatch_input_words"] == 8
    wrong = dict(edits)
    wrong[(1, "store", 0)] = ("vstore", 1, 101)
    try:
        certify_rebinding(f, wrong, banks, words, {3})
    except PlacementError as error:
        assert "changed reaching operand" in str(error)
    else:
        raise AssertionError("accepted an offset store payload")
    try:
        certify_rebinding(f, edits, banks, words[::-1], {3})
    except PlacementError as error:
        assert "retained word differs" in str(error)
    else:
        raise AssertionError("accepted an incorrectly ordered table")


def shared_work_controls():
    from solver.live_work import minimum_granted_groups, reach

    # Two pipeline results depend on one expensive shared computation. Its
    # cost is retired only after both consumers receive replacement results.
    parents = {"out": {"left", "right"}, "left": {"shared"}, "right": {"shared"}, "shared": set()}
    roots = {"out"}
    weights = {"out": 1, "left": 2, "right": 3, "shared": 7}
    groups = {"L": {"left"}, "R": {"right"}}
    for target in (0, 1, 8, 10, 11, 13):
        exact = []
        for active in product((False, True), repeat=len(groups)):
            grants = set().union(*(values for keep, values in zip(active, groups.values(), strict=True) if keep))
            if sum(weights[n] for n in reach(roots, parents, grants)) <= target:
                exact.append(sum(active))
        result = minimum_granted_groups(parents, roots, set(), groups, weights, target, 1)
        assert result["minimum_groups"] == min(exact, default=None)
        assert result["status"] == ("OPTIMAL" if exact else "INFEASIBLE")
    try:
        minimum_granted_groups(parents, roots, set(), {"L": {"left"}, "S": {"shared"}}, weights, 1, 1)
    except ValueError as exc:
        assert "antichain" in str(exc)
    else:
        raise AssertionError("nested free results mispriced")


def paid_grant_controls():
    from itertools import combinations
    from solver.live_work import minimum_granted_groups, reach

    parents = {"out": {"x", "y"}, "x": {"shared"}, "y": {"shared"}, "shared": set()}
    weights = {"out": 1, "x": 4, "y": 2, "shared": 5}
    groups = {"x": {"x"}, "y": {"y"}}
    costs = {"x": 5, "y": 1}
    for target in (6, 7, 11, 12):
        witnesses = []
        for n in range(3):
            for selection in combinations(groups, n):
                total = sum(weights[k] for k in reach({"out"}, parents, set(selection))) + sum(
                    costs[k] for k in selection
                )
                if total <= target:
                    witnesses.append(n)
        proof = minimum_granted_groups(parents, {"out"}, set(), groups, weights, target, 1, replacement_costs=costs)
        assert proof["minimum_groups"] == min(witnesses, default=None)
        if witnesses:
            assert proof["witness_total_work"] == proof["witness_remaining_work"] + sum(
                costs[k] for k in proof["witness"]
            )
            assert proof["witness_total_work"] <= target


if __name__ == "__main__":
    storage_controls()
    binding_controls()
    shared_work_controls()
    paid_grant_controls()
