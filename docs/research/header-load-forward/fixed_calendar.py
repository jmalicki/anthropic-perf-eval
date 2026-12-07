from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import sys

from scripts.inspect_schedule import slot_effects
from solver.count_bounds.replay import simulate_samples

kernel = json.loads(Path(sys.argv[1]).read_text())
tape = kernel["instrs"]
assert (
    sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
    == "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"
)

latest = {}
reaching = {}
readers = defaultdict(set)
mapping = {}
for tick, bundle in enumerate(tape):
    pending = {}
    for engine, instrs in bundle.items():
        for index, op in enumerate(instrs):
            site = (tick, engine, index)
            mapping[site] = op
            writes, reads = slot_effects(engine, op)
            for reg, width in reads:
                for address in range(reg, reg + width):
                    owner = latest.get(address)
                    readers[owner, address].add(site)
                    reaching[site, address] = owner
            for reg, width in writes:
                for address in range(reg, reg + width):
                    pending[address] = site
    latest.update(pending)

vector = (0, "load", 0)
literal = (18, "load", 0)
reload = (24, "load", 0)
assert mapping[vector] == ["vload", 1, 0]
assert mapping[literal] == ["const", 586, 5]
assert mapping[reload] == ["load", 831, 586]
assert readers[literal, 586] == {reload}
uses = sorted(readers[reload, 831])
assert len(uses) == 7
lease = {}
last = vector
for tick, bundle in enumerate(tape[: 1 + uses[-1][0]]):
    lease[tick] = last
    for engine, instrs in bundle.items():
        for index, op in enumerate(instrs):
            writes, _ = slot_effects(engine, op)
            if any(reg <= 6 < reg + width for reg, width in writes):
                last = (tick, engine, index)
for site in uses:
    assert lease[site[0]] == vector
    op = mapping[site]
    indexes = (1,) if site[1] == "store" else (2, 3)
    assert sum(op[i] == 831 for i in indexes) == 1
    for i in indexes:
        if op[i] == 831:
            op[i] = 6
for tick, engine, index in (literal, reload):
    del tape[tick][engine][index]
assert len(tape) == 883
samples = simulate_samples(kernel, seeds=(123, 9241), index_store_words=256)
Path(sys.argv[2]).write_text(json.dumps(kernel, separators=(",", ":")) + "\n")
print(
    json.dumps(
        {
            "removed_load_coordinates": [literal, reload],
            "rewired": uses,
            "samples": samples,
            "tape_sha256": sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(),
        }
    )
)
