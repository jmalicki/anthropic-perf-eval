# What the ordinary expanded graph must change to reach 860

The expanded compiler export has a proved lower bound of **882 cycles** and a checked 883-cycle tape. At 860, even a calendar with no idle arithmetic slots supplies only **51,600 lanes**. Its balanced and unconditional core already requires 52,637, so a replacement must remove or offset at least **1,037 net lanes** from that accounting. The realized 883 selection requires 52,655. Changing this selection's emitted instructions needs at least **1,055 net lane removals** and **one net FLOW removal**. [Expanded graph and 882 proof](../native-affine-expanded/README.md) · [Source-bound census](receipt.json)

Let Dv and Da count retired VALU and ALU issues and Iv and Ia count every introduced issue. A necessary arithmetic test for the selected 883 program is

```text
8 × Dv + Da ≥ 1,055 + 8 × Iv + Ia
```

Even with free replacements and perfect packing, this is at least 132 retired arithmetic issues at eight lanes each. The 860 caps are 5,160 VALU and 10,320 ALU issues. The ordinary tape is over those caps by 113 and 151 issues, respectively. Moving a vector binary operation to eight scalar instructions can help the split while its pooled workload stays the same. This screen grants zero endpoint losses because a new graph needs its own endpoint check.

## Compare executed work with the public 861

The vendored frozen simulator executed the exact ordinary 883 and cached public 861 programs on seeds 123 and 9241. Both runs checked the final value array. The same per-engine totals and grouped role counts were observed on both seeds. Separate setup, preprocessing and dead labels vary, so the table combines them. The public program uses the frozen seven-word layout. [Public input identity and replay](../public-kernels/README.md)

| Executed arithmetic lanes | Ordinary 883 | Public 861 | Public minus ordinary |
| --- | ---: | ---: | ---: |
| Hash body, C5 repair, and node XOR | 45,824 | 45,824 | 0 |
| Parity | 3,584 | 3,580 | −4 |
| Index and address | 2,256 | 1,248 | −1,008 |
| Broadcast | 240 | 48 | −192 |
| Route and dispatch | 0 | 28 | +28 |
| Setup, preprocessing, and dead | 751 | 771 | +20 |
| Total | 52,655 | 51,499 | **−1,156** |

Address reductions at rounds 5, 7 and 9 account for 192, 512 and 256 lanes. Their 960-lane gross credit leaves 95 lanes to remove from the ordinary tape at H860 before paying any replacements. Matching the full 1,008-lane address difference leaves 47. Keeping the ordinary hash body, C5 repair, node XOR and parity at 49,408 lanes gives the lookup and setup graph at most 2,192 arithmetic lanes.

| Executed engine issues | Ordinary 883 | Public 861 | Public headroom at 860 |
| --- | ---: | ---: | ---: |
| ALU | 10,471 | 10,307 | 13 |
| VALU | 5,273 | 5,149 | 11 |
| LOAD | 1,655 | 1,684 | 36 |
| STORE | 95 | 1,434 | 286 |
| FLOW | 861 | 849 | 11 |

The reference's arithmetic count leaves 101 lanes at H860 after paying its introduced arithmetic. Its observed STORE and LOAD increases take 1,339 and 29 issues from the ordinary tape's available budgets, while it frees 12 FLOW issues. The reference realizes a different producer-consumer graph. Its reloaded index-array records supply 256 VLOAD addresses directly and feed the subtraction supplying another 256. The ordinary kernel has zero of either. A native packet representation that carries those address ingredients alongside its payload can target the measured work difference. Its count must include record setup, selects, writes, reloads and any frame restoration. The reference fits the 860 issue budgets on these executions. A legal 860 schedule under the native frame still needs to be constructed.

The [continuation LOAD deadline study](continuation-load-window.md) accounts for all 29 additional LOADs in the public 861 and shows why adding its two bank reloads per group to the native 883 requires other changes to reach 860.

## Screen broadcast forwarding on the full compiler input

This candidate retires a scalar-to-vector broadcast by letting existing binary ALU users read the original scalar and replacing each supported binary VALU user with eight ALU instructions. The screen grants free scratch reassignment and unlimited scalar lifetime. It preserves each consumer's operation and reaching input versions. A vector FMA or a FLOW vselect that reads the broadcast blocks retirement in this family.

The audit matches the ordinary compiler's 18,355 physical issues to its saved schedule and checks the 30 broadcast SSA owners, each with one scalar input. Then it follows actual word definitions at instruction boundaries on the straight-line tape. It includes every direct lane reader and charges each converted vector instruction once when many lanes or two broadcasts feed it. Four producers qualify, SSA operations 12, 26, 53 and 892. Seventeen broadcast definitions have a vselect reader, ten have a multiply-add reader, and one has both.

| Cost of retiring all four eligible broadcasts | Issues |
| --- | ---: |
| Removed broadcasts | 4 VALU |
| Removed binary consumers | 488 VALU |
| Added equivalent scalar consumers | 3,904 ALU |
| Net reduction | **32 pooled lanes** |

This leaves **52,623 arithmetic lanes**, or **1,023 above H860** even after granting arbitrary engine rebalancing and perfect issue packing. The unchanged physical engine split would take 14,375 ALU and 4,781 VALU slots. Even granting free retirement of every one of the ordinary 30 broadcasts would save only 240 lanes. The reference's 192-lane broadcast reduction is larger than this family can supply by forwarding on the unchanged graph. It accompanies changes to the lookup consumers that keep those broadcasts live.

## Reproduce

Run from the repository root in the project Python environment. The archived native tape and its broadcast-owner projection come from the ordinary compiler run at revision 65d011daf608. The exact full original schedule SHA-256 is 84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b. Supplying that full schedule instead of the compact owner projection repeats the one-to-one ownership check. The public tape stays in the local cache. The checker reconstructs the source work count and performs both seeded replays without solving a scheduling model.

```sh
study=docs/research/target860-resource
PYTHONPATH=packages/cpsat_lab:docs/research/native-proof-strength:. \
  python "$study/target_capacity.py" docs/research/native-affine-expanded/model.pb.gz \
  "$study/native.kernel.json.gz" "$study/broadcast-owners.json" \
  artifacts/public-kernels/861.kernel.json
```
