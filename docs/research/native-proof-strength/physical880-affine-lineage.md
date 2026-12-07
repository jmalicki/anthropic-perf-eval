# ALU fork/join windows on the physical 880 tape

None of the six late scalar-mode operations from the native ALU/FLOW chain has a unique physical match on the 880-cycle tape. The same gap applies to the two mandatory FLOW operations c11633 and c11638 and the other checked physical clocks along that late suffix. Role matches compare the opcode, operands, and effect under both checked header layouts. The six late source roles also have no match by engine, opcode, and effect alone. The 880 tape therefore gives no physical test of the late internal FLOW connector. [Original native chain](https://github.com/jmalicki/anthropic-perf-eval/pull/614) · [Exact lineage receipt](physical880-affine-lineage-receipt.json)

## Verified local capacity examples

Among the 544 screened native ALU windows, 288 have a unique donor match for both packets. The donor executes 207 of these with two VALUs, 64 with one VALU and eight ALUs, and 17 with sixteen ALUs. The other 256 have neither packet matched. For each of the 17 double-ALU cases, the checker verifies the producer as an actual scratch last writer for each of the sixteen lanes and checks each lane's RAW edge into the matched join. The producer and join therefore bracket a genuine physical capacity window. Sixteen ALUs need at least two issue ticks at capacity twelve, making three ticks the minimum from the producer to completion of the join. [Screened source windows](https://github.com/jmalicki/anthropic-perf-eval/pull/612) · [Matched tape method](physical880-lineage.md)

| Original window | Native producer → join | Physical 880 producer → join | Local ALU use on 880 | Extra ticks above three on 880 |
| --- | --- | --- | --- | --- |
| c6095 → completion_c6137 | 163 → 166 | 160 → 163 | 12 at 161, 4 at 162 | 0 |
| c5159 → completion_c5249 | 707 → 712 | 705 → 708 | 12 at 706, 4 at 707 | 0 |
| c939 → completion_c1035 | 603 → 609 | 600 → 606 | 6 at 602, 6 at 603, 4 at 604 | 3 |

In c5159's window, the native tape waits one tick after its first eligible lane date and one tick after its first eligible join-completion date. The 880 tape removes both waits while keeping the two issue dates required by ALU capacity. Its scalar join issues four lanes at 707 and four at 708, so the logical completion is 708.

The c939 window is upstream of the late chain in the original export. An unconditional 169-tick source path links completion_c1035 to c11002. The physical window moves three ticks earlier and retains its six-tick span. Its extra ticks account for one before the first lane, one in the three-date ALU spread, and one after the final lane before the join. The physical tape uses all twelve ALU slots at every tick from 600 through 606. These are observed local calendar effects within the verified 880 tape.

## Reproduce

Use the same byte-verified native tape and scheduler output as the [physical 880 lineage study](physical880-lineage.md). The screened window coordinates are bound to the scanner's ordered-key digest.

```sh
study=docs/research/native-proof-strength
PYTHONPATH=packages/cpsat_lab:. python "$study/physical880_affine_lineage.py" \
  --native-tape "$control/native.kernel.json" --native-schedule "$control/schedule.json" \
  | diff - "$study/physical880-affine-lineage-receipt.json"
```
