# A modulo-selected D7 root in a shared packet layout

The finite search found a full batch-256 layout for the D3, D5 and D7 records with **504 distinct payload words** in the **511-word** intersection of the two benchmark input spans. It retains the contiguous child pair in every window. The D7 root uses two ports selected by one vector remainder on already-assembled pointer operands.

## Addresses and field roles

- The D7 window for ordinal `n` starts at the **absolute** word `P7 = 2050 + 4*n`, for `n=0…127`. The root is at offset 0 when `P7 % 3` is zero and offset 5 otherwise. The left and right children stay at offsets 6 and 7. There are 42 zero cases and 86 nonzero cases.
- The 40 D3 and D5 windows start at `2062 + 12*j`, for `j=0…39`. Each group of five has its D3 window at `P3 = 2086 + 60*g`. Its four D5 windows start at `P3±12` and `P3±24`. All five use root offset 4 and child offsets 0 and 1.
- The probe maps D5 windows by the existing signed address convention. For mirrored first and second branch bits `f,b` (one means left), positive step for `f=1` and negative step for `f=0`, the displacement is `signed_step(f)*(b-2)`. Thus ordinary left-left, left-right, right-left, right-right tree order reads offsets `[-12,-24,+12,+24]`. [Signed packet convention](../../studies/native-signed-packet-layouts.md)

Every payload address is in `[2055,2566)`. Address 2054, a frozen index and an extended-header tree word, remains untouched. The complete eight-word load windows lie in `[2050,2566)` and only the three designated lanes are operands. On the frozen layout 255 payload words use the index array and 249 use the values array. On the extended header the split is 256 and 248.

## Same absolute pointers on both headers

The two layouts use the same absolute `P7` words and hence the same modulo phase. The paired replay uses an absolute base literal 2050, stride literal 4, modulus literal 3, and three vector broadcasts. With the vector of logical ordinals live, it issues one pointer FMA and one remainder per vector. The remainder is itself a zero/nonzero predicate, ready for a select after the candidate operands are assembled.

An index-relative `P7` base needs offset −4 on the frozen header and −5 on the extended header. Reusing −4 on both moves every extended-header pointer by one word and changes the root port on 85 of 128 records. An affine alternative with runtime headers takes `index_p - forest_p + 3` to obtain the common base, paying one subtraction and one increment before the broadcast when the headers are already available. The shallow center 2086 likewise has index-relative offsets 32 and 31, or can be produced by `index_p - forest_p + 39`. An independent literal center pays a scalar literal and a broadcast. Shallow pitch and step constants also need setup if they are absent from the surrounding kernel.

These are address and setup costs, before operand assembly. Building the conditional candidate vectors from independent packet loads, carrying the ordinals, and checking when the value array becomes available for the lease remain separate compiler work. This proof assigns no cycle credit.

## Complete search in the fixed-port family

The search derives the common span and all feasible D7 base addresses from the header bounds, stride and mandatory child ports. It tries constant roots and both root choices of every direct zero/nonzero modulo from 2 to 8. The shallow center and signed step use noninterleaved five-record groups with one shared pitch. The common span bounds the step, pitch and phase. Each candidate must fit all window reads, keep payloads disjoint inside and across groups, and avoid the deep payload set.

The search returns three center phases for modulus 3, 2086, 2098, and 2110, and the same three physical layouts for modulus 6 because all D7 addresses are even. Every result uses pitch 60 and step 12. Pitch 60 repeats the phase of both the four-word record stride and the modulo-three gate. The finite comparison finds zero pitch-64 solutions and zero constant-root solutions in this family. Other port arrangements, modulo ranges, and interleaved group layouts are outside that comparison.

The independent replay stores and reads all 504 distinct heap-node identifiers through each actual interpreter. It checks all 168 full VLOADs, all 128 reconstructed absolute deep pointers and their machine remainders, and the unleased words against the original memory. The probe's synthetic program is for validation. [Search and replay receipt](receipt.json)

```sh
uv run python scripts/build_slot.py run --slot any-build --who modulo-layout \
  --purpose 'Rediscover and verify shared packet geometry' --minutes 2 -- \
  uv run python -m scripts.research.modulo_packet_layout
```
