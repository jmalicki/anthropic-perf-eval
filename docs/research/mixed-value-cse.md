# Cross-origin CSE in the six-cell splice

The six-cell cut has one verified transfer-free reduced lowering worth **one VALU issue, or eight pooled arithmetic lanes**, on both header arms. It shares a vector of eight 19s already charged in the native tape. Full-splice allocation remains a condition of taking the credit. With the earlier setup DCE and literal selections held fixed, the provisional pre-repair counts would move from 51,557 to 51,549 on W7 and from 51,555 to 51,547 on W8.

## One shared eight-word bank

| Origin | Physical producer | Producer value |
| --- | --- | --- |
| Woven W7 or W8 | PC 2 LOAD 1, then PC 3 VALU 1 | `const s26,19` followed by `vbroadcast s41,s26` |
| Public 861 | PC 3 VALU 2 | `multiply_add s1407,s1250,s1416,s865`, lane-wise `2 × 9 + 1` |

The donor equalities at issue 0 produce the unit vector. The donor loads the round count 16 and tree base 7 from the frozen header, giving the separate 9 broadcast. Doubling the unit vector gives 2. The 19 identity therefore holds for every input under the selected h10/b256/r16 contracts, regardless of tree contents, input values or case dispatch. The native side uses a literal in both arms. All eight complete output words agree. The proof works regardless of whether a later use interprets a word as an arithmetic value, predicate or address.

The donor producer belongs to the charged set on all nine paths, after excluding prior raw-load grants. The native literal and broadcast are retained. The broadcast itself is outside the literal-rebinding reservations. Across the evaluated paths the paid donor consumers of this version occur at ticks 732–773, while the native bank is live from the end of tick 3 through the read at tick 886. Its first retained overwrite is at the end of tick 886. Those are origin-tape intervals. Stage 2 must bind the sharing to the emitted schedule, including its own latest donor read and the earliest native overwrite.

Across the complete pinned donor tape, including untraversed case alternatives, the donor bank `s1407..1414` has one physical writer, 3,483 operand spans and zero operands that straddle its boundary. The replacement can redirect complete operand spans to the shared bank. The rule for selecting it is to keep the native literal and broadcast, merge the two eight-word versions, and retire donor PC 3 VALU 2 once. Require exact reaching versions and simultaneous whole-width placement. The shared bank can use a retained native bank if its live window covers all rewired readers. A spill, adapter, or duplicate lowering requires pricing its real issues.

The reduced witness uses the exact native broadcast and shift from the pinned tape, plus the exact donor FMA and late VSELECT. The alternative rewrites that VSELECT's false arm to the native bank. Both calendars take three bundles. The separate calendar issues three VALU operations and the shared calendar issues two, with no move and identical outputs in 4,096 full-u32 frozen replays. The native VLOAD refreshes the dynamic shift input in the same bundle as the broadcast, preserving the original read-before-write use of scratch word 26. A separate 32-case frozen projection replaces the donor FMA with the native broadcast in the original donor destination, with the literal supplied in the donor's sole globally untouched scratch word. That projection preserves all final scratch and memory, the case-address tape, and the 861-cycle count. It checks the entire donor bank against real downstream consumers. The reduced witness establishes the one-issue credit and the projection establishes compatibility on the preserved donor placement.

## Scope of the search

The audit rebuilds complete lane operands from physical scratch reaching versions and compares exact u32 term identities with both origins in one term store. It takes the trial-62 issue masks from the authenticated whole-tape receipt, subtracts retired native startup issues, and excludes the previously matched raw grants. It uses paired canonical prehash ports as shared symbolic inputs. Initial header words fold under the pinned geometry and certified raw tree and Values reads use their logical word identity. Other memory loads remain private symbolic inputs. Selects retain their two actual operand arms and full predicates. This pass gives no credit for parity or zero-mask equivalence by itself.

All nine paths agree on **17 ALU / 4 VALU / 2 FLOW** raw matches on W7 and **10 / 4 / 2** on W8. They are all exact constant-valued issues. The u32-multiply/add proof above is the selected VALU match. The other matching vectors contain 1, 9 and 16. Each has at least one physical reader spanning words both inside and outside its donor bank. The vector of ones also has paid reads from tick 1, whereas both matching native broadcasts issue at tick 8. The scalar matches require a reaching-version and wider-operand check before a scalar rebind constitutes a whole-issue saving. Only the 19 vector has a worked shared lowering here. A different term normalization or alias proof could reveal more identities.

The new credit is a paid donor issue. It leaves the native literal and broadcast in place and does not take a second credit for a literal rebind, raw match, retained guard, setup DCE, or striped coefficient work. It neither repairs donor writes nor places the complete splice.

## Reproduce

Use the pinned public kernel and the directory containing the whole-tape, startup and woven artifacts named below. The audit checks the public and woven instruction digests, both dynamic PC sequences and the exact selected cut sites against their receipts.

```sh
python -m scripts.research.mixed_value_cse \
  "$PUBLIC_861" "$RECEIPTS" --verify-19 32 > mixed-cse.json
```

The inputs in `$RECEIPTS` are `whole-tape-stage1-nine.json.gz`, `exterior-startup-stage1.json.gz` and `woven-native.kernel.json`. The same verification function was also run separately with 4,096 reduced cases.
