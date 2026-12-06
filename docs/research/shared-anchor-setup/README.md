# Share the D5 anchor's setup address

The native record builder can use one D5 pointer field for two jobs. Setup puts it into the D5 payload and uses that exact scalar SSA definition to address a D7 setup VSTORE. The `share_staging_address` flag on a `PacketAnchor` matches the target depth, memory region and word offset. The existing record geometry computes those values. The emitter preserves the store's memory annotation and lets ordinary SSA dependencies and allocation handle the new use. It shares the initial address definition before any packet lookup. There is no new memory access or assumed value.

The full canonical recipe can use an existing split lease to keep its R9 carry. The first 16 D7 rows occupy the last 48 Tree words and the remaining 112 occupy 336 words of the input slab. These regions are adjacent under both supported headers. D3 and D5 move to input offsets 336 and 360. D5 keeps its two child lanes and adds one anchor field. D7 loads from five words before the root lane to retain adjacent children in lanes 6 and 7. The original R5 and R9 address carries and all strided child selects remain enabled. The narrower options are shareable for 14 D7 setup stores. Late restore addresses keep separate scalar producers.

| Canonical 256 × 16 greedy build | Cycles | ALU | VALU | LOAD | STORE | FLOW | Arithmetic lanes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 883 | 10,471 | 5,273 | 1,655 | 95 | 861 | 52,655 |
| One anchor, two FMAs | 930 | 9,883 | 5,448 | 1,712 | 105 | 735 | 53,467 |
| Shared setup, two FMAs | 929 | 9,901 | 5,444 | 1,711 | 105 | 735 | 53,453 |
| Shared setup, two digit selects and one FMA | 949 | 8,949 | 5,531 | 1,711 | 105 | 799 | 53,197 |
| Shared setup and chained offsets, two FMAs | 920 | 10,013 | 5,430 | 1,693 | 105 | 733 | 53,453 |
| Shared setup and chained offsets, two digit selects and one FMA | 947 | 9,133 | 5,508 | 1,693 | 105 | 797 | 53,197 |

The matched setup share removes 14 arithmetic lanes and one issued LOAD. Greedy scheduling also rebalances the ALU and VALU counts. The existing `chain_setup_offsets` option shares power-of-two increments between D5 anchor fields, saving another 18 LOAD and two FLOW with the same arithmetic count. The digit selects remove one R7 vector FMA per group and add two FLOW issues per group. The resulting binding still needs to retire another 1,597 arithmetic lanes to fit 860, even with perfect ALU and VALU pooling.

The first anchored graph adds 256 D5 scalar copies, 36 setup address additions and 50 setup literal choices. It pays for the full D7 payload and the six saved Tree vectors and restores. Its two-FMA arm issues as many R7 FMAs as the original. The original 883 tape matches the previous pinned instruction digest `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`. Its original CSE classes apply to its original graph. Each new graph recovers CSE candidates from its own definitions.

The native bank transfer can replace the scalar copies with 256 STOREs and 32 group VLOADs when the required bank is available. The current input-slab lease excludes that provider. At the unchanged digit-select binding, removing just those copies leaves 52,941 arithmetic lanes. The measured LOAD count would rise from 1,711 to 1,743 before any bank setup. With chained offsets the analogous LOAD count is 1,725. Neither prospective binding fits 860 ticks with the existing ports.

## Interaction with affine address CSE

The emitter flag uses the record geometry while constructing the setup graph. The post-emission [affine address pass](../packet-stage-address-cse/README.md) instead proves equality from SSA and can also share with earlier standalone definitions or later memory readers. The passes were checked alone and together on the same canonical split geometry on main `697187f0`.

| Emitter share | Address CSE | Cycles | LOAD | Arithmetic lanes | Distinct physical address pairs |
| --- | --- | ---: | ---: | ---: | ---: |
| Off | Off | 930 | 1,712 | 53,467 | 0 |
| On | Off | 929 | 1,711 | 53,453 | 14 |
| Off | On | 916 | 1,690 | 53,423 | 16 |
| On | On | 920 | 1,693 | 53,426 | 16 |

