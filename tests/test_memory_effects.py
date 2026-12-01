from dataclasses import replace

from solver.count_bounds.memory_effects import (
    Base,
    Case,
    Epoch,
    Layout,
    Load,
    Loaded,
    Original,
    Route,
    Store,
    verify,
)


def shifted_mux():
    # Small native vector width four. Even winners survive successive
    # overlapping whole-packet stores; odd words use fixed default + override.
    bank = lambda i: Base("bank", i)
    guard = lambda i, a, b: Case(f"p{i}", (a, b))
    packets = [tuple(f"x{i}.{j}" for j in range(4)) for i in range(4)]
    before = ((Load("oldL", bank(-1), 4), Load("oldR", bank(3), 4)),)
    shifted = tuple(
        Store(f"wide{i}", guard(i, bank(i), bank(i - 1)), packets[i]) for i in (0, 2)
    )
    scalars = tuple(
        (
            Store(f"default{i}", bank(i), (packets[i][0],)),
            Store(f"override{i}", guard(i, bank(4), bank(i)), (packets[i][1],)),
        )
        for i in (1, 3)
    )
    body = (shifted, *scalars, (Load("result", bank(0), 4),))
    restore = tuple(
        Store(f"restore{i}", addr, tuple(Loaded(old, j) for j in range(4)))
        for i, (addr, old) in enumerate(((bank(-1), "oldL"), (bank(3), "oldR")))
    )
    route = Route(
        {f"p{i}": 2 for i in range(4)},
        sum(packets, ()),
        Epoch(before, (body,), (restore,)),
        {"result": tuple(guard(i, packets[i][0], packets[i][1]) for i in range(4))},
    )
    return route


def test_overlapping_mux_with_owned_frame_in_two_layouts():
    route = shifted_mux()
    layouts = [
        Layout("a", 32, {"bank": 9}, ((8, 16),)),
        Layout("b", 48, {"bank": 21}, ((20, 28),)),
    ]
    out = verify(route, layouts)
    assert (out.status, out.cases) == ("VERIFIED", 32)
    a = out.layouts["a"]
    assert a.events["wide0"].may == set(range(8, 13))
    assert a.events["wide0"].must == {9, 10, 11}
    assert a.origins["result", 0] == {("wide0", 0), ("wide0", 1)}
    assert a.origins["result", 1] == {("default1", 0), ("override1", 0)}
    assert a.writes.must == set(range(8, 16))
    assert verify(route, layouts, case_limit=31).status == "UNKNOWN"
    bad = replace(layouts[0], owned=((8, 15),))
    assert verify(route, [bad]).status == "INVALID"
    missing_restore = replace(route, epoch=replace(route.epoch, release=()))
    assert "unrestored" in verify(missing_restore, layouts).detail


def test_three_way_byte_routing_and_same_bundle_order():
    # A byte FIFO dispatcher on a separate machine profile. Each issue
    # reads the previous generation's slot before a producer replaces it.
    address = Case("channel", (0, 2, 4))
    region = Layout("fifo", 6, {}, ((0, 6),), ((0, 6),))
    seq = (
        (Load("previous", address, 2), Store("enqueue", address, ("low", "high"))),
        (Load("new", address, 2),),
    )
    end = Case("channel", (Original(1), Original(3), Original(5)))
    route = Route(
        {"channel": 3},
        ("low", "high"),
        Epoch((), (seq,), ()),
        {"previous": (Original(address), end), "new": ("low", "high")},
        "byte",
    )
    result = verify(route, [region])
    assert result.status == "VERIFIED"
    assert result.layouts["fifo"].reads.must == set()
    assert result.layouts["fifo"].reads.may == set(range(6))
    assert result.layouts["fifo"].origins["previous", 1] == {None}
    stale = (seq[0] + seq[1],)
    wrong = verify(replace(route, epoch=Epoch((), (stale,), ())), [region])
    assert wrong.status == "INVALID" and wrong.counterexample == (
        "fifo",
        {"channel": 0},
    )


def test_same_bundle_register_forwarding_is_illegal():
    route = Route(
        {},
        (),
        Epoch((), (((Load("a", 0, 1), Store("b", 1, (Loaded("a", 0),))),),), ()),
        {},
    )
    result = verify(route, [Layout("p", 2, {}, ((1, 2),), ((1, 2),))])
    assert result.status == "INVALID" and "unavailable read lane" in result.detail


def test_sink_colliding_with_observed_lane_is_rejected():
    route = shifted_mux()
    body = route.epoch.members[0]
    override = replace(
        body[1][1], address=Case("p1", (Base("bank", 0), Base("bank", 1)))
    )
    badbody = (body[0], (body[1][0], override), *body[2:])
    route = replace(route, epoch=replace(route.epoch, members=(badbody,)))
    result = verify(route, [Layout("p", 12, {"bank": 2}, ((1, 9),))])
    assert result.status == "INVALID" and result.counterexample[1]["p1"] == 0
