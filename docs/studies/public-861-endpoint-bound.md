# The fixed public-861 graph needs 861 counted bundles

The pinned frozen7 tape executes 10,307 scalar ALU slots, 5,149 VALU slots, 1,684 LOAD slots, 1,434 STORE slots and 849 FLOW slots per nontrapping path. Arithmetic uses **51,499 lanes** with at most 60 per counted bundle. The 860-bundle budget leaves **101** idle lanes. The original schedule leaves 44 lanes idle in the first bundle, one at PC 67, and 12, 44 and 60 in the last three, for 161 total.

## Scope of the bound

The [target certificate](public-861-target-domains.md) gives 773 common bundles including the entry jump at PC 772, 32 case bundles and 56 common bundles from PC 61848. A representative seed-0 path enters the first case at PC 59350 and jumps from PC 46043 to PC 61848 after the final case. Every certified alternative in every case has the same engine counts and destination words. The checker requires both properties and retains a scratch read only if every variant of that same layer and slot reads the word. Reaching writers are therefore invariant for each retained read. The proof covers every reachable trace and allows extra combinations of independently enumerated alternatives.

The arithmetic accounting applies to the **whole executed graph**, including both common regions and every selected case. The strong bound keeps the original physical scratch binding, read-from relationships, and write and overwrite order. The frozen machine reads all operands before committing a bundle, so RAW and WAW edges cost one bundle while WAR edges permit coissue. The optional encoding change scalarizes a binary VALU operation into eight ALU slots in the same bundle. The optimization relaxes memory ordering, the control calendar and all capacity outside each terminal window. In particular, it places no store at a specified terminal cycle and permits any store whose edges allow it. A valid retiming must satisfy this relaxation even if it moves work across the dispatch boundary.

The first bundle can issue at most eight scalar operations and one vector operation, forcing 44 idle arithmetic lanes. The terminal CP-SAT projection maximizes issued arithmetic while respecting the path-invariant scratch edges and the machine's issue limits, including two stores per cycle.

| Terminal bundles | Maximum arithmetic lanes, either encoding | Minimum idle arithmetic lanes |
| ---: | ---: | ---: |
| 1 | 0 | 60 |
| 2 | 16 | 104 |
| 3 | 64 | 116 |
| 4 | 124 | 116 |

Every arithmetic operation has a strict scratch successor. In the last two bundles, issuing each eligible eight-lane finishing group requires its own store in the last bundle. There are four such groups and room for two. The last three together force 116 idle lanes, which with startup yields **160** unavoidable idle lanes. Thus `51,499 + 160 = 51,659 > 860 × 60 = 51,600`. Allowing the standard whole-vector shift gives the same optimum. A second bound keeps only RAW edges and even splits shiftable vector work into individually timed lanes. The first and last bundles still force 104 idle lanes, already three more than 860 can afford with unchanged work.

The common prefix through the entry jump has 1,546 LOAD slots and is full at width two. The 32 case bundles are all full on ALU, VALU, LOAD and STORE. The existing rescheduler independently rejects a 55-bundle common suffix with the suffix operation set fixed, with or without whole-vector shifts, even with memory constraints omitted. Moving operations between regions cannot evade the whole-graph bound.

## Which assumption to change

Retiming the final hash group leaves the operand relationships intact. The last two stores are full eight-word stores at addresses 2518 and 2526 on the frozen header. The two contiguous blocks already use the minimum two STORE slots for those 16 words. Different grouping or earlier store placement can only close the full deficit if it changes the graph or is paired with work reduction. Even filling the two bundles before the last store leaves 44 startup plus 60 terminal idle lanes, three over the 860 budget. A drain-only rewrite with the original work and startup would have to let at least three arithmetic lanes issue in the final bundle, which requires changing a strict successor relationship. Reassociating the final hash can change the earlier tail packing, but retains this obstruction if every final arithmetic result still needs a later store.

This favors reducing non-hash work in the interior for a one-cycle experiment. If the 160-lane endpoint restriction remains in force, the net reduction must be at least 59 arithmetic lanes. The exact [packet and dispatch cone audit](public-861-third-dispatch-key.md#scope-of-the-opportunity) gives 48 gross arithmetic lanes from making the original dispatch target operands free, below that threshold. Its packet-field cone is 381 gross lanes with the fields supplied for free. A compiler alternative must account for constructing those fields and the selected operands. The published three-key diagnostic removes one load under its larger code layout, adds 11 arithmetic lanes, and runs in 864, so the gross cone is an opportunity size.

## Checked predicate reuse

A small compiler rewrite can reuse a resident vector whose **zero/nonzero mask** equals the one already built for a `vselect`. At PC 13, scratch 750–757 supplies four nonzero values followed by four zero values. The earlier source begins at scratch 1507 and was prepared by four scalar self-comparisons at PC 0. Those comparisons feed only this select over the certified paths. Rebinding the predicate and retiring the comparisons leaves the rest of the bundles and all jump addresses intact. The checker proves the two masks with finite prefix values, verifies single-consumer reaching definitions and checks that the removed words have all been overwritten by the end of PC 42. The patched machine state and the state of the original tape coincide from that point on.

The rewrite reduces work to **51,495 lanes**. It also increases unavoidable startup idle from 44 to 48, so the 860 deficit remains 59 lanes. It is a checked way to change the operand-binding and work-count assumptions. Its location at startup explains why it does not deliver net cycle pressure relief. Frozen replay on 24 seeds compared exact executed PCs, all final memory, final scratch and reference output values. Both versions executed 861 counted bundles. The candidate also passed strict upstream correctness and every speed test.

## Reproduce

The programs stay in the ignored local cache. The commands use the original sealed tape and emit a modified tape only for local replay.

```sh
uv run python -m scripts.public_kernel_archive fetch 861
uv run python -m scripts.research.public_861_endpoint_bound \
  artifacts/public-kernels/861.kernel.json --probe-suffix
uv run python -m scripts.research.public_861_predicate_reuse \
  artifacts/public-kernels/861.kernel.json \
  --out artifacts/public-kernels/861-predicate-reuse.kernel.json --seeds 24
sh scripts/check_upstream.sh --strict \
  --kernel artifacts/public-kernels/861-predicate-reuse.kernel.json
```
