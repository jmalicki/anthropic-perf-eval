# Values-only D7 staging in Tree

This study stages D7 in the ordinary benchmark input image using the frozen seven-word and local eight-word headers. The only final output checked by the vendored grader is the 256-word Values slice. The candidate may overwrite the first 511 tree words and use the disposable Indices and Values area before the final output stores. There is no appended memory, injected snapshot, or change to either machine. The preserved-frame Tree−5 experiment has a separate contract. [Tree−5 storage study](../tree-d7-lease/README.md)

D7 packet `k` uses `Tree−1+8k` as its address, with VLOAD lanes 5–7 providing the three demanded words. Those words have the same addresses as a `Tree−5+8k` packet with lanes 1–3. Keeping the original readout lanes lets the 64 D5 field-zero anchors also supply the D7 store addresses. The first packet shifts its store to `Tree` and shifts its original payload by one lane. The preceding header word is untouched, and its extra write in the next packet is to padding. The raw-address census excludes the identified D3, D5, D7 and R7 bank reads and finds the last remaining demanded raw read of the overwritten range at tick 118 of the original source. Six D7 stores are held until after their respective last raw reads. All D7 gathers are later. All eight replays leave both headers and the rest of Tree unchanged and change exactly 511 Tree words.

The D3 and D5 setup and consumers move by the same typed `+2032` displacement into the Indices area. The three R7 banks move to `Indices+56`, `+64` and `+72`. This retires the 29 old D3/D5 restores and three old R7 bank restores. Four paid scalar bias leaves preserve R9's original raw-tree addresses. Preserving the full frame would also require restoring the modified tree words. [D3 and D5 exchange](https://github.com/jmalicki/anthropic-perf-eval/pull/790)

| Address setup and delayed-store operands | Cycles | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| FLOW offsets and scalar copies | 951 | 10,567 | 5,185 | 1,716 | 884 | 589 |
| ALU offsets and scalar copies | 928 | 10,606 | 5,185 | 1,716 | 856 | 589 |
| ALU offsets and existing versions held to STORE | 924 | 10,570 | 5,185 | 1,716 | 856 | 589 |

Each row is a physical executable with a complete scratch assignment. Each passed four reference replays per ABI. The 924-cycle row also passed all nine tests in the vendored grader. Its four detached D7 anchors are paid together with the 24 R7 bank addresses, and physical scratch assignment keeps the delayed payloads alive without the 36 scalar copies.

