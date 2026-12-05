# Feeding full-size packet gathers from discovered pointer fields

A scan of the compiler SSA found 128 pairs of lane-wise gathers for which the later address is an affine expression in the preceding address, scalar values shared by the lanes, and at most two Boolean SSA results. All eight lanes must have identifiable VLOAD users on each side. The scan uses data dependencies, operand widths and definitions. Z3 checked the proposed expression against each original address calculation for arbitrary values of the earlier address and scalar inputs in every Boolean case. There were 96 four-case and 32 two-case families. An independent pointer-array example exercises discovery with one flag and a different stride. [Discovery](discover.py) · [Identity checker](check_identity.py)

The physical experiment exercises the 32 families whose predecessor reads the native 32-row D5 table. The arbitrary-input address analysis checks both supported headers. Each earlier read addresses one of the actual record starts and its first three words still contain the expected masked tree values. For each possible predecessor row, the address formula determines four descendant pointers. These share a base and have offsets 0, −3, −6 and −9 relative to the first pointer. One stored pointer and two multiply-adds suffice, two pointers allow a select and a multiply-add, and four allow three selects. The original bits remain inputs to each form.

## What ran

The diagnostic changes the program that supplies all 256 R7 gather addresses. Its 32 replacement vector definitions also feed the original later readers of those addresses. At 252 of the 256 earlier loads, the machine has no future read of the upper five scratch-word versions, so the load can read the new record directly. At four sites a subsequent select reads the original eighth word. Each of those sites retains its original load and separately reads the new record. After packing the fields, the diagnostic removes 32 original address multiply-adds and 32 bias selects whose scratch results are dead. In the one- and two-field arms it rebinds the final multiply-add to the selected input. In the four-field arm selects produce the final address.

The compact layouts use consecutive rows of four or five words. Against the original three-word stride, their row bases translate with one vector multiply-add because three is invertible modulo 2³². The seven-word layout uses the split lease. All three programs construct and restore their tables. The measurements charge the field copies needed to form vectors for the new selector. Scratch allocation keeps the added ranges disjoint from live original word versions and checks the source budget of 1,535 words. The serialization is a diagnostic lowering, with original unrelated bundles retained. [Layout and restore certificate](../native-lease/README.md) · [Physical transformation and replay](route_replay.py)

| Stored pointer fields per row | Written table words | Backing VLOADs for restore | ALU issues | VALU issues | FLOW issues | LOAD issues | STORE issues | Replayed cycles |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original arithmetic | 0 | 0 | 10,471 | 5,273 | 861 | 1,655 | 95 | 883 |
| One | 128 | 18 | 10,953 | 5,308 | 925 | 1,702 | 127 | 1,378 |
| Two | 160 | 29 | 11,241 | 5,275 | 1,008 | 1,712 | 135 | 1,446 |
| Four | 224 | 31 | 11,935 | 5,375 | 1,154 | 1,717 | 151 | 1,724 |

All three reroutings passed full-memory replay and comparison against the reference outputs on two seeds under both headers. All 256 downstream pointer words agreed with the original at their defining boundaries in every run. [Tape hashes and complete results](measured.json)

Keeping fewer fields helps twice. Capturing a single field across eight packet loads costs eight scalar copies per group, versus 32 for four fields. The compact layout also makes it cheaper to locate each packet. Even the one-field form adds **762 arithmetic lanes** over the original tape and has 925 FLOW instructions, each needing its own issue cycle. The 925-cycle floor applies to retiming these fixed physical instructions. Changing field placement, instruction choice, scratch layout or restoration strategy requires new accounting. The expanded native graph's independent 882 lower bound has its own choice scope. [Full-size target screen](https://github.com/jmalicki/anthropic-perf-eval/pull/659)

## Reproduction

Use the full native affine archive from the [ordinary compiler experiment](https://github.com/jmalicki/anthropic-perf-eval/pull/654). The physical driver checks both source digests. Address identities can also be checked on another well-formed compiler SSA export. The two-bit limit bounds the discovery grammar and leaves the original program available.

```sh
export PYTHONPATH=.:docs/research/native-lease
study=docs/research/ssa-gather-fields
python "$study/discover.py" "$NATIVE_AFFINE_ARCHIVE/native.ssa.json"
python "$study/check_identity.py" "$NATIVE_AFFINE_ARCHIVE/native.ssa.json"
python -m pytest -q tests/test_ssa_gather_fields.py
for fields in 1 2 4; do
  python "$study/route_replay.py" "$NATIVE_AFFINE_ARCHIVE" --fields "$fields"
done
```
