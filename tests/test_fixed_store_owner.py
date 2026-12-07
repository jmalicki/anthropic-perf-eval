from collections import Counter

import problem
from scripts.research.fixed_store_owner import address_bank, route_two_fields


def test_two_field_bank_covers_all_binary_predicates():
    addresses, selected, predicate = 16, 40, 56
    fields = tuple(
        tuple((64 + 16 * field + 2 * lane, 65 + 16 * field + 2 * lane) for lane in range(problem.VLEN))
        for field in range(2)
    )
    outputs = (96, 104)
    offset, base = 32, 24
    setup = list(address_bank(addresses, 0, 1, offset))
    route = list(route_two_fields(fields, predicate, addresses, selected, outputs))
    assert Counter(
        {engine: sum(len(row.get(engine, ())) for row in route) for engine in ("flow", "load", "store")}
    ) == {
        "flow": 2,
        "load": 2,
        "store": 32,
    }
    memory = list(range(128))
    for mask in range(1 << problem.VLEN):
        machine = problem.Machine(memory.copy(), setup + route, problem.DebugInfo({}), n_cores=1)
        scratch = machine.cores[0].scratch
        scratch[0], scratch[1] = base, 1
        choices = [(mask >> lane) & 1 for lane in range(problem.VLEN)]
        scratch[predicate : predicate + problem.VLEN] = choices
        for arms in fields:
            for false, true in arms:
                scratch[false], scratch[true] = 19 * false, 29 * true
        expected = [[scratch[arm[bit]] for arm, bit in zip(arms, choices, strict=True)] for arms in fields]
        machine.run()
        for dest, result in zip(outputs, expected, strict=True):
            assert scratch[dest : dest + problem.VLEN] == result
        start = base + offset
        assert machine.mem[:start] == memory[:start]
        assert machine.mem[start + 3 * problem.VLEN :] == memory[start + 3 * problem.VLEN :]
