"""Harness logic of the setup fragments and the broadcast census (no artifacts needed)."""

from scripts.broadcast_constant_census import use_class
from scripts.research import setup_fragment as sf

HEADER = [16, 2047, 256, 10, 7, 2054, 2310, 0]


def test_header_derivations_are_correct():
    targets = [1, 2, 3, 6, 9, 16, 33, 4097, 4294967293]
    der = sf.derivations(HEADER, targets)
    for t in targets:
        assert t in der, t
        env = {f"hdr+{i}": HEADER[i] for i in sf.HEADER_PORTABLE}
        for op, a, b in der[t]:
            x = env[a] if a in env else int(a[1:])
            y = env[b] if b in env else int(b[1:])
            env[f"k{sf.ALU_FUNCS[op](x, y)}"] = sf.ALU_FUNCS[op](x, y)
        assert t in {HEADER[i] for i in sf.HEADER_PORTABLE} or env[f"k{t}"] == t


def test_derivations_use_only_portable_header_words():
    der = sf.derivations(HEADER, [2049, 2])
    for steps in der.values():
        for _op, a, b in steps:
            for x in (a, b):
                assert not x.startswith("hdr+") or int(x[4:]) in sf.HEADER_PORTABLE


def test_pool_schedule_meets_lane_bound():
    ops = [
        sf.Op("c", "load", "const", "c", 1, (), 3),
        sf.Op("b", "valu", "vbroadcast", "b", 8, ("c",)),
    ]
    s = sf.schedule(ops, {"b": 0}, pool=600)
    assert s.makespan == s.lower_bound
    assert s.ready == 2


def test_use_class_priority():
    assert use_class("hash+load-addr") == "hash constant"
    assert use_class("node+store-addr") == "node/select table"
    assert use_class("cond+store-addr") == "gather/packet address"
    assert use_class("store-addr") == "store address"
