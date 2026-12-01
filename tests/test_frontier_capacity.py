"""Compare edge-window certificates with direct enumeration of small schedules."""

from collections import Counter
from itertools import combinations

from scripts.research.frontier_capacity import ARITH, CAPACITY, upper_bound


def exact_prefix(engines, parents, width):
    states = {frozenset()}
    for _ in range(width):
        after = set()
        for done in states:
            ready = [i for i, ps in enumerate(parents) if i not in done and set(ps) <= done]
            for size in range(len(ready) + 1):
                for issued in combinations(ready, size):
                    usage = Counter(engines[i] for i in issued)
                    if all(n <= CAPACITY[e] for e, n in usage.items()):
                        after.add(done.union(issued))
        states = after
    return max(sum(ARITH.get(engines[i], 0) for i in state) for state in states)


def test_shared_parent_load_gate_and_output_store_gate():
    engines = ["load", "load", "load", "flow", "valu", "valu", "alu", "store", "store", "store"]
    pred = [[], [], [], [], [0, 1, 3], [1, 2, 3], [1], [4], [5], [6]]
    succ = [[j for j, ps in enumerate(pred) if i in ps] for i in range(len(pred))]
    order = list(range(len(engines)))
    for graph, seq in [(pred, order), (succ, order[::-1])]:
        for k in (1, 2, 3):
            exact = exact_prefix(engines, graph, k)
            bound = upper_bound(engines, graph, seq, k, False, ARITH)
            assert bound >= exact
            if k == 2 and graph is pred:
                # One FLOW and two LOAD slots can enable just one vector result.
                # The fractional relaxation can use thirds of all three loads.
                assert exact == 9
                assert bound > exact
