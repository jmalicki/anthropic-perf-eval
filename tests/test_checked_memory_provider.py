from dataclasses import replace

import pytest

from solver.count_bounds.memory_effects import (
    Base,
    Case,
    Epoch,
    Layout,
    Load,
    Route,
    Store,
)
from solver.count_bounds.memory_provider import (
    NativeMemory,
    Operand,
    Window,
    checked_provider,
)
from solver.count_bounds.providers import (
    Port,
    Problem,
    Provider,
    Work,
    solve,
    validate_cover,
)
from solver.count_bounds.shifted_child_route import register_shifted_children


def test_joint_cover_and_shared_lease_across_two_routed_results():
    ram = Port("ram.before", "memory-state")
    width = 2
    window = Window(
        "fifo-interior",
        0,
        32,
        (Layout("machine", 12, {"bank": 3}, ((2, 6),)),),
        ram,
        "L",
    )
    yes, no = Port("yes", "v2:address"), Port("no", "v2:address")
    sites = {
        name: (
            (Port(name + ".p0", "v2"), Port(name + ".p1", "v2")),
            Port(name + ".pred", "v2:pred"),
            Port(name + ".out", "v2"),
        )
        for name in ("a", "b")
    }
    registered, addresses = register_shifted_children(
        "mem",
        sites,
        window=window,
        width=width,
        true_addresses=yes,
        false_addresses=no,
        machine=NativeMemory((1, 2), 2, 2),
    )
    assert registered.check.status == "VERIFIED" and registered.check.cases == 16
    assert registered.output_registers({"b.result": 2, "a.result": 6}) == {
        sites["a"][2]: 6,
        sites["b"][2]: 2,
    }
    assert registered.provider.work == Work(
        load=4, store=8
    )  # save 2, get 2; route 6, restore 2
    assert len(addresses) == 2 and all(p.work == Work(flow=1) for p in addresses)
    # These address vector constants are shared typed outputs, charged once.
    tables = Provider("tables", (), (yes, no), Work(load=4))
    required = (
        ram,
        *(p for packets, pred, _ in sites.values() for p in (*packets, pred)),
    )
    demanded = (*[result for _, _, result in sites.values()], window.terminal("word"))
    direct = Provider("direct", required, demanded, Work(flow=9))
    problem = Problem(
        required,
        demanded,
        (direct, registered.provider, *addresses, tables),
        ("direct",),
    )
    result = solve(problem)
    assert result["status"] == "OPTIMAL" and result["objective"] == 4
    assert result["covers"] == [("mem", "mem:a:vselect", "mem:b:vselect", "tables")]
    with pytest.raises(ValueError, match="multiple selected definitions"):
        validate_cover(problem, (*result["covers"][0], "direct"))
    too_small = replace(window, cover_after=2)
    refused, _ = register_shifted_children(
        "m",
        sites,
        window=too_small,
        width=width,
        true_addresses=yes,
        false_addresses=no,
        machine=NativeMemory((1, 2), 2, 2),
    )
    assert refused.provider is None and "owner epoch" in refused.check.detail


def test_fifo_operand_admission_against_native_isa():
    # Another machine copies two-byte FIFO entries. A scalar selects its channel.
    addr = Case("q", (Base("q0"), Base("q1"), Base("q2")))
    route = Route(
        {"q": 3},
        ("lo", "hi"),
        Epoch(
            (),
            (((Store("send", addr, ("lo", "hi")),), (Load("receive", addr, 2),)),),
            (),
        ),
        {"receive": ("lo", "hi")},
        "byte",
    )
    win = Window(
        "queue",
        0,
        3,
        (Layout("byte-device", 6, {"q0": 0, "q1": 2, "q2": 4}, ((0, 6),), ((0, 6),)),),
        Port("queue.in", "memory-state"),
        "L",
    )
    data, ptr, out = (
        Port("input", "2byte"),
        Port("address", "u32"),
        Port("output", "2byte"),
    )
    kwargs = {
        "window": win,
        "inputs": {"lo": Operand(data, 0), "hi": Operand(data, 1)},
        "addresses": {addr: Operand(ptr)},
        "outputs": {"receive": out},
        "machine": NativeMemory((1, 2), 1, 1),
    }
    ok = checked_provider("queue", route, **kwargs)
    assert ok.check.status == "VERIFIED" and ok.provider.work == Work(load=1, store=1)
    pending = checked_provider("queue", route, **kwargs, case_limit=2)
    assert pending.check.status == "UNKNOWN" and pending.provider is None
    bad = checked_provider(
        "queue",
        route,
        **(kwargs | {"inputs": {"lo": Operand(data, 1), "hi": Operand(data, 0)}}),
    )
    assert bad.provider is None and "contiguous" in bad.check.detail
    changed = replace(win, layouts=(replace(win.layouts[0], discard=()),))
    assert win.terminal("byte") != changed.terminal("byte")


def test_frozen_lowering_all_256_masks_and_live_frame():
    from solver.count_bounds.memory_provider import lower_frozen
    from upstream.tests import frozen_problem as frozen

    yes, no, pred, out = (Port(k, "v8") for k in ("yes", "no", "predicate", "output"))
    packets = tuple(Port(f"packet{i}", "v8") for i in range(8))
    sites = {"site": (packets, pred, out)}
    window = Window(
        "interior",
        0,
        20,
        (Layout("frozen", 40, {"bank": 9}, ((8, 24),)),),
        Port("entry", "memory"),
        "L",
    )
    selected, address_ops = register_shifted_children(
        "route",
        sites,
        window=window,
        width=8,
        true_addresses=yes,
        false_addresses=no,
        machine=NativeMemory((1, 8), 2, 2),
    )
    assert selected.provider.work == Work(load=3, store=14)
    ptr = address_ops[0].outputs[0]
    regs = {
        **{p: 8 * i for i, p in enumerate(packets)},
        yes: 96,
        no: 104,
        pred: 112,
        ptr: 120,
    }
    saved = {"frame.left": 128, "frame.right": 136, "site.result": 144}
    memory = [700 + i for i in range(40)]
    code = [
        {"flow": [("vselect", regs[ptr], regs[pred], regs[yes], regs[no])]},
        *lower_frozen(selected, regs, saved),
    ]
    for mask in range(256):
        machine = frozen.Machine(memory.copy(), code, frozen.DebugInfo({}))
        words = machine.cores[0].scratch
        for i in range(8):
            for j in range(8):
                words[regs[packets[i]] + j] = 100 * i + j + 1000
            words[regs[yes] + i] = 9 + i - (i % 2 == 0)
            words[regs[no] + i] = 17 if i % 2 else 9 + i
            words[regs[pred] + i] = 0xFFFFFFFF if mask & (1 << i) else 0
        expected = [
            words[regs[p] + bool(words[regs[pred] + i])] for i, p in enumerate(packets)
        ]
        machine.run()
        assert words[144:152] == expected and machine.mem == memory
    with pytest.raises(ValueError, match="overlap"):
        lower_frozen(selected, regs, saved | {"frame.left": 96})
