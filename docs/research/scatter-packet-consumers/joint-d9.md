# One arithmetic issue for the real R9 address

The aligned D7 address P supplies the raw window start P − 1536 − 2h − l for two Boolean hash decisions. The slim source selects the high bias, adds it to P and subtracts l. The new program selects the original high bias and its one-smaller counterpart under h, selects between them under l and adds the result to P. All D9 gathers and the D10 recurrence receive the exact same address. The 32 chains share two new scalar constants and two broadcasts. The checker extends the actual scratch versions of P and the original selected bias to the final addition, and requires the omitted intermediate to have no other reader.

On the public frozen 861 trace for seed 123, a step-270 vector subtraction reads a selected constant in the first port (1032 in the traced lane) and the actual D7 pointer-bank reload from step 116 in the second (102). Two high-bit selections and a late low-bit selection produce that constant. The native address increases with its staged D7 position and adds a signed bias using its own producer and both headers.

| Whole slim tape | Compacted cycles | ALU | VALU | LOAD | STORE | FLOW | Arithmetic lanes |
|---|---:|---:|---:|---:|---:|---:|---:|
| Original streamed slim lowering | 964 | 10477 | 5274 | 1689 | 392 | 845 | 52669 |
| Ten joint sites, five rebindings | 979 | 10482 | 5266 | 1691 | 392 | 860 | 52610 |
| All 32 joint R9 sites | 1019 | 10477 | 5244 | 1691 | 392 | 909 | 52429 |
| All 32, six rebindings | 1019 | 10483 | 5244 | 1691 | 392 | 903 | 52435 |

The 32-site alternative retires 256 recurring R9 arithmetic lanes. Two new broadcasts cost 16 lanes, giving 240 net saved. Its 52429 arithmetic lanes exceed the 860-cycle pooled budget by 829, and its FLOW count exceeds capacity by 49. Even removing all 31 immediate additions would leave 878 vector selects. The ten-site tape fits the 860 FLOW budget and saves 59 net arithmetic lanes. Other capacities and dependencies still limit its actual schedule.

The original slim trace retained the baseline R5, R7 and R9 arithmetic counts. If further lowerings could save the 192 R5 and 512 R7 lanes seen in the public comparison at zero extra arithmetic, the 32-site case would still need 125 additional net lanes before packing, scratch and setup effects.

The immediate rebinding pass requires space on the alternative engine and independently proves each replacement literal or register value on both layouts. Run joint_d9.py using the archive and import paths in README.md. joint_d9.jsonl records the eight measured arms. Each tape passed full protected-memory provenance and four reference executions on each machine.

The rewrite checks the issuing instruction ID and destination lane of every select-to-add and add-to-subtract operand, including partial overwrites. All readers of the removed intermediate must be the expected low subtract. A second pass verifies a physically recolored source and proves both predicates Boolean and both high biases equal to their exact unsigned constants on both headers. Run check_joint_d9.py to replay the positive chain and five negative mutations, including an intervening full broadcast and a single-lane overwrite.
