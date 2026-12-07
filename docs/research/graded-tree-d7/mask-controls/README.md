# Reduced tagged-parent cursor controls

The fixture uses the selected `SignedParent` with bias 6, steps −26 and −5,
and pitch 16. Each arm reads the same parent and child locations from one
immutable fixture image. The parent starts relative to absolute word 2048
are `11, 16, 32, 58, 75, 80, 96, 122`. All three demanded parent and child
fields are retained. The solver charges eight full parent VLOADs and eight
full child VLOADs per group, including their physical read windows.

For comparison, the original candidates recover the parent page with
`P3 & -16` and apply the remaining child offset using either a selected
bias plus ADD or an ADD plus an FMA for the low bit. The alternative
selects mask 143 or 139 and computes `P3 | mask`. All three retain the
same final `-8*b3` FMA. Mask admission derives the two masks from the
complete eight-cursor domain with `cursor_masks` and requires exact
equality for both low-bit arms. The original candidates do not rely on
the fixed mask filling the correct bits of a tagged parent.

The ready fixture takes the actual tagged parent cursor and normalized
`b3` as live inputs. The cold fixture instead takes the three early flags
and pays the two selects, signed low-bit expression, and FMA that form
the parent. In both fixtures the low child decision depends on a scalar
XOR of each actually loaded parent field and an independent fixture word,
followed by normalization with `& 1`. Constants and broadcasts are
charged in all arms. This cut excludes table construction, the rest of
the hash, preceding branch producers, D7, D14, and competition for
scratch or issues from surrounding rounds. It uses SSA scratch slots
without reuse. Its makespans apply to this issue model.

| Fixture | Original incumbent / bound | Forced mask incumbent / bound | Open incumbent / bound | Open selection |
| --- | ---: | ---: | ---: | --- |
| Parent ready | 14 / 14 | 14 / 14 | 14 / 14 | Original arithmetic |
| Cold signed parent | 18 / 18 | 19 / 19 | 18 / 18 | Original arithmetic |
| Incompatible tag | 14 / 14 | Mask absent | 14 / 14 | Original select |

The ready forced mask issues 20 LOAD, 7 VALU, 8 ALU and 1 FLOW against
21 LOAD, 9 VALU, 8 ALU and 1 FLOW for the original selected in that
control. The cold forced mask trades one extra FLOW for one fewer LOAD
and three fewer VALU issues than the winning arithmetic original.
Both open solves include the original candidates and one optional mask
candidate when admitted. The solver optimizes makespan, and the reported
selection is the arm it returned.

The negative fixture changes the reachable parent cursor for rank 1 from
2064 to 2068 and moves its three payload words accordingly. That change
sets bit 2 inside the same page. The `b4=1` result would have to clear
that bit while setting missing high bits. Neither OR nor AND can realize
the full domain. The original and open runs have identical graph and tape
SHA-256 values and replay the changed parent and the original child
mapping. No replacement arm is introduced.

Every arm used one worker, seed 0, and one deterministic unit. All eight
runs reached optimality. Each selected tape ran all 32 rank/decision
cases per ABI for each of three replay seeds. The replay checks both
physical pointer values, each complete eight-word VLOAD, all demanded
fields, exact cycle counts, and unchanged memory. Those checks do not
validate the full tape's setup lifetime or its address domains.

Run from the repository root in the solver slot with the project Python
and OR-Tools 9.15.6755.

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python docs/research/graded-tree-d7/mask-controls/compare.py --budget 1
```

The graph hashes, tape hashes, selected arms and consumed deterministic
units are recorded in `receipt.jsonl`.