The post-emission pass covers all 14 emitter pairs and two more. Physical pairs count a repeated store to the same address once for a given supplier. Without the emitter flag the address pass reports 44 rewrites across the graph. With it the pass reports 27. The same pair coverage can therefore give different dependency and issue calendars. The explicit emitter flag gives the one-cycle improvement when address CSE is absent. On this recipe the best of the four uses address CSE alone. Every arm replayed four seeds on each ABI. [Matched overlap receipt](overlap.json)

Run the same two canonical commands below with `--address-cse` and fresh output directories to reproduce the two post-emission arms.

## Matched deterministic scheduling

Each model used one worker, seed zero, and four configured deterministic units. Each compiler run generated a fresh feasible greedy hint for its own graph. The ordinary 883 and the three direct-offset anchor graphs used the same scheduling settings. The digit-select graph lets CP-SAT choose the engine implementations of the 64 digit selects together with its ordinary shift and constant choices.

| Canonical graph | Feasible cycles | Emission bound | Deterministic units consumed |
| --- | ---: | ---: | ---: |
| Original | 883 | 880 | 4.00109 |
| One anchor, two FMAs | 930 | 893 | 4.00537 |
| Shared setup, two FMAs | 929 | 893 | 4.00115 |
| Shared setup, open digit selects | 949 | 889 | 4.00135 |

The separately solved menu has a feasible 883 and a lower bound of 880. Every tested direct-offset anchor graph has a bound above 883. These bounds cover the four compiled instruction graphs and their modeled scheduling choices. The chained providers and other layouts remain outside this proof. Reproduce any row by adding `--cold` to its driver command. [Deterministic receipt](cold.json)

## More exact overlaps can increase scratch use

A separate full 256 × 16 fixture uses the existing generic packet recipe and a four-word D7 stride. An Index→Tree suffix lease holds the last 32 D7 rows. All 32 anchor values coincide with setup VSTORE addresses. The 8 backed-up Tree addresses also serve late restore stores. Sharing all 32 in an earlier prototype made the two-FMA arm's fixed greedy allocation require 2,361 words against a 1,536-word budget. Guarding the restore preserves their ordinary scalar producers. The other 24 shares remove exactly 24 ALU issues at 1,131 cycles with the same 1,505-word peak live scratch count.

The reduced regression finds four stores using a D3 payload lane to address D5 setup and checks the protected frame and final Values on both ABIs. The full driver checks four seeds on each ABI. It compares the header and full Tree and all words from Values to the end of memory. Indices are disposable under the values-only contract. Separate symbolic replay of the canonical matched 930 and 929 tapes compares all written words, including Indices, on both ABIs. The recorded greedy results cover actual lowered tape issues in these layouts.

```sh
uv run pytest -q tests/test_packet_records.py::test_packet_anchor_can_address_its_target_setup_store
PYTHONPATH=. uv run python docs/research/shared-anchor-setup/measure.py canonical-anchor "$OUT/anchor"
PYTHONPATH=. uv run python docs/research/shared-anchor-setup/measure.py canonical-shared "$OUT/shared"
PYTHONPATH=. uv run python docs/research/shared-anchor-setup/check.py \
  "$OUT/anchor/kernel.json" "$OUT/shared/kernel.json"
```

All output directories supplied to the driver must be new. The other canonical arms are `canonical-ordinary`, `canonical-anchor`, `canonical-shared-digit`, `canonical-shared-chain` and `canonical-shared-chain-digit`. The generic full controls are `ordinary`, `mirrored`, `anchor`, `shared`, `shared-digit`, `split`, `split-shared` and `split-shared-digit`. The [greedy receipt](greedy.json) includes exact engine counts, shared store IDs, scratch measurements and tape digests.
