# One D7 staging address across both input layouts

The four-word D7 layout can use one absolute slab under both supported headers. This removes 63 scalar address additions if each result uses a LOAD literal. That version needs **1,780 LOADs**, 60 over the 860-tick capacity. A mix of three literals, four FLOW immediates and 56 original scalar adds for those same 63 results fits both LOAD and FLOW budgets. The balanced executable saves **seven arithmetic lanes** and still needs **430 fewer lanes** to fit 860.

| Physical program | Cycles | ALU | VALU | Arithmetic lanes | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Cleaned ten-group source | 889 | 10,517 | 5,190 | 52,037 | 1,719 | 851 | 621 |
| Shared staging, literals | 936 | 10,454 | 5,190 | 51,974 | 1,780 | 856 | 621 |
| Shared staging, 32 relative FLOW relays | 944 | 10,454 | 5,190 | 51,974 | 1,748 | 888 | 621 |
| Shared staging, balanced encodings | 902 | 10,510 | 5,190 | 52,030 | 1,720 | 860 | 621 |
| Shared staging, exact free R7 vectors | — | 10,445 | 5,148 | 51,629 | 1,719 | 817 | 148 |
| Free R7 vectors, 32 relative FLOW relays | — | 10,445 | 5,148 | 51,629 | 1,687 | 849 | 148 |

The comparison starts from the [ten-group source cleanup](../dual16-anchor-retirement/README.md). The last two rows supply translated source R7 vectors externally at their original dependence points and grant the same producer retirement as that study. They leave 29 arithmetic lanes above capacity before paying for a replacement R7 producer. The executable rows keep the original calendar and serialize overflow. The all-literal and 32-relay executable rows both require 2,636 combined LOAD and FLOW issues against 2,580 available at 860. Trading these two ports alone cannot close that gap.

## Shared width-four placement

The frozen Indices/Values slab is `[2054,2566)`. With an eighth header word it is `[2055,2567)`. The placement chooses the lower base from the two input images and retains the original four-word records and eight-word staging packets. Word 2054 is a protected leaf in the eight-word header layout. The first packet targets one word higher and reads scratch one word higher. Seven demanded words retain their translated locations. The last lane lands on the next packet's dead lane zero. The original first packet's lane zero is also dead to every demanding reader. All protected words remain intact, including the leaf that may be read by later raw gathers.

Every original D5 anchor producer also addresses one of the 64 staged D7 VSTOREs. Changing its output translates both consumers together. The original dynamic `I+504` was also shared by an initial Values VLOAD and the final Values VSTORE. Both keep a paid dynamic `I+504` in a separate scratch word. The original header load also feeds four FLOW immediates that rebase the four leaves of the existing R9 VSELECT tree. This compensates for the D7 translation before the R9 raw-node loads. The four original leaf literals disappear, while their four VALU broadcasts stay. In total the all-literal variant adds 61 LOAD and five FLOW issues and removes 63 scalar ALU issues. The sibling [packet coordinate study](../ordinary-packet-coordinates/README.md) explains why width four keeps the native R9 binary add.

For each header the supplier check covers 8,192 D5 lookup cases, 32,768 D7 lookup cases and 131,072 R9 lookup cases. It checks the three D5 data fields by precise provenance, both anchor fields by their exact translated values, the three demanded D7 words by precise provenance, and the R9 raw node from the unchanged absolute address. It also checks the protected frame. Every real tape runs on the unchanged Machines for four seeds under each header and checks final Values, header, tree and the local extra region. The frozen vendored correctness and speed suite also passes on the real literal and balanced tapes.

With other issue dates held, the exact scratch-version windows for the 63 ordinary literals end by source tick 66. A maximum matching admits five of the 63 into existing LOAD slots in the real source or six with the free R7 vectors. The matching counts all existing free LOAD slots before charging the new exceptional first address and the rebased setup. Retiming the rest of the source may change the result.

## Dense three-word placement check

A dense D7 table fits 384 payload words in 48 VSTOREs at `[2055,2439)`. Retaining the current D7 read lanes 5–7 requires pointers `A+3r−5` for row `r` and payload base `A`. The staged addresses are `A+8k`. The 64 anchor fields select odd rows in the actual source, so exactly 16 can double as stage addresses. This uses **96** distinct anchor and stage values instead of 64. The first read starts five words before the dense payload and sees protected words in dead lanes. Demanded source reads of initial data in the dense span finish by tick 21 on the frozen layout and tick 20 on the eight-word layout. Native D7 reads begin at tick 110 and final Values writes in the span begin at tick 870.

An R9 FMA can consume the new D7 address directly by multiplying it by `4 × 3⁻¹ = 2863311532 mod 2³²` and rebasing the existing full four-leaf selector. Each R9 site still uses one vector instruction. The 32 binary adds turn into FMAs and lose the option of shifting those operations to scalar ALU. The coefficient has no existing literal in the source. The accounting below charges a literal and broadcast for it.

| Dense fixed-source price | LOAD before port trades | FLOW before port trades | STORE | Least arithmetic lanes after trading into 860 LOAD and FLOW |
| --- | ---: | ---: | ---: | ---: |
| Real R7 readers and anchor bank held | 1,812 | 856 | 605 | 52,070 |
| Exact free R7 vectors | 1,703 | 817 | 132 | 51,637 |

This prices explicit address definitions as literals, relative FLOW immediates or scalar ALU. It grants the revised D7 coefficients, scratch relocation and memory lease scheduling for free. In the fixed source, only three words in each of 46 dense blocks and six in the other two are already aligned for a contiguous VSTORE. No full dense tape was built. The narrower placement reduces STORE by 16 at increased arithmetic cost under these encodings. A different address producer or joint redesign could have different costs. The [earlier width-three consumer control](../scatter-packet-consumers/README.md) uses a different producer; the [uniform signed-coordinate storage bound](https://github.com/jmalicki/anthropic-perf-eval/pull/770) concerns a uniform carry without the loaded anchor fields studied here.

## Reproduce

```sh
d=docs/research/shared-d7-staging
PYTHONPATH=. python "$d/shared_stage.py" --write-executable /tmp/d7-literals.json --write-balanced /tmp/d7-balanced.json
PYTHONPATH=. python "$d/dense.py"
```

The first command prints the matching, exact counted issues, tape digests, concrete replays and static supplier checks. Both optional paths must be new files. The second prints the finite layout and address-form census.
