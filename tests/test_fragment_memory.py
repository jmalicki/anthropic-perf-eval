from dataclasses import replace

import pytest

from scripts.research.public_861_child_slice import descriptor, expected_effects, geometry
from solver.count_bounds.fragment_memory import EntryWord, FragmentMemory, WordRegion
from solver.count_bounds.memory_effects import Base, Case, Layout


def test_dynamic_frame_reads_outputs_and_preservation():
    entry = [20, 4, 22, 23, 24, 25, 26, 27, 28, 29]
    spec = FragmentMemory(
        reads={"packet": WordRegion(Base("ptr"), 3), "alias": WordRegion(Base("other"), 2)},
        writes={"out": WordRegion(Base("ptr"), 2), "alias": WordRegion(Base("other"), 1)},
        borrowed=(WordRegion(7, 1),),
        disposable=(WordRegion(8, 1),),
        entry_bases={"ptr": EntryWord("memory", 1), "other": EntryWord("scratch", 0)},
    )
    layout = Layout("test", len(entry), {}, ((4, 6), (7, 10)), discard=((9, 10),))
    frame = spec.resolve(layout, entry, [5])
    assert frame.read(entry) == {"packet": (24, 25, 26), "alias": (25, 26)}
    assert frame.read_addresses == {1, 4, 5, 6}
    assert frame.writable == {4, 5, 7, 8, 9}

    writes = {"out": (100, 101), "alias": (101,)}
    result = frame.expected(entry, writes)
    result[8:] = [200, 201]
    frame.check_accesses([([1, 4], [7, 8]), ([7, 8], [4, 5]), ([], [7])])
    frame.check(entry, result, writes)
    with pytest.raises(ValueError, match="undeclared entry word 7"):
        frame.check_accesses([([7], [7])])
    with pytest.raises(ValueError, match="store outside fragment write permission at word 6"):
        frame.check(entry, result, writes, store_addresses=(6,))
    with pytest.raises(ValueError, match="conflicting exit values at aliased word 5"):
        frame.expected(entry, {**writes, "alias": (102,)})

    for conserved in (2, 7):
        corrupted = result.copy()
        corrupted[conserved] ^= 1
        with pytest.raises(ValueError, match=f"exit memory at word {conserved}"):
            frame.check(entry, corrupted, writes)


def test_selected_bounds_and_ownership_are_enforced():
    entry = [0] * 8
    layout = Layout("test", 8, {"end": 7}, ((2, 3),))
    spec = FragmentMemory(
        reads={"packet": WordRegion(Case("pick", (0, Base("end"))), 2)},
        axes={"pick": 2},
    )
    spec.resolve(layout, entry, assignment={"pick": 0})
    with pytest.raises(ValueError, match="outside the image"):
        spec.resolve(layout, entry, assignment={"pick": 1})
    with pytest.raises(ValueError, match="invalid assignment"):
        spec.resolve(layout, entry, assignment={"pick": -1})
    with pytest.raises(ValueError, match="exceeds ownership"):
        replace(spec, disposable=(WordRegion(3, 1),)).resolve(layout, entry, assignment={"pick": 0})
    with pytest.raises(ValueError, match="borrowed words"):
        replace(spec, borrowed=(WordRegion(2, 1),), writes={"out": WordRegion(2, 1)}).resolve(
            layout, entry, assignment={"pick": 0}
        )


def test_public_861_successor_owner_boundary():
    route, *_ = descriptor()
    owner = route.epoch.members[0][-1][1]
    # Direct-cover alternative: it computes its consumer in scratch and
    # shares the following owner's observable frame with the route.
    for indices, values, name in ((2054, 2310, "frozen"), (2055, 2311, "eight-word")):
        layout = geometry(indices, values, name, False)
        entry = list(range(layout.size))
        payload = list(range(7000, 7008))
        spec = FragmentMemory(writes={"following-owner": WordRegion(owner.address, 8)}, axes=route.axes)
        for mask in (0, 1, 254, 255):
            assignment = {axis: (mask >> lane) & 1 for lane, axis in enumerate(route.axes)}
            frame = spec.resolve(layout, entry, assignment=assignment)
            direct = expected_effects(entry, layout, [payload] * 8, mask, payload, route=False)
            frame.check(entry, direct, {"following-owner": payload},
                        store_addresses=frame.writes["following-owner"])
            assert frame.writes["following-owner"].start == layout.bases["bank"] - (1 - (mask & 1))


def test_packet_padding_permits_vector_overread_without_oracle_dependency():
    spec = FragmentMemory(
        reads={"packet": WordRegion(Base("packet"), 3)},
        readable=(WordRegion(Base("packet", 3), 5),),
        writes={"mixed": WordRegion(11, 1)},
        entry_bases={"packet": EntryWord("scratch", 0)},
    )
    entry = list(range(12))
    changed = [*entry[:5], 101, 102, 103, 104, 105, *entry[10:]]
    layout = Layout("packet", len(entry), {}, ((11, 12),))
    for image in (entry, changed):
        frame = spec.resolve(layout, image, [2])
        assert frame.read_addresses == {2, 3, 4}
        assert frame.read(image) == {"packet": (2, 3, 4)}
        assert frame.readable == {5, 6, 7, 8, 9}
        frame.check_accesses([(range(2, 10), ()), ((), (11,))])
        left, right, root = frame.read(image)["packet"]
        payloads = {"mixed": (left + right + root,)}
        assert payloads == {"mixed": (9,)}
        frame.check(image, [*image[:11], 9], payloads)
        with pytest.raises(ValueError, match="undeclared entry word 10"):
            frame.check_accesses([(range(3, 11), ())])
