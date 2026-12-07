# Sparse setup splats with shared D7 staging

Five setup broadcasts produce only seven demanded words in the ten-group source. Applying the sparse lowering to the [shared D7 layout](README.md) removes five VALU issues, adds one scalar ALU and adds one FLOW, for a saving of 39 arithmetic lanes before port balancing. The balanced executable remains at 902 cycles and saves 38 lanes from the prior balanced tape. It is 392 lanes above the pooled arithmetic capacity of 860 ticks.

| Program | Cycles | ALU | VALU | Arithmetic lanes | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Shared staging, literal addresses and sparse splats | 937 | 10,455 | 5,185 | 51,935 | 1,780 | 857 | 621 |
| Shared staging, 32 relative addresses and sparse splats | 945 | 10,455 | 5,185 | 51,935 | 1,748 | 889 | 621 |
| Shared staging, balanced addresses and sparse splats | 902 | 10,512 | 5,185 | 51,992 | 1,720 | 860 | 621 |
| Exact external R7 vectors, literal addresses and sparse splats | — | 10,446 | 5,143 | 51,590 | 1,719 | 818 | 148 |
| Exact external R7 vectors, 32 relative addresses and sparse splats | — | 10,446 | 5,143 | 51,590 | 1,687 | 850 | 148 |

The lowering removes both broadcasts at source tick 40, both at 45 and the broadcast at 46. The only demanded result from the first vector select becomes a scalar select at source tick 41. Two scalar selects replace the vector select at tick 46. The first occupies its source-relative tick; the second shares a new bundle immediately after that tick with a scalar copy. The shared-staging date map places the edits at their source-relative ticks on calendars that include staging spills. The balanced tape uses three relative FLOW immediates, 57 original ALU additions and three literals among the 63 ordinary stage address definitions. One stage address changes from FLOW back to scalar ALU to pay for the additional select.

For every real arm, full symbolic memory replay matches the corresponding shared-staging tape under both headers. The exact address-set and data-provenance check independently checks the translated D5 and D7 witnesses, original D9 raw-node addresses and protected frame. Each real arm also passes four full-value replays on each ABI. The balanced tape passes all nine vendored correctness and speed tests.

The last two rows inject all 32 exact source R7 vectors after their corresponding translated bundles. These counters grant the private bank and producer removal and leave ten pooled arithmetic lanes below 860 capacity, with only one LOAD free for the literal version. The fixed engines still need 126 more scalar ALU slots than 860 ticks provide and have 17 unused VALU slots. These controls estimate the remaining budget for an actual supplier and possible arithmetic repacking. Both pass eight injected reference replays and abstract D7 and D9 supplier checks and protected-frame proof under the grant. A second symbolic check injects each exact vector term from the matched real shared-staging tape and compares all final words either tape may write. Both tapes agree on all 767 words under the frozen header and all 768 words under the eight-word header, including the final Indices.

```sh
PYTHONPATH=. python docs/research/shared-d7-staging/sparse_splats.py --write-balanced /tmp/d7-balanced-sparse.json
```

The optional output path must be a new file. The driver prints issue counts, tape digests and both header receipts.
