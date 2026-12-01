# Cold-root kernels at graded geometry

At height 10 and batch 256, the fastest tested seven-round kernel took **400 cycles** with two-level packets and default R3 addresses. The fastest tested nine-round kernel took **544 cycles** with three-level packets and 16 R7 grandchild banks. The archived 16-round plan reproduced **895 cycles**.

The compiler emitted each kernel for its own round count from the root at `8aaa57aadf19`. All used the complete 2,047-word tree, 256 input and output values, graded entry and exit, and the native issue widths and 1,536-word scratch cap. R0 denotes the initial root visit. The retained access rows, scheduler priorities, hash choices and scratch policy come from the [graded 895 plan](stage1-graded-address-895-plan.json). The two deep-gather controls keep the shallow R3/R4 packet.

| Rounds | Deep access and readout | Cycles | Peak live words | ALU | VALU | LOAD | STORE | FLOW | R7 banks |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 7 | D5/D6 gathers | 437 | 849 | 4,321 | 2,508 | 844 | 35 | 236 | 0 |
| 7 | Two-level packet, default R3 addresses | **400** | 1,033 | 4,641 | 2,356 | 602 | 47 | 300 | 0 |
| 7 | Two-level packet, rematched R3 addresses | 410 | 1,044 | 4,763 | 2,410 | 604 | 47 | 334 | 0 |
| 7 | Same, bank requested | 410 | 1,044 | 4,763 | 2,410 | 604 | 47 | 334 | 0 |
| 9 | D5–D8 gathers | 697 | 1,115 | 2,755 | 3,666 | 1,358 | 35 | 236 | 0 |
| 9 | Two-level packet, D7/D8 gathers | 569 | 1,113 | 5,195 | 3,345 | 1,116 | 47 | 300 | 0 |
| 9 | Two-level packet, R7/R8 window pointers | 569 | 1,057 | 5,643 | 3,258 | 1,115 | 47 | 332 | 0 |
| 9 | Three-level packet, R7 scratch select | 552 | 1,313 | 6,450 | 3,272 | 877 | 63 | 396 | 0 |
| 9 | Three-level packet, 1 R7 bank site | 552 | 1,226 | 6,475 | 3,267 | 879 | 95 | 396 | 1 |
| 9 | Three-level packet, 8 R7 bank sites | 548 | 1,349 | 6,457 | 3,248 | 886 | 319 | 396 | 8 |
| 9 | Three-level packet, 16 R7 bank sites | **544** | 1,341 | 6,409 | 3,222 | 894 | 575 | 396 | 16 |
| 9 | Three-level packet, 32 R7 bank sites | 606 | 1,509 | 4,305 | 3,421 | 910 | 1,087 | 396 | 32 |
| 16 | Archived incumbent | **895** | 1,533 | 10,614 | 5,332 | 1,684 | 1,087 | 846 | 32 |

Two-level packets saved 37 cycles and 242 LOAD slots over D5/D6 gathers at seven rounds. The rematched R3 forms added 10 cycles to the default two-level build. The bank request reproduced the rematched instruction digest and admitted zero sites.

At nine rounds, going from two levels to three in scratch saved 17 cycles and 239 LOAD slots. In the matched three-level family, one bank site tied scratch and saved 87 peak live words. Eight banks saved four cycles and 16 saved eight. The 16-site build added 512 STORE and 17 LOAD slots while issuing 50 fewer VALU slots. Full banking added 54 cycles, increased peak live scratch by 196 words and raised the VALU issue floor from 546 to 571 cycles. Each banked group actually issued 32 scalar stores before the R7 vector reload. The bank caps selected consecutive groups starting at group 0. The separate two-level R7 pointer plan lowered pointers for all 32 groups and saved 56 scratch words at the same 569 cycles.

## Incumbent option rematching

- At seven rounds the native validator refused the D5–D7 packet band. Its minimum is eight rounds. The two-level plan ends after D6 and retains all 32 R5 address carries from the shallow packet.
- At nine rounds the validator refused the archived R8 address reuse. A window pointer start requires at least two visits, and R8 is the last one. Disabling that start also removes the R8 packet-to-tree carry and its flow bias. The R5 carry still lowers at 32 sites in the packet builds. The R7 pointer variant starts one round earlier with D7 and D8 both available as raw gathers in the two-level plan.
- The archived graph-local VReg IDs were refused on both prefixes. The archive contains 32 semantic R3 choices, of which 30 change the default encoding. All 32 rematched in the seven-round two-level graph and were verified against lowered SSA. The nine-round packet graphs retain the ordinary index step as a second reader of the three-bit path, so the exclusive-path address-form matcher finds zero sites. The affine packet-address pass also applies at zero sites on both prefixes. The archive retained its 32 affine sites, 30 non-default address forms and 64 packet-address carries.

## Verification and reproduction

Every row compared all 256 values against the simple traversal reference on seeds 1, 7, 123 and 9241. The two layouts checked 2,054 and 4,662 protected words per run, respectively, covering the header, tree and the extended layout's sentinel-filled tail. The index array was available as graded workspace. All 13 schedules passed symbolic machine-to-SSA dataflow replay. Temporal SSA equivalence also proved the nine-round 16-bank and scratch builds agree on the graded frame on both layouts. The 16-round control passed the strict vendored harness, including all eight speed tests.

The [measurement record](graded-root-prefixes-results.json) includes options changed from the incumbent, refusal text, all measured samples, physical issue counts, instruction digests and applied sites. The driver writes exact plans, SSA and executable kernel captures to its output directory.

```sh
sh scripts/build_scheduler_rs.sh --release
out=$(mktemp -d)
uv run python -m scripts.research.graded_root_prefixes --out "$out"
uv run python -m verification.ssa_equivalence \
  "$out/r9-three-level-scratch.ssa.json" "$out/r9-bank-16.ssa.json" --values-only --temporal-memory
sh scripts/check_upstream.sh --strict --kernel "$out/r16-incumbent.kernel.json"
uv run pytest -q tests/test_graded_root_prefixes.py tests/test_packet_band.py \
  tests/test_packet_memory_replay.py tests/test_packet_full_bias.py
```
