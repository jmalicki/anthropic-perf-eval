# Dispatch rungs: depth-3 record routing as dispatch and as select

`scripts/research/dispatch_rungs.py` builds one interface: the late R14/R15 operand routing
of the public 861's dispatch stages ([public-861-dispatch.md](public-861-dispatch.md)) and of
the 895's depth-3 site ([native-dispatch/README.md](native-dispatch/README.md)). It programs
that interface six ways and proves every program on every path against **one**
specification with [cfg_dataflow](cfg-dataflow.md).

The [consumer-complete CP-SAT comparison](dispatch-choice-schedule/README.md)
reschedules the fixed instructions of the gather and dispatch arms, prices the
delivery of their outputs to the next hash, and then lets the solver choose.

**The interface.**
- Inputs, per group of 8 lanes: three Boolean bit vectors b0, b1, b2 and the lane hash
  words V. The key is k = 4·b0 + 2·b1 + b2.
- One pointer P.
- Eight records of 3 words in memory, record k at P − 3k: node, child 1, child 2. This is
  the 895's index-memory packet.
- Outputs, per lane, in scratch: x = V ^ node[k], child1[k] and child2[k].
- Constants are resident, as in both kernels. Small integers, broadcast vectors and target
  bases are not charged. The record table is charged wherever a program loads it, once for
  all groups.

| Program | What it is |
|---|---|
| `861-dispatch-store` (reference) | The 861's case encoding. Each lane pair has one 64-way family of two-bundle cases, with both XORs fused into the first bundle and the children stored through the STORE slots, as the 861 does. The children are then in memory for a later VLOAD (not charged). Targets come from two VALU multiply-adds over the key vector, and one chain runs through all pairs. |
| `861-dispatch` | The same encoding with the children copied to scratch by ALU, which is the interface as stated. |
| `native-gather` | Our 895 site: three vselects and one FMA form the packet address P − 3k, then 8 VLOADs and 8 scalar XORs per group. |
| `native-dispatch` | Our dispatch prototype as checked in: `native_dispatch_pair.materialize_from_bits`, relocated per group, plus the same table load and an XOR epilogue. It is not the later 902-image variants inside `native_dispatch_splice.py`. |
| `select-vselect` | A straight-line select form: vselect trees over broadcast records (`--cached-select bits-flow`). |
| `select-mobius` | A straight-line select form: multiply-adds over Möbius coefficients (`--cached-select mobius`). |

**Proved.**
- Every row below is PROVED on every path, for all inputs with Boolean bits.
- Every program fits the 1,536-word scratch; `cfg_dataflow` validates every operand.
- No row needs an aliasing assumption.
- Cycle counts are worst-case executed path lengths over all paths. Here all paths of a
  program have the same length and the same issue vector.

**How the programs are laid out.** Straight-line parts are list-scheduled greedily in
program order; dispatch regions are laid out by hand.

**Loaded variants.** A background of independent, observable work is placed in the free
slots along each program's executed path, in every case of a family (which is the same
dynamic work), and in appended bundles after that. The background is also part of the
specification.
- The **895 mix** is 40 cycles at the 895's average issue rates (10,614 ALU, 5,332 VALU,
  1,684 LOAD and 846 FLOW over 895 cycles): 480 ALU, 240 VALU, 80 LOAD and 40 FLOW ops.
  Every engine is near capacity.
- The **LOAD-bound** mix halves FLOW to 20 ops.
- The **FLOW-bound** mix halves LOAD to 40 ops.
- The background alone takes 40 cycles. A program's marginal cost is its loaded length
  minus 40.

## Results

Cycles (worst path). G4 is four groups, which is the 861's 16-stage cohort, items 224–255.

| Program | G1 unloaded | G4 unloaded | G4, 895 mix | G4, LOAD-bound | G4, FLOW-bound |
|---|---:|---:|---:|---:|---:|
| `861-dispatch-store` (reference) | 13 | 37 | 57 | **43** | 57 |
| `native-chain` (W10, [native-dispatch-w10.md](native-dispatch-w10.md)) | **9** | **21** | 57 | **43** | 57 |
| `861-dispatch` (children copied) | 13 | 37 | 57 | 49 | 57 |
| `native-gather` (895) | **11** | **23** | **56** | 56 | **52** |
| `native-dispatch` (prototype) | 19 | 66 | 66 | 66 | 66 |
| `select-mobius` | 14 | 27 | 59 | 59 | 59 |
| `select-vselect` | 24 | 87 | 124 | 104 | 124 |

Executed issues per group (G4 unloaded, divided by 4):

| Program | ALU | VALU | LOAD | STORE | FLOW |
|---|---:|---:|---:|---:|---:|
| `861-dispatch-store` | 8.75 | 4 | 0.75 | 16 | 4.25 |
| `native-gather` | 8 | 2 | 8 | 0 | 3 |
| `native-dispatch` | 60.75 | 3 | 6.75 | 0 | 5 |
| `select-mobius` | 9.75 | 28 | 0.75 | 0 | 0 |
| `select-vselect` | 0.75 | 7 | 0.75 | 0 | 21 |

