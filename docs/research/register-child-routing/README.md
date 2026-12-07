# Routing selected child words into registers

The compiler can reach 886 cycles on the ordinary 887-cycle banked input by selecting one group's child words directly into eight consecutive registers before the vector XOR. The existing packed version computes the XOR on both alternatives and then selects. Direct selection removes eight arithmetic lanes and adds seven FLOW instructions per eight children. Both versions use the same number of LOADs and STOREs. The compiler discovers eligible sites from exclusive scalar copies and a lane-wise select in SSA. For the one- and two-site comparisons, the driver forces the last eligible groups in source order. Its scheduling input contains no public program or reference clock. [Banked input](https://github.com/jmalicki/anthropic-perf-eval/pull/875) · [Rank-fed inputs and controls](../r5-rank-carry/README.md)

## What changed in the compiler

The one-group result composes two existing passes. To test all eligible groups together we also needed to support canonical SSA at the twelve sites using the existing memory bank. Previously the child-bank pass recognized the child only after the packed-XOR pass had distributed a common XOR over both alternatives. It can now recognize the two original columns of packet fields directly. For each lane it checks that both fields belong to the same source packet as the later grandchild selection and are separate from its four inputs. It binds the real predicate and routes the selected word to the original select destination. The existing XOR and its consumers keep reading that destination. The memory version still goes through the normal lease and overwrite checks.

This lets the same program route its twelve stored groups and choose a register implementation for any of the other twenty groups. No placement or ordering privilege is needed. The native regression builds both canonical and distributed forms and checks the selected and refused sites.

## Full machine results

The stock input uses the prior mixed R3 address representation. The second input carries all 32 R5 row ranks and provides more FLOW headroom. Each compiler result passed physical-to-SSA checks, both header layouts' graded memory checks and reference replay on two seeds. Temporal SSA equivalence independently proves all 256 output Values on each ABI for the changed one-group, two-group, all-register and mixed programs. [Physical receipts](physical.json) · [All-input output checks](equivalence.json)

| R5 input and R6 choice | Cycles | Arithmetic lanes | FLOW | LOAD | STORE |
|---|---:|---:|---:|---:|---:|
| Stock, 12 banks and the original packed XORs | 887 | 52,859 | 844 | 1,671 | 1,279 |
| Stock, one group assembled by copying before select | 887 | 52,867 | 844 | 1,671 | 1,279 |
| Stock, one group selected directly | 886 | 52,851 | 851 | 1,671 | 1,279 |
| Stock, two groups selected directly | 886 | 52,843 | 858 | 1,671 | 1,279 |
| All ranks, 12 banks and the original packed XORs | 891 | 53,114 | 810 | 1,670 | 1,279 |
| All ranks, one group selected directly | 890 | 53,106 | 817 | 1,670 | 1,279 |
| All ranks, 14 groups selected directly | 929 | 53,002 | 908 | 1,670 | 1,279 |
| All ranks, 20 groups selected directly | 996 | 52,954 | 950 | 1,670 | 1,279 |
| All ranks, seven direct groups and 25 bank groups | 1,001 | 52,954 | 859 | 1,683 | 1,487 |
| All ranks, all 32 groups using the bank | 983 | 52,954 | 810 | 1,690 | 1,599 |

