# Connected three-word packets at 885 cycles

The [graded 885 recipe](stage1-graded-885-plan.json) builds three tables from the original tree. Each record stores the encoded child nodes in fields 0 and 1 and its own encoded node in field 2. The kernel carries the physical record address across rounds 3, 5 and 7 and rebases it to the ordinary round-9 tree pointer. At rounds 4, 6, 8 and 15 every group consumes the appropriate child directly from its earlier packet loads. The round-8 child thus needs no new tree read.

Let I be the input index base. The eight depth-3 records occupy I+[0,24). The 32 depth-5 records occupy I+[24,120). Both tables use index storage. The 128 depth-7 records occupy I+[120,504), leasing the tail of the indices and part of the values. Setup writes 504 payload words. The last eight-word read of each table ends at offsets 29, 125 and 509 respectively, within the 512-word combined input span. Only the three payload words of a record supply node values. Input values reach scratch before leasing, and final output stores recover the value array. No table writes tree or header words.

| Native construction | Cycles | Arithmetic lanes | LOAD | STORE | FLOW | Peak scratch |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Shared packet sink and dedicated child bank | 888 | 52,999 | 1,672 | 1,279 | 860 | 1,501 |
| Three tables, independent addresses | 930 | 55,453 | 1,646 | 95 | 490 | 1,170 |
| Physical carries at rounds 5, 7 and 9 | 918 | 54,741 | 1,651 | 95 | 586 | 1,248 |
| Direct child selection at four rounds | 898 | 53,461 | 1,651 | 95 | 714 | 1,163 |
| Precise D3/D5 index footprints and 30 alternate address forms | **885** | **52,720** | **1,654** | **95** | **844** | **1,248** |

The 930, 918 and 898 controls advertised all three tables as using the combined span. Giving the first two their narrower footprints enables all 32 three-bit address rewrites. The narrow version with its ordinary address forms takes 889 cycles. It reaches 885 when groups 2 through 31 use form B.

Frozen execution on seeds 123 and 9241 charges 40,960 arithmetic lanes to the primary hash, 4,096 to node XOR and 3,584 to parity. Compared with 888, payload routing falls from 544 to zero arithmetic lanes, and C5 repairs fall from 1,024 to 768. Index/address lanes increase from 2,064 to 2,320. Broadcast and constant/setup cost 240 and 241 respectively. Tree preprocessing and dynamically unused lanes sum to 511 on either seed. The physical arithmetic lower bound for the 885 graph is 879 cycles.

The full tape passes the upstream strict correctness and speed suites, two-layout replay and dataflow verification, and the separately checked frozen memory frame. Its instruction SHA-256 is `51eef11b9e02b5246506bbd1381ccf26a8dee55a7b473a17618b42728bb2b42d`. The pin rebuilds the recipe and verifies the full instruction and file digests.

```sh
python scripts/build_slot.py run --slot any-build --who native-885-replay --purpose 'Reproduce the 885 native tape' --minutes 15 -- python -m pytest -o addopts= -q tests/test_891_incumbent_pin.py -k 885
```

The temporal memory checker also proves all final outputs and protected memory against the pinned 888 kernel on both layouts. For an encoded strided field, it enumerates every reachable read address, checks the current stored word against the immutable source word and common XOR mask, and verifies the modular affine address map on the entire set. With a 65-node query limit and deterministic Z3 resource limit of 25,000, each layout needs two solver queries. Neither layout had an unknown or a counterexample.


## One-FMA depth-5 addresses at 884 cycles

The [884 recipe](stage1-graded-884-plan.json) changes only round 5 in groups 0 through 7. Each group selects one of the four constant path offsets on FLOW before a single physical-address FMA. The shared new constants are included in the totals. The tape uses 52,674 arithmetic lanes, 1,656 loads, 95 stores, 860 flow issues and 1,235 peak scratch words. It passes the strict frozen suite and frame check. Full temporal equivalence against the pinned 885 kernel proves all final values and protected memory on both headers with zero SMT queries.

The same lowering on the first 16 groups uses 52,610 lanes and takes 892 cycles. With 20 groups it uses 52,578 lanes and takes 899. These settings trade too much FLOW capacity for the arithmetic saved.