Ladder verdicts. These use the `Rung`/`Outcome` API of `scripts/reduced_ladder.py` (PR #232)
through `dispatch_rungs.register_ladder`, with the reference being `861-dispatch-store`:

| Rung | Gather (895 native) | Dispatch prototype |
|---|---|---|
| G1 unloaded | BEAT by 2 | LOSE by 6 |
| G4, 895 mix | BEAT by 1 | LOSE by 9 |
| G4, LOAD-bound | **LOSE by 13** | LOSE by 23 |
| G4, FLOW-bound | BEAT by 5 | LOSE by 9 |

## What the 861 gains from dispatch, and where

The 861 encoding trades LOAD for FLOW and STORE:
- Per group, it saves **7.25 LOAD**: 3 table VLOADs per cohort instead of 8 gathers per
  group.
- It pays **+1.25 FLOW**: one jump per lane pair plus one rejoin, against three address
  vselects.
- It puts 16 STOREs on an engine that has slack in both kernels.
- Arithmetic is roughly neutral: +0.75 ALU and +2 VALU per group. The node XOR is needed in
  either form, and the dispatch form fuses it into the case.

So the gain is LOAD, and it is real only where LOAD binds and FLOW does not.
- In the LOAD-bound rung the 861 form is 3 cycles over its background and the 895 gather
  is 16: the gather loses by 13.
- In the FLOW-bound rung the 861 form loses by 5.
- At the 895's own mix, where both engines are within a few percent of capacity, the two
  break even (57 against 56).

This is a rung-scale count, but it agrees in sign with the 22 net LOADs that
[two-region-stage1-dispatch.md](two-region-stage1-dispatch.md) credits to the 861's late
region.

Two things the rung does not credit to the 861:
- Its case bundles are full. Each one carries 12 ALU, 6 VALU, 2 LOAD and 2 STORE of
  unrelated work, so its 33-cycle chain is not latency added to the schedule.
- It forms all 16 targets in two vector FMAs ahead of time.

The rung's background filling models the first only approximately, because every program
here has fixed slots.

## Why our native splice lost 7 cycles

PR #196 went 919 → 902 against 895. Its path delta is +36 ALU, +2 VALU, +2 LOAD and +6 FLOW.
The rung isolates the cause: it is the prototype's construction, not dispatch itself. Even
in the LOAD-bound rung, where dispatch should win by 13, the prototype loses by 23, because
it does not release LOAD and it adds latency and FLOW:

1. **It releases almost no LOAD: 6.75 per group against the 861 form's 0.75.** Each group
   loads its own key constants (7 and 2) and four per-pair entry constants. The removed 8
   gathers come back as 3 table VLOADs plus 6 constants, which is the splice's +2 LOAD on
   the path.
2. **Target formation is scalar and serial: about 28 ALU per group.** It masks, doubles
   three times and adds per pair. The 861 form uses two VALU multiply-adds over the key
   vector against resident per-family base vectors. The prototype's 11-bundle dependent
   prefix per group is why it runs 66 cycles at G4 whatever the load: the background is
   absorbed into its latency.
3. **It copies fields instead of consuming them: 24 copies plus 8 XORs per group.** The 861
   fuses the XOR into the case and stores the children through the STORE engine, which has
   slack.
4. **It rejoins after every group: 5 FLOW per group, not 4.25.** In the splice, the identity
   capture and the three table-address `add_imm`s also take FLOW. That is +6 FLOW in a kernel
   that issues 846 FLOW in 895 cycles (94.5%), where each added FLOW issue can cost up to a
   cycle.

The deficiency to name before dispatch goes into the emitter is this. A dispatch lowering
pays off only with vector target formation hoisted ahead of the chain, one chain and one
rejoin per cohort, consumers fused into the case bodies (and STORE for reloaded children),
a table loaded once, and a placement where LOAD binds and FLOW has slack. Per dispatched
group the FLOW row is `FLOW ≥ 846 − 3g + 4.25g`, priced against 7.25 LOADs saved.

## Limits

- The straight-line programs are list-scheduled greedily, not optimally. No CP-SAT lower
  bound was computed for them. The loaded variants fill background into a fixed program
  schedule rather than co-scheduling it.
- The 861 form here is the 861's encoding re-laid on a compact layout: its cases are 2
  apart, not scattered over 61,904 positions. It is not a slice of the tape; the tape's
  stage 1 is proved separately in [cfg-dataflow.md](cfg-dataflow.md). Its children reach
  memory and a later VLOAD reloads them; that reload is not charged.
- The native dispatch program is the prototype as checked in. The splice's later
  improvements (multiply by 8, hoisted constants, no masks: a 10-tick path) live inside
  `native_dispatch_splice.py` and were not lifted.
- The record table location (index memory at `idx_p + 224..247`) and both header layouts
  are outside this interface.

## Reproduce

```sh
uv run python -m scripts.research.dispatch_rungs --json /tmp/rungs.json   # 48 rows, a few minutes
uv run pytest tests/test_dispatch_rungs.py                                 # about 10 s
```
