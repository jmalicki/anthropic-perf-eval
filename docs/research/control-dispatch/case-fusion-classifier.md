# Independent gain and bias selection

This scalar classifier picks a gain and bias independently from four choices each. The first case multiplies the sample by the selected gain. The second adds a sample-specific offset to the selected bias. A common suffix adds these two results with 32-bit wraparound. The source uses two four-entry case tables. The generic register-case fusion pass produces one 16-entry table containing both original arithmetic operations.

Both programs start with the same inputs, resident coefficients, and layout constants. The source pays two additions for its jump targets. The fused program pays a multiply and two additions for its target, `32 + 4 * gain_index + bias_index`. Both use the same scheduling and physical linking path. The physical dispatch tables occupy eight case PCs in the original and sixteen in the product.

| Input path | Original cycles / bound | Forced product | Open choice |
| --- | --- | --- | --- |
| Four-step sample normalization, bias index ready | 7 / 7 | 6 / 6 | Product, 6 / 6 |
| Raw sample, bias index decoded from input and offset | 7 / 7 | 8 / 8 | Original, 7 / 7 |

Normalization delays the first arithmetic case long enough to build the joint target. With an encoded bias, the original can jump to its gain case while decoding the bias. The product needs both indices before its first jump. Each run uses one worker, seed zero, and one deterministic unit. The optima apply to the two representations and their declared source dataflow.

For each of the six physical schedules, both Machines execute all 16 input pairs with two seeds. The verifier checks both intermediate arithmetic outputs, the final classifier result, every memory word and the executed cycle count. The receipt contains the selected source digest, schedule, bound and consumed deterministic time. Reproduce it with `PYTHONPATH=. python -m scripts.research.case_fusion_classifier`. [Classifier receipt](case-fusion-classifier.json)