Both the 924-cycle arm and its scalar R9/R10 sibling pass the whole-input symbolic comparison. For each ABI the proof independently checks 393,316 raw, 4,096 D3, 8,192 D5, 58 bank and 32,768 D7 possible address instances. It proves the affine address relationships and compares each demanded value to its original producer before comparing all 256 final Values terms. The scalar arm replaces all 512 lane-seven VLOADs with scalar LOADs. Its four existing bias-setting ALUs use early 512 and 4–7 constants to compensate R9, and R10 uses an existing 2 instead of 9 in its subtraction. All five issue counts and the 924 cycles are identical. [Protected-layout scalar control](https://github.com/jmalicki/anthropic-perf-eval/pull/797)

The direct bypass control forwards all 464 exact reaching scalar STORE inputs to the consumers of their 58 R7 bank VLOADs, keeping the original vector operand lanes. The complete substitution fails scratch binding. In the first recorded contradiction, a D5 VLOAD fixes two adjacent live lanes, while the later vector FMA requires a different overlapping lane to occupy the same word as one of them. This excludes simultaneous zero-copy forwarding with the existing vector operands. All 58 individual load bypasses also fail their fixed-calendar relative scratch constraints. Changed operand layouts or explicitly paid copies are separate choices.

A paid forwarding control replaces all 58 bank LOADs and their 464 STOREs with scalar `x+0` captures at the old STORE dates. It first checks the complete layout with copies and then tries each of the 464 individual copy omissions. Every such trial conflicts with a live scratch version in the current operand layout. The physical calendar adds 249 ALU overflow bundles. The resulting **1,173-cycle** executable issues 11,034 ALU, 5,185 VALU, 1,658 LOAD, 856 FLOW and 125 STORE. It passes the same symbolic Values comparison and all nine vendored tests. Its 11,034 scalar issues alone require at least 920 cycles at 12 per tick, before considering the other engines or dependencies. The check covers individual copy omissions and the complete unmodified-operand bypass. It leaves joint changes to the D5 VLOAD destinations, lane mappings and issue order open.

## Reproduce

Use the project Python from the repository root and a checkout of the [D3/D5 exchange at `fa6424c3`](https://github.com/jmalicki/anthropic-perf-eval/commit/fa6424c3). Pick a new output directory.

```sh
study=docs/research/graded-tree-d7
migrate=/path/to/d3-d5-exchange-checkout/docs/research/d3-d5-exchange
out=$(mktemp -d)
PYTHONPATH=. python "$study/build.py" "$migrate" --out "$out/flow.json"
PYTHONPATH=. python "$study/build.py" "$migrate" --bank-alu --out "$out/alu.json"
PYTHONPATH=. python "$study/build.py" "$migrate" --bank-alu --no-deferred-copies --verify --out "$out/hold.json"
PYTHONPATH=. python "$study/build.py" "$migrate" --bank-alu --no-deferred-copies --scalar-raw --verify --out "$out/scalar.json"
PYTHONPATH=. python "$study/pure_replay.py" "$out/hold.json" --grader
PYTHONPATH=. python "$study/build.py" "$migrate" --bank-alu --no-deferred-copies --direct-bank partial
PYTHONPATH=. python "$study/build.py" "$migrate" --bank-alu --no-deferred-copies --scalar-raw --direct-bank repair --verify --out "$out/repair.json"
PYTHONPATH=. python "$study/build.py" "$migrate" --bank-alu --no-deferred-copies --direct-bank all
```

The last command exits with the scratch binding conflict described above. All other commands exit only after the full physical replay.

## Consuming scattered record fields with scalar adds

The staged program stores selected fields of eight unrelated D5 record loads and reloads them as a contiguous vector of later addresses. This experiment moves the common address field to the final addition. For each selected lane, the high address is either the common field or that field minus eight. The original vector operations compute the displacement relative to zero. Eight scalar adds consume the D5 fields in their existing scratch locations and write the original eight result versions. The builder checks the supplying store and record for each lane, checks the eight-word difference across every reachable row on both headers, and proves both arithmetic identities modulo 2³² using Z3.

Across all 32 groups this retires 58 vector loads and 464 scalar stores. It introduces 256 scalar adds and one zero broadcast. Extending the loaded fields through those adds collides with other live lanes tied to the same scratch word. The implemented repair uses another 192 scalar copies. This establishes a feasible repair cost for this construction. A different assignment or record layout could use fewer.

The resulting 11,018 scalar operations alone require 919 cycles at twelve per cycle for this fixed encoding. The initial executable used 1,114 cycles. A new scratch assignment and list schedule reached 923. Both calendars returned the expected 256 Values on four seeds per header, passed all nine vendored tests and overwrote 511 Tree words. The 923 calendar additionally passed the retimer's symbolic whole-memory comparison against its 1,114-cycle input. The 919 bound covers the scalar encoding in this experiment. The full Values comparison against the original staged producer here is by physical replay. [Counts and digests](scattered-add.json)

Reproduce with the migration checkout from the preceding section and the retimer from PR #803 at `a57a8662`. Use a fresh output directory and the same project Python environment in both worktrees.

```sh
PYTHONPATH=. python docs/research/graded-tree-d7/scattered_add.py "$migrate" "$out/scatter.json"
(cd "$retimer" && PYTHONPATH=. python docs/research/vectorize-scalar-users/reallocate.py "$out/scatter.json" "$out/retimed.json")
PYTHONPATH=. python docs/research/graded-tree-d7/pure_replay.py "$out/retimed.json"
PYTHONPATH=. python docs/research/graded-tree-d7/pure_replay.py "$out/retimed.json" --grader
```
