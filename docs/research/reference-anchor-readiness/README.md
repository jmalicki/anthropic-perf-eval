# When the R7 address inputs become available

The 864- and 865-cycle frozen programs store eight D5 anchor fields individually and reload them together. In 31 of 32 groups in the 864 program, and all 32 in the 865 program, this reload finishes before the group produces the last R6 path bit. A compiler comparing pointer representations should distinguish the issue slots consumed by this transfer from the latency it adds to the address dependency.

| Frozen program | Anchor lead over last R6 bit, min / median / max (machine cycles) | Two-select digits with a vacant VALU slot in the checked window |
| --- | --- | --- |
| 864 | 0 / 29 / 49 | 0 of 32 |
| 865 | 4 / 55.5 / 112 | 0 of 32 |

The tracer follows each of the 256 R7 node mixes to the physical VLOAD and its address FMA, and follows the anchor addend through the vector reload, scalar store, and D5 load. The lead is the last R6 predicate's issue cycle minus the anchor reload's issue cycle. The same programs and timing reproduce on frozen seeds 123 and 9241.

Both programs compute the other varying address operand with two FLOW instructions. For Boolean high and low bits, selecting between `select(low, 3, 2)` and `low` according to `high` equals `2 * high + low`. One vector multiply-add can therefore compute the same digit. The audit attempts that exchange in the original physical registers, reuses the existing vector of twos, checks that only the outer select reads the inner result, and searches the window allowed by the scratch reads and writes it retains. Every window in both tapes has six occupied VALU slots in every candidate tick. Neither tape changes. A compiler selecting among these encodings prior to scheduling can still change assignments and move surrounding instructions.

The frozen machine replays check the reference Values. The original public memory contracts apply. This experiment gives a local obstruction in two assigned schedules. It gives no cycle bound on native compilation or on their joint rescheduling.

Run with the project's Python from the checkout root.

```sh
PYTHONPATH=. python docs/research/reference-anchor-readiness/measure.py artifacts/public-kernels
```

[Receipt](receipt.json) · [Pinned reference programs](../public-kernels/README.md)