The last three rows remove the same 160 arithmetic lanes and produce the same output. Each additional register group buys back 16 STOREs and one LOAD for seven FLOW instructions. The mixed arm spends the available FLOW capacity first. Starting at 810 FLOW with a target of 860 allows seven register groups, leaving thirteen additional groups that have to use memory to obtain all 160 lanes of savings. Even this mixed program takes 1,001 cycles. A fixed retiming proves a 995-cycle floor for this mixed arm. At a target of 994 cycles, 1,149 stores would have to issue between ticks 83 and 656, which have only 1,148 slots. The count balance alone misses this interval. [All-bank result and compulsory issue interval](https://github.com/jmalicki/anthropic-perf-eval/pull/885)

CP-SAT retiming with the fixed instructions and allocated scratch proves the one-group copy-assembly input optimal at 887 and the direct input optimal at 886. The one-worker runs requested two deterministic units and consumed 0.010939 and 0.011843 respectively, both with zero branches. The two-group direct program also closes at 886 in 0.011391 deterministic units with zero branches. For the one-group direct program at 885, 1,903 vector instructions would have to fit in the 1,902 slots from ticks 321 through 637. These bounds cover the individual physical instruction graphs. [Checked retiming certificates](physical.json)

## Comparison with the 861-cycle reference

On the frozen benchmark, the packed native 880 uses 95 STORE issues, the stock direct 886 uses 1,279, the public 861 uses 1,434, and the all-bank 983 uses 1,599. The reference uses the selected store destination to route both the child value and the pointer needed for the following lookup. On the measured reference traces, 256 later vector loads take their address directly from a reloaded word. The packed native 880 has zero such loads. Our register comparison changes the child delivery while leaving its downstream pointer construction in place. [Full native and public provenance comparison](../native-859-work-budget.md) · [Proof of the reference's ordered wide stores](https://github.com/jmalicki/anthropic-perf-eval/pull/821) · [Full compiler trial of joint child and continuation routing](https://github.com/jmalicki/anthropic-perf-eval/pull/889)

## What still prevents 860

We reran the earlier bank-and-pointer relaxation on the actual register programs. It retains the shallow hash-input XORs and the source's real row or rank and branch bits, and grants the named address and payload deliveries. On the all-rank, 20-register-group tape, even giving away every R7 payload and both pointer families leaves 51,553 arithmetic lanes between the first and last ticks. That is 73 more than can issue there at 860. The all-bank program has the same arithmetic obstruction. The two sources spend those lanes on the same measured arithmetic roles. The register program leaves 562 FLOW and 255 STORE instructions in that relaxation, compared with 423 FLOW and 575 STORE in the all-bank program. Supplying the granted computations would consume additional resources. [Source-bound results](retained-work.json) · [Definition of the relaxation](https://github.com/jmalicki/anthropic-perf-eval/pull/885)

## Reproduce

Build the native Python extension for this revision and set `NATIVE` to its import directory. Run from the repository root. Each case writes an explicit copied-input control and the demanded-register variant.

```sh
d=docs/research/register-child-routing
PYTHONPATH="$NATIVE:." python "$d/build.py" "$OUT/stock-one" original 1
PYTHONPATH="$NATIVE:." python "$d/build.py" "$OUT/stock-two" original 2
PYTHONPATH="$NATIVE:." python "$d/build.py" "$OUT/rank-one" a-carry 1
PYTHONPATH="$NATIVE:." python "$d/build.py" "$OUT/rank-fourteen" a-carry 14
PYTHONPATH="$NATIVE:." python "$d/build.py" "$OUT/rank-twenty" a-carry 20
PYTHONPATH="$NATIVE:." python "$d/build.py" "$OUT/mixed" a-carry 7 --bank-other-children
```

Use the rank study's `measure.py` to rebuild the `original` and `a-carry` comparison inputs. Run `prove.py RESULT --pair NAME ORIGINAL CHANGED` for the selected comparisons. For a fixed retiming, run the repository solver slot with one worker and use the same filenames before collecting the case. The collector checks the physical program identity, returned tape and compulsory interval.

```sh
PYTHONPATH=. python -m scripts.reschedule_kernel "$CASE/kernel.json" --both-headers --workers 1 \
  --hint original --cpsat-deterministic-time 2 --cpsat-mandatory-window-floor --seeds 0 \
  --save-kernel "$CASE/retimed.kernel.json" --json "$CASE/retimed.json" -q
PYTHONPATH=. python "$d/collect.py" "$OUT/physical.json" --case stock-direct "$CASE"
```

For the last arithmetic comparison use the `rank.py` checker from [the store-routing study](https://github.com/jmalicki/anthropic-perf-eval/pull/885) with the SSA and instruction digests in each register program's receipt.
