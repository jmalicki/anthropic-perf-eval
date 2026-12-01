from dataclasses import replace
from itertools import product

from solver.count_bounds.composed_memory import verify_composed
from solver.count_bounds.memory_effects import (
    Case,
    Epoch,
    Layout,
    Load,
    Route,
    Store,
    verify,
)
from solver.count_bounds.shifted_child_route import shifted_children


def test_independent_small_oracle_matches_full_effects_and_frozen_cell_updates():
    layout = Layout("two-byte-vector", 8, {"bank": 2}, ((1, 5),))
    route = shifted_children(("left", "right"), 2)
    exact = verify(route, [layout])
    factored = verify_composed(route, [layout])
    assert exact.status == factored.status == "VERIFIED"
    assert factored.layouts == exact.layouts and factored.domain_cases == 16
    assert factored.cases == 9  # two independent 4-case bodies and one shared frame
    # Independent concrete oracle: arbitrary distinct counters in all four
    # packets and a nonzero initial memory image. No symbolic checker logic.
    writes_possible = set()
    writes_required = None
    for mask in product((0, 1), repeat=4):
        memory = [90 + i for i in range(8)]
        saved = memory[1:5]
        addresses = set()
        for group in range(2):
            even, odd = mask[2 * group : 2 * group + 2]
            pair = [10 * group + 1, 10 * group + 2]
            other = [10 * group + 3, 10 * group + 4]
            start = 2 - even
            memory[start : start + 2] = pair
            memory[3] = other[0]
            target = 3 if odd else 4
            memory[target] = other[1]
            if group == 0:
                addresses.update((start, start + 1))
            assert memory[2:4] == [pair[even], other[odd]]
        memory[1:5] = saved
        assert memory == [90 + i for i in range(8)]
        writes_possible.update(addresses)
        writes_required = (
            addresses if writes_required is None else writes_required & addresses
        )
    summary = factored.layouts[layout.name].events["left.wide0"]
    assert summary.may == writes_possible and summary.must == writes_required


def test_shared_guard_conditioning_keeps_mandatory_union():
    p = Case("p", (0, 1))
    opposite = Case("p", (1, 0))
    route = Route(
        {"p": 2},
        ("x",),
        Epoch(
            (), (((Store("a", p, ("x",)),),), ((Store("b", opposite, ("x",)),),)), ()
        ),
        {},
    )
    layout = Layout("shared", 2, {}, ((0, 2),), ((0, 2),))
    out = verify_composed(route, [layout])
    assert out.method == "compositional" and out.layouts["shared"].writes.must == {0, 1}
    assert out.layouts == verify(route, [layout]).layouts


def test_cross_member_dependency_requires_fallback_or_unknown():
    route = Route(
        {"p": 2},
        ("x",),
        Epoch(
            (), (((Store("s", Case("p", (0, 0)), ("x",)),),), ((Load("r", 0, 1),),)), ()
        ),
        {"r": ("x",)},
    )
    layout = Layout("overlap", 2, {}, ((0, 1),), ((0, 1),))
    ok = verify_composed(route, [layout])
    assert ok.status == "VERIFIED" and ok.method == "whole-epoch fallback"
    # An unused guard enlarges the declared finite domain. The local read is
    # not a valid independent proof and a full fallback exceeds this budget.
    larger = replace(route, axes={"p": 2, "independent": 128})
    assert verify_composed(larger, [layout], case_limit=9).status == "UNKNOWN"
    bad = replace(route, observations={"r": (123,)})
    assert verify_composed(bad, [layout]).status == "INVALID"


def test_shared_restore_must_survive_arbitrary_clobber():
    route = shifted_children(("left", "right"), 2)
    route = replace(route, epoch=replace(route.epoch, release=()))
    layout = Layout("live", 8, {"bank": 2}, ((1, 5),))
    out = verify_composed(route, [layout])
    assert out.status == "INVALID" and out.counterexample and "unrestored" in out.detail


def test_guard_shared_with_frame_keeps_matching_saved_address():
    from solver.count_bounds.memory_effects import Loaded

    addr = Case("which", (0, 1))
    route = Route(
        {"which": 2},
        ("x",),
        Epoch(
            ((Load("save", addr, 1),),),
            (((Store("clobber", addr, ("x",)),),),),
            ((Store("restore", addr, (Loaded("save", 0),)),),),
        ),
        {},
    )
    layout = Layout("shared-frame", 2, {}, ((0, 2),))
    result = verify_composed(route, [layout])
    assert result.method == "compositional" and result.status == "VERIFIED"
    assert result.layouts == verify(route, [layout]).layouts
    wrong = replace(
        route,
        epoch=replace(
            route.epoch,
            release=((Store("restore", Case("which", (1, 0)), (Loaded("save", 0),)),),),
        ),
    )
    assert verify_composed(wrong, [layout]).status == "INVALID"


def test_actual_overlapping_typed_packet_views_are_admitted():
    from solver.count_bounds.memory_provider import NativeMemory, Operand, Window
    from solver.count_bounds.providers import Port
    from solver.count_bounds.shifted_child_route import register_shifted_children

    packed = Port("one region", "overlapping windows")
    packets = tuple(Operand(packed, i) for i in range(4))
    window = Window(
        "phase",
        0,
        32,
        (Layout("tiny", 24, {"bank": 8}, ((7, 15),)),),
        Port("entry", "memory"),
        "L",
    )
    route, _ = register_shifted_children(
        "option",
        {"one": (packets, Port("p", "v4"), Port("result", "v4"))},
        window=window,
        width=4,
        true_addresses=Port("yes", "v4"),
        false_addresses=Port("no", "v4"),
        machine=NativeMemory((1, 4), 2, 2),
        compositional=True,
    )
    assert route.provider is not None and route.check.domain_cases == 16
    assert (
        len(route.recipe.inputs) == 6
    )  # four requested spans share these same six SSA words
