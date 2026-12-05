# Filling spare packet-select lanes and folding unit strides

The native workload has 64 half-packet VSELECTs at R6. Each produces four demanded child words and has four result lanes with no semantic consumer. The high part of the following R7 address uses the same predicate. A spare lane can in principle select an address bias for the opposite-parity packet while the original lanes select children. The existing scratch inputs prevent that fusion on all 64 sites. A separate R9 address simplification saves eight arithmetic lanes and one LOAD on the same tape.

## Both input arms must carry the extra semantics

The source audit authenticates the native 883 SSA and tape, matches all 32 preceding D5 address packs to their R6 half-selects and following R7 addresses, and checks physical slots. The two R7 bias arms share a scalar root and differ by −6 modulo 2³² in every group. Both R6 half-selects use the exact same predicate as that R7 VSELECT. Their original child arguments read offsets zero and one of each matching D5 packet. [Source checker](check.py) · [64 half-select bindings](receipt.json)

Each half-select's physical arms start one word apart. In group zero the even result's arms start at 940 and 941. On odd lane one, the first arm would read scratch 941, the second arm's existing child for even lane zero. All four spare lanes of this half conflict with at least one demanded child. The same check gives four conflicts in every half, across both parities. Changing the output scratch base does not change these input aliases.

The obstruction also prices arbitrary scratch bases if both halves produce the complete auxiliary vector using their spare lanes. Each of the two width-eight input views needs the original payloads on one parity and the corresponding bias on the other. A shared address would require one scratch word to hold a left and a right child, a child and a bias, or the two different biases at the same pre-bundle cut. Those values cannot be identified for arbitrary tree payloads. The full views must therefore be disjoint. Keeping both child words directly in the packet would place the two arm bases one word apart, since the words occur at offsets zero and one and serve the same lane. At least one of the original child words per packet must move. This gives **eight child moves per group**, or **256 additional arithmetic lanes** for scratch moves across all 32 groups, even with free bias inputs and free recombination of the mixed outputs. If all 32 standalone high selects disappear, the optimistic exchange is 32 fewer FLOW issues. Additional loads or a different packet representation would require separate accounting.

The bound covers the existing pair of full physical VSELECTs, their original child lane mapping, and the two adjacent payload fields. A reduced machine control verifies the fusion for all 256 Boolean predicate patterns when both disjoint arms already contain the needed payloads and biases. It also checks that reversing overlap orientation does not remove the conflicts. [Reduced controls](../../../tests/test_native_gather_select_fusion.py)

The 860 budget has 51,600 arithmetic lanes. The original selection needs 52,655. Adding even the optimistic fusion cost makes it 52,911. The public 861 uses 51,499, with 512 fewer R7 address lanes than the native tape. That contrast locates an opportunity in how the address is produced, beyond reusing spare output lanes on this packet layout. [Reference comparison and original census](../target860-resource/README.md)

## Substitute a subtraction for multiplying by −1

The separate R9 site computes `c + (-1)*x` modulo 2³², which is `c - x` for every input word. A matcher finds the full-width broadcast of the exact scalar literal. It binds all 32 consumers to compiled VALU slots and checks the physical pre-bundle reaching versions. Subtraction uses the same destination and address operands and makes the −1 broadcast and its scalar LOAD dead. The rewrite also removes the multiply operand from the gather address dependency chain. Interface addresses, memory footprints and unrelated slots are preserved.

The rebuilt tape changes 32 FMAs to 32 subtractions and drops one VALU broadcast and one scalar LOAD. The final counts are 52,647 arithmetic lanes, 1,654 LOADs and 861 FLOW issues. The tape still runs in 883 cycles at the original issue coordinates. Both ABIs and two seeds matched full memory and the reference output array. This diagnostic prices the identity on the compiled choice and leaves the native pipeline alone. [Physical replay](minus_unit.py) · [Tape hashes and counts](minus-unit.json)

## Reproduction

Use the full archive from the [ordinary compiler experiment](https://github.com/jmalicki/anthropic-perf-eval/pull/654).

```sh
export PYTHONPATH=.
study=docs/research/native-gather-select-fusion
python "$study/check.py" "$NATIVE_AFFINE_ARCHIVE" | cmp - "$study/receipt.json"
python "$study/minus_unit.py" "$NATIVE_AFFINE_ARCHIVE" | cmp - "$study/minus-unit.json"
python -m pytest -q tests/test_native_gather_select_fusion.py
```
