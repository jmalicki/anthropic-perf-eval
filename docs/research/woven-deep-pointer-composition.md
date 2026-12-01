# Composing woven coefficients and deep-pointer forwarding

The arithmetic recipe in [the affine-view study](affine-constant-views.md)
materializes shared alternating coefficients on the graded 895 body.
Eliding the two scalar-only broadcasts then reduces that body's arithmetic
to 53,236 lane units. This experiment combines that exact construction with
[the pinned nine-site deep-pointer rewrite](pinned-deep-pointer.md).

The composer reconstructs the old-to-woven scratch map by pairing every
retained physical operation and checking all of its scratch views. It
translates only the actual pointer edits and requires each edited original
slot to still exist in the woven body. Shifted load consumers, relocated
parity banks and both startup branch arms are generated from the source
SSA and the saved constructor recipe. Neither a full kernel blob nor a
preselected destination group list supplies the output.

| Executed path | Cycles | ALU + 8 × VALU | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original portable body, either layout | 895 | 53,270 | 1,684 | 1,087 | 846 |
| Woven and forwarded, seven-word layout | 895 | 53,239 | 1,684 | 1,087 | 837 |
| Woven and forwarded, eight-word layout | 895 | 53,239 | 1,684 | 1,087 | 838 |

Counts are from executed machine paths. The dual layout startup uses three
extra ALU slots and the local return needs one extra FLOW slot. The static
image has 1,786 bundles. Both layout frame checks pass on the sampled
inputs, and the frozen strict correctness and speed suite passes at 895.
This shows the two transformations can coexist on the pinned calendar.
A runtime improvement would require rescheduling the retained operations.

Using the exact archived 895 pair from the pinned-pointer study:

```sh
python -m scripts.research.compose_woven_deep_pointer \
  /tmp/graded895/graded.kernel.json /tmp/graded895/graded.ssa.json \
  docs/studies/affine-views-895-arithmetic.json /tmp/woven-deep.kernel.json
sh scripts/check_upstream.sh --strict --kernel /tmp/woven-deep.kernel.json
```

The emitted JSON SHA-256 is
`11624e3afdb906c18e67d961de6fbb8ac9c089e7a7162792d67e3908f4c775d7`.
