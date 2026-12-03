# Fixed-instruction controls for the native terminal packet ladder

The original native comparison measured 779 cycles with linear records and 617 with two-hop records at R9. Retiming the exact linear instruction stream reaches 676 cycles, reducing the measured advantage of the two-hop tape from 162 to 59 cycles. The fixed linear stream needs at least 675 cycles, and the fixed two-hop stream is optimal at 617. [Original native comparison](https://github.com/jmalicki/anthropic-perf-eval/pull/456)

At R8, linear records followed by a terminal gather are optimal at 582 cycles on their fixed tape. The two-hop tape can retime from 609 to 608 cycles. It must issue 32 stores at cycle 592 or later on a machine with two STORE slots, which requires at least 608 cycles. The fixed comparison therefore retains a 26-cycle disadvantage for the two-hop tape.

## Matched calendars

The control preserves each engine, opcode, operand and physical scratch address. It unions the scratch and memory orderings for the 7- and 8-word headers. The same height-priority greedy retimer runs on each fixed graph. Fixed CP-SAT receives the shorter of the emitted and greedy calendars as a hint with `valu_shift=False`. Every returned calendar is checked for issue width, precedence, and instruction identity, then replayed on both headers. The native tapes at heights 8 and 10 have the same counts, statuses and deterministic consumption in this comparison. Batch is 256 throughout.

| Rounds | Native emission | Emitted cycles | Greedy retime | Fixed CP-SAT cycles | CP-SAT status | Deterministic units used | Range after this run |
| --- | --- | ---: | ---: | ---: | --- | ---: | ---: |
| 8 | Gather | 688 | 690 | 688 | OPTIMAL | 0.005845 | 688 |
| 8 | Linear D3/D5 | 582 | 583 | 582 | OPTIMAL | 0.024557 | 582 |
| 8 | Two-hop | 609 | 608 | | UNKNOWN | 2.023639 | 608 |
| 9 | Gather | 816 | 824 | 816 | OPTIMAL | 0.001129 | 816 |
| 9 | Linear D3/D5/D7 | 779 | 676 | | UNKNOWN | 2.050872 | 674–676 |
| 9 | Two-hop | 617 | 618 | | UNKNOWN | 2.002726 | 616–617 |

The solves use OR-Tools 9.15.6755, one worker, seed 0, two configured deterministic units, and a 600-second wall backstop. The three `UNKNOWN` solves at each height exhausted deterministic time before reporting a candidate. Their ranges use the lifted critical path or static STORE bound and the best checked executable calendar. The earlier R9 packet retiming let supported VALU operations use eight synchronous ALU slots. The controls above hold the issued instructions fixed on both sides. [Matched solver records and calendar hashes](terminal-packet-fixed-instruction.json)

## Exact R9 target decisions

Unit-width calendar buckets with no advance or delay limits rule out 674 cycles on the linear tape and 616 cycles on the two-hop tape. Both decisions returned `INFEASIBLE` in presolve with no reported deterministic work. At horizon 674, the linear graph forces FLOW operations 3688 and 3690 to tick 217. At horizon 616, the two-hop graph forces FLOW operations 9017 and 9024 to tick 605. Each tick has one FLOW slot. These overloads follow independently from longest paths to and from the indicated operations. Operation numbers are zero-based in the lifted stream. For each layout the height-8 and height-10 tapes have identical numbered precedence edges and issue engines, so both exclusions apply at both heights.

The exact two-hop optimum is **617** and the linear optimum lies in **675–676**. The unrestricted 675-cycle linear decision exhausted 2.001208 deterministic units without a witness or an exclusion. Two more linear solves seeded from the 676-cycle calendar also returned `UNKNOWN` after 4.000072 units with presolve disabled and 4.143945 units with presolve enabled. This gives a **58–59 cycle** gap between the two fixed streams. A recompile may select different encodings or scratch addresses and yields a different graph.

## Reproduction

Build the twelve original tapes at the pinned native comparison revision `7c28563071b3de87d157da22460d64fd45de5e2d`. Use its `terminal_two_hop_packets` build command for `--height 8` and `--height 10`, writing into `$ARTIFACTS/h8` and `$ARTIFACTS/h10`. Then run the native fixed-instruction control under solver slot S on each exported kernel.

```sh
for height in 8 10; do
  for rounds in 8 9; do
    for variant in gather linear two-hop; do
      uv run python -m scripts.research.prefix_fixed_native \
        "$ARTIFACTS/h$height/r$rounds-$variant.kernel.json" --dtime 2 --workers 1 --seed 0
    done
  done
done
```

The original run used the rescheduling code at `905b210b` and the exact native control helper from `c9758c8e`. The helper is now part of the round-prefix ladder. [Native control implementation](https://github.com/jmalicki/anthropic-perf-eval/pull/451)

Run the exact target decisions independently under solver slot S.

```sh
uv run python -m scripts.research.retiming_buckets "$ARTIFACTS/h8/r9-linear.kernel.json" \
  --horizon 674 --interior-width 1 --deterministic-time 2 --wall-backstop 120
uv run python -m scripts.research.retiming_buckets "$ARTIFACTS/h8/r9-two-hop.kernel.json" \
  --horizon 616 --interior-width 1 --deterministic-time 2 --wall-backstop 120
```
