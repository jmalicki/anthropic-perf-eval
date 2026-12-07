"""Trace actual R7 load addresses through the reference and tagged schedules."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from scripts.public_hash_trace import C5
from scripts.research.d5_d9_lane_provenance import public_packet_routes
from scripts.research.public_d5_d9_cone import trace

PUBLIC = "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"
TAGGED = "940c4e25bd1067d309db05dbae9609d7e787277df8cbec1542c85863c75fe3b6"


def read(path, expected):
    value = json.loads(path.read_bytes())
    tape = value["instrs"] if isinstance(value, dict) else value
    actual = sha256(json.dumps(tape, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
    if actual != expected:
        raise ValueError(f"unexpected instruction SHA for {path}: {actual}")
    return tape


def demand(replay, rnd, item):
    obs = replay["observations"]
    _, name, args, producers, _ = obs[replay["heads"][rnd, item]]
    assert name == "^"
    value = replay["reference"][rnd, item, "node_val"]
    (node,) = (src for arg, src in zip(args, producers, strict=True) if arg in (value, value ^ C5))
    return node, replay["loads"][node][1]


def tagged_routes(replay):
    obs = replay["observations"]
    counts = Counter()
    physical = set()
    for item in range(256):
        _, d5 = demand(replay, 5, item)
        _, r7 = demand(replay, 7, item)
        fir = r7
        opcode = obs[r7][1]
        assert opcode == "multiply_add"
        if obs[r7][2][1] == (2**32 - 4):
            fir = obs[r7][3][2]
            assert obs[fir][1] == "multiply_add"
        assert obs[fir][2][1] == 4
        assert obs[fir][3][0] == d5
        physical.update((fir, r7))
        counts["one FMA" if fir == r7 else "two FMAs"] += 1
    assert counts == {"one FMA": 64, "two FMAs": 192}
    assert len(physical) == 448
    return dict(counts) | {"R7 address FMA lanes": len(physical)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public", type=Path)
    parser.add_argument("tagged", type=Path)
    args = parser.parse_args()
    base = read(args.public, PUBLIC)
    source = read(args.tagged, TAGGED)
    for seed in (123, 9241):
        public = {}
        tagged = {}
        trace(base, 861, seed, observe=lambda **kw: public.update(kw))
        trace(source, 886, seed, observe=lambda **kw: tagged.update(kw))
        kinds = public_packet_routes(public)
        fields = Counter()
        for item in range(256):
            _, value = demand(public, 7, item)
            store = public["loads"][value][4]
            producing = public["observations"][store][3][1]
            fields[producing[3]] += 1
        assert set(fields) == {3, 4, 5, 6} and sum(fields.values()) == 256
        print(json.dumps(dict(seed=seed, public=kinds, fields=dict(fields), tagged=tagged_routes(tagged))))


if __name__ == "__main__":
    main()
