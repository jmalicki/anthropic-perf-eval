import os
from pathlib import Path

import pytest
from scripts.research.reduced_exact import BASE, HALF, bundles, extract, solve, run


@pytest.mark.deep
def test_read_before_overwrite_allows_same_cycle_and_raw_does_not():
    tape = [
        {'load': [['vload', 40, 1]]},
        {'alu': [['^', 90, 42, 2]], 'load': [['vload', 42, 3]]},
    ]
    ops, edges = extract(tape, {'slots': [[0, 'load', 0], [1, 'alu', 0], [1, 'load', 0]]})
    assert (0, 1, 1) in edges
    assert (1, 2, 0) in edges
    assert (0, 2, 1) in edges
    for caps in (BASE, HALF):
        result = solve(ops, edges, caps, 5)
        assert result['status'] == 'OPTIMAL' and result['upper_bound'] == 2
        scratch = [0] * 1536
        scratch[1], scratch[3], scratch[2] = 0, 8, 99
        observed, _, cycles = run(bundles(ops, result['times']), list(range(32)), scratch, caps)
        assert observed[90] == 2 ^ 99 and cycles == 2


def test_collision_and_control_flow_are_rejected():
    with pytest.raises(ValueError, match='collision'):
        extract([{'load': [['vload', 20, 1], ['vload', 22, 2]]}],
                {'slots': [[0, 'load', 0], [0, 'load', 1]]})
    with pytest.raises(ValueError, match='straight-line'):
        extract([{'flow': [['jump', 0]]}], {'slots': [[0, 'flow', 0]]})


def test_backward_slice_tracks_selected_lanes_and_same_bundle():
    from scripts.research.reduced_exact import backward_slots
    tape = [
        {'load': [['vload', 40, 1]]},
        {'alu': [['^', 90, 42, 2]], 'load': [['vload', 42, 3]]},
        {'flow': [['vselect', 100, 10, 43, 42]]},
    ]
    spec = {'start_pc': 0, 'endpoints': [{'slot': [1, 'alu', 0], 'lanes': [0]},
                                        {'slot': [2, 'flow', 0], 'lanes': [0]}],
            'live_in_words': [10], 'memory_immutable': True}
    assert backward_slots(tape, spec) == [[0, 'load', 0], [1, 'alu', 0],
                                          [1, 'load', 0], [2, 'flow', 0]]
    spec['memory_immutable'] = False
    with pytest.raises(ValueError, match='memory_immutable'):
        backward_slots(tape, spec)


def test_public_fixture_backwards_recovers_nine_when_cache_available():
    import json
    from scripts.research.reduced_exact import backward_slots
    kernel = Path(os.environ.get("PUBLIC_880_TAPE", "artifacts/public-kernels/880.kernel.json"))
    if not kernel.exists(): pytest.skip('public archive not fetched')
    tape = json.loads(kernel.read_text())['instrs']
    spec = json.loads(Path('scripts/research/reduced_880_even.json').read_text())
    assert backward_slots(tape, spec) == [[37, 'load', 0], [38, 'alu', 10], [38, 'load', 0],
                                         [39, 'alu', 7], [39, 'load', 0], [40, 'alu', 5],
                                         [40, 'load', 0], [41, 'alu', 3], [51, 'flow', 0]]


@pytest.mark.deep
def test_public_even_compact_39_word_witness_when_cache_available():
    import json
    import random
    kernel = Path(os.environ.get("PUBLIC_880_TAPE", "artifacts/public-kernels/880.kernel.json"))
    if not kernel.exists(): pytest.skip('public archive not fetched')
    tape = json.loads(kernel.read_text())['instrs']
    spec = json.loads(Path('scripts/research/reduced_880_even.json').read_text())
    ops, edges = extract(tape, spec)
    mapping = {**{742 + i: i for i in range(15)}, **{16 + i: 15 + i for i in range(8)},
               **{914 + i: 23 + i for i in range(8)},
               **{570 + 2*i: 31 + 2*i for i in range(4)},
               **{894 + 2*i: 32 + 2*i for i in range(4)}}
    assert set(mapping.values()) == set(range(39))
    compact = [{**op, 'slot': [op['slot'][0], *[mapping[x] for x in op['slot'][1:]]]} for op in ops]
    for caps in (BASE, HALF):
        result = solve(ops, edges, caps, 5)
        code = bundles(compact, result['times'])
        for seed in range(128):
            rng = random.Random(seed)
            mem = [rng.getrandbits(32) for _ in range(128)]
            scratch = [rng.getrandbits(32) for _ in range(1536)]
            for i in range(4):
                scratch[31+2*i] = 8*i if seed % 2 == 0 else (i//2)*3
                scratch[15+2*i] = rng.randrange(2)
            initial = scratch[:]
            actual, memory, cycles = run(code, mem, scratch, caps)
            assert memory == mem and cycles == 5
            for i in range(4):
                pointer = initial[31+2*i]
                assert actual[32+2*i] == initial[8+2*i] ^ mem[pointer+2]
                assert actual[23+2*i] == mem[pointer+initial[15+2*i]]


@pytest.mark.parametrize("opcode", ["//", "cdiv", "%"])
def test_unused_vector_lane_preserves_its_divisor(opcode):
    tape = [{"load": [["const", 11, 1]]}, {"valu": [[opcode, 20, 30, 10]]}]
    spec = {"start_pc": 0, "endpoints": [{"slot": [1, "valu", 0], "lanes": [0]}],
            "memory_immutable": True}
    ops, edges = extract(tape, spec)
    scratch = [1] * 64
    scratch[11] = 0
    plan = solve(ops, edges, BASE, 5)
    reduced, _, cycles = run(bundles(ops, plan["times"]), [], scratch, BASE)
    expected, _, _ = run(tape, [], scratch, BASE)
    assert reduced[20] == expected[20]
    assert cycles == plan["upper_bound"] == 2


def test_standalone_issue_times_remove_idle_bundles_without_splitting_a_tie():
    from scripts.research.reduced_exact import compact_issue_times

    assert compact_issue_times([5, 2, 5, 9]) == [1, 0, 1, 2]
