# Supply ten more R7 anchors from the original D5 gathers

Ten groups in the complete dual16 887-cycle program can select between two exact stored D7 anchors. Their D5 gathers already read both pointers. The new lowering captures the second pointer before its scratch word is overwritten, routes it through eight previously leased tree words and preserves the original D7 gather and R9 carry. The full alternative saves **66 arithmetic lanes**, meets the 860 LOAD and FLOW issue budgets and executes in **889 cycles**. It still needs **454 fewer arithmetic lanes** to fit 860.

| Complete program | Cycles | ALU | VALU | LOAD | STORE | FLOW | Arithmetic lanes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Published two-anchor dual16 | 887 | 10496 | 5203 | 1715 | 541 | 860 | 52120 |
| Ten extra memory-fed choices, before sharing | 936 | 10510 | 5193 | 1725 | 621 | 870 | 52054 |
| After producer sharing | 936 | 10503 | 5193 | 1720 | 621 | 867 | 52047 |
| After paying for seven FLOW substitutions | 939 | 10510 | 5193 | 1720 | 621 | 860 | 52054 |
| Stock pooled placement | 889 | 10518 | 5192 | 1720 | 621 | 860 | 52054 |
| Ordinal pooled placement | 889 | 10534 | 5190 | 1720 | 621 | 860 | 52054 |

The experimental source is the [published physical 887 program](../interleaved-pooled-retiming/README.md), including its five-field D5 tables, four-word D7 slab, original D5 address producers and restoration. The ten promoted groups were the last ten out of sixteen groups using a computed high anchor. They leave the D5 address selection, the 256 original D5 VLOADs, the low R7 correction and the later R9/R10 uses intact. The longest reported source calendars serialize edits around the original allocations. The pooled outputs use the same scheduling policies previously applied to the 887 source.

## Native field supply and retirement

For each lane let P00 denote the aligned D7 anchor loaded at D5 field 3. The adjacent field 4 contains P10 = P00 − 8. The old high FMA computes P00 − 8h from a Boolean D5 hash bit h. The replacement VSELECT returns P10 when h is set and P00 otherwise. The D6 low bit then selects the D7 offset with its original FMA. Both paths supply the identical D7 address and its exact R9 arithmetic observer.

The extra supplier uses one scalar STORE per item and one VLOAD per group. It needs no new D5 window, slab field, protected backup or restore. The eight words at Tree+47 through Tree+54 are already restored on the source. An extra store reads D5 field 4 strictly after the gather and no later than its next scratch overwrite. The alternate bank reload completes after all eight captures and before the next group's first capture. A checked dead vector scratch interval carries the alternate through high selection and the original low FMA. Across 80 lanes this routing spends 80 STORE and ten LOAD issues, alongside ten new VSELECTs in place of ten FMAs.

The two five-group intervals each require seven scalar address increments. Existing constant-word sharing recovers seven scalar arithmetic issues, five LOADs and three FLOWs on this actual combined tape. Seven remaining immediate additions move from FLOW to scalar arithmetic using dual-header operand equalities. The physical outputs preserve all 52,054 arithmetic lanes under different scalar/vector bindings. Their LOAD and FLOW engines are fully subscribed at 860. These are marginal counts against the complete dual16 input. [Constant producer transformation](../aligned-seven-pointer/README.md)

The 864 and 865 references also feed all 256 R7 addends from a bank of scalar stores carrying earlier VLOAD results. They each reload that bank 32 times. The 861 reference instead carries an operand into the R9 subtraction from an equal mix of scalar-store and vector-store producers. This experiment retains a computed R7 result for the late use and pays for every extra scalar store and reload. [Five-program source census](https://github.com/jmalicki/anthropic-perf-eval/pull/762)

## Certificates and measured schedules

An initial replay identifies candidates. The source checker independently uses abstract execution on both header layouts to enumerate every possible D5 address at all 80 selected physical loads. Each ABI gives 2,560 possible record reads across all 32 rows. Every record's two pointer fields differ by eight. It proves that the original high FMA uses a Boolean predicate, that each P00 bank word has the recorded unique last writer and that the actual scalar-store payload comes from D5 field 3.

The checker tracks potential native reads during the new bank lease. It counts 78 possible aliases per ABI with discarded VLOAD padding. It includes the newly demanded D5 field 4 in this check. Original definite writes replace all eight borrowed words before subsequent observable reads. Both complete machines pass reference Values and protected-frame checks on seeds 1, 67, 123 and 9241. The pooled materializer additionally checked 145,488 scratch reads, audited 44,902 memory dependency edges and verified symbolic memory equivalence to its transformed input on both ABIs. [Transformation receipt](receipt.json) · [Stock scheduling receipt](stock.json) · [Ordinal scheduling receipt](ordinal.json) · [Runnable stock tape](pooled-889.json.gz)

## Can a different field order eliminate the extra bank?

Putting the carry at offset zero of each width-eight D5 VLOAD would let starts S through S+7 directly assemble a contiguous eight-word vector. The actual 16 single-anchor groups retain both D6 child words from each D5 packet. Their first child selects occur 13–34 ticks after their group's last D5 gather. Even granting an arbitrary new position for each child, only the last packet in a contiguous assembly retains its children. Every lower-address VLOAD must finish before its immediate successor to preserve the successor's carry. That successor overwrites all seven nonzero offsets of its predecessor.

Exhaustive enumeration of all 40,320 load orders finds one preserving all eight offset-zero carries and at most two surviving child words. Under the grouped D6 consumer this requires **14 child-word transfers per group**, before any subsequent R7 work. Paying one scalar arithmetic copy per transfer already exceeds the eight arithmetic lanes saved by this particular high-anchor rewrite. Earlier child consumption, widened stores delivering multiple words, a different D5 readout or a different group layout would change those costs. The full 889 tape retains each child's original scratch path.

## Reproduce

Use the project Python environment with assertions enabled. The first command rebuilds the changed physical source, verifies the static contracts, checks the protected frame and replays all final Values. The second also emits the source and reruns the stock pooled placer. Both output paths must be fresh.

```sh
d=docs/research/dual16-anchor-supply
PYTHONPATH=. python "$d/reproduce.py"
PYTHONPATH=. python "$d/reproduce.py" --write-source "$OUT/balanced.json" --reschedule "$OUT/stock"
```
