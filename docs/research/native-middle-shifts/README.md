# A source-verified 905-shift warm start with the original drain

The native 883-cycle assignment can shift operation 878 from one VALU issue at tick 8 to eight independently represented ALU lanes at that same tick. The eight lane clocks already have value 8 in the original assignment. The verified delta therefore changes only `shift_878` from zero to one and `total_shifted_ops` from 904 to 905. Full replay checks all original constraints including the engine and scratch cumulatives. The eight original drain VALU issue identities and dates stay fixed, and the drain still has zero ALU issues.

| Measured quantity | Original | Verified 905-shift donor |
| --- | ---: | ---: |
| Makespan | 883 | 883 |
| W7 VALU issues | 27 | 27 |
| W7 ALU issues | 19 | 19 |
| W7 arithmetic lanes | 235 | 235 |
| W14 VALU issues | 69 | 68 |
| W14 ALU issues | 86 | 94 |
| W14 arithmetic lanes | 638 | 638 |
| Drain VALU issues | 8 | 8 |
| Drain ALU issues | 0 | 0 |

This is a complete assignment of the original source model. It does not close the W7 startup deficit or prove an 882 schedule.

## Fixed-clock compatibility

Keep the original issue anchors and other operation clocks and modes, apart from the candidate groups' scalar lanes and first-write and completion auxiliaries. Require every added ALU lane to issue at a tick in [7, 880). The 24 spare slots occur at ticks 7, 8, 11, 13, 150 and 879. Their respective capacities are 1, 11, 4, 1, 1 and 6. Only seven of those slots are at or after W14, fewer than the eight required for an isolated shift wholly within that later range.

For each of the 2,892 unshifted VALU candidates in [7, 880), the checker derives inclusive lane windows from original difference constraints. An edge is enabled only under the tested original guard assignment. It draws bounds from fixed external clocks and accounts for each operation's completion bounds. Unit-slot interval matching then identifies five individually compatible operations, **878, 879, 943, 944 and 1038**. Every lane of each must issue at tick 8. Each separate operation is replayed against the full original model.

The checker recomputes timing windows with both or all three candidate guards selected, removing changed clocks from the fixed external bound set. Every one of the ten candidate pairs still requires 16 lanes in the 11 spare ALU slots at tick 8. The ten candidate triples require 24 slots in the same window. Thus no pair or triple from those five combines under the tested fixed-clock policy. More than three added shifts is impossible from the count of all spare ALU slots under that policy. The result does not rule out additional shifts under coordinated retiming or exchanges with previously shifted operations.

## Reproduce

The [receipt](receipt.json) lists every admissible single flip, the combined windows, and the preserved original drain issue dates. The [complete assignment](donor-905.json.gz) may also be reconstructed from the pinned source export.

```sh
export PYTHONPATH=.
python docs/research/native-middle-shifts/study.py \
  docs/research/native-proof-strength/native-control.pb.gz \
  --write-highest donor-905.json
```

The uncompressed assignment SHA-256 is `176c2acc802369222a73c66c611b72a63f19e958bee7281c74bb723811093e47`. The study runs interval matching and exact constraint replay without a solver.
