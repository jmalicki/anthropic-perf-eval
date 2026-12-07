# Filling spare packet-select lanes and folding unit strides

The native workload has 64 half-packet VSELECTs at R6. Each produces four demanded child words and has four result lanes with no semantic consumer. The high part of the following R7 address uses the same predicate. A spare lane can in principle select an address bias for the opposite-parity packet while the original lanes select children. The existing scratch inputs prevent that fusion on all 64 sites.

## Both input arms must carry the extra semantics

The source audit authenticates the native 883 SSA and tape, matches all 32 preceding D5 address packs to their R6 half-selects and following R7 addresses, and checks physical slots. The two R7 bias arms share a scalar root and differ by −6 modulo 2³² in every group. Both R6 half-selects use the exact same predicate as that R7 VSELECT. Their original child arguments read offsets zero and one of each matching D5 packet. [Source checker](check.py) · [64 half-select bindings](receipt.json)

Each half-select's physical arms start one word apart. In group zero the even result's arms start at 940 and 941. On odd lane one, the first arm would read scratch 941, the second arm's existing child for even lane zero. All four spare lanes of this half conflict with at least one demanded child. The same check gives four conflicts in every half, across both parities. Changing the output scratch base does not change these input aliases.

The obstruction also prices arbitrary scratch bases if both halves produce the complete auxiliary vector using their spare lanes. Each of the two width-eight input views needs the original payloads on one parity and the corresponding bias on the other. A shared address would require one scratch word to hold a left and a right child, a child and a bias, or the two different biases at the same pre-bundle cut. Those values cannot be identified for arbitrary tree payloads. The full views must therefore be disjoint. Keeping both child words directly in the packet would place the two arm bases one word apart, since the words occur at offsets zero and one and serve the same lane. At least one of the original child words per packet must move. This gives **eight child moves per group**, or **256 word moves** across all 32 groups, even with free bias inputs and free recombination of the mixed outputs. If all 32 standalone high selects disappear, ALU or VALU copies cost at least 256 arithmetic lanes and save at most 32 FLOW issues. A scalar FLOW copy shifts one word of cost into FLOW. Additional loads or a different packet representation would require separate accounting.

The bound covers the existing pair of full physical VSELECTs, their original child lane mapping, and the two adjacent payload fields. A reduced machine control verifies the fusion for all 256 Boolean predicate patterns when both disjoint arms already contain the needed payloads and biases. It also checks that reversing overlap orientation does not remove the conflicts. [Reduced controls](../../../tests/test_native_gather_select_fusion.py)

The 860 budget has 51,600 arithmetic lanes. Starting from 861 FLOW issues, a 32-select reduction can afford at most 31 FLOW copies at H860. That leaves at least 225 extra arithmetic lanes, or at least 52,880 in total. The public 861 uses 51,499, with 512 fewer R7 address lanes than the native tape. That contrast locates an opportunity in how the address is produced, beyond reusing spare output lanes on this packet layout. [Reference comparison and original census](../target860-resource/README.md)

## Reproduction

Use the full archive from the [ordinary compiler experiment](https://github.com/jmalicki/anthropic-perf-eval/pull/654).

```sh
export PYTHONPATH=.
study=docs/research/native-gather-select-fusion
python "$study/check.py" "$NATIVE_AFFINE_ARCHIVE" | cmp - "$study/receipt.json"
python -m pytest -q tests/test_native_gather_select_fusion.py
```
