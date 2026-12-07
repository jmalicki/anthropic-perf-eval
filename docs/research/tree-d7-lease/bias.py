"""Price the four common R9 bias leaves after moving D7 down 2,048 words."""

import json

from geometry import s, z

tape, dates = z.compose(s.executable, 3, 57)
start = dates[s.producers[0][0]] + 1
new = [
    ["+", 719, 517, 517],
    ["-", 433, 719, 9],
    ["-", 698, 719, 57],
    ["-", 432, 433, 57],
]
old = []
for tick in range(start, start + len(new)):
    (slot,) = tape[tick]["flow"]
    assert set(tape[tick]) == {"flow"} and slot[0] == "add_imm"
    old.append(slot)
assert {slot[1] for slot in old} == {slot[1] for slot in new}
expected = {s.g.slots[ref][1]: (s.g.slots[ref][2] + 2048) & 0xFFFFFFFF for ref in s.literals}

for header in (7, 8):
    first = {}

    def observe(tick, scratch, _):
        if start <= tick < start + 4:
            inputs = {word: scratch[word].const for word in (517, 9, 57)}
            assert inputs == {517: 256, 9: 1, 57: 2}
            first.update(inputs)

    s.base.prove(tape, header, observe=observe)
    for name, out, a, b in new:
        first[out] = first[a] + first[b] if name == "+" else first[a] - first[b]
    assert {word: first[word] for word in expected} == expected
    print(
        json.dumps(
            {
                "header": header,
                "clocks": list(range(start, start + 4)),
                "source": old,
                "recode": new,
                "verified_biases": expected,
                "delta": {"alu": 4, "flow": -4, "load": 0},
            },
            sort_keys=True,
        )
    )
