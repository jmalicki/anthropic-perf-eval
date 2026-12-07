# Carrying a tagged parent cursor through a child lookup

The archived 861-cycle program spends 256 arithmetic lanes forming round-3 addresses. The previous packed canonical program spent 512. The reference forms an address with a signed product whose factors come from existing branch choices. A compiler can use the same algebra when placing records, provided the parent address still carries enough information for its next use. [Reference recurrence](../../studies/packet-fma-recurrence.md)

We enumerated 26 layouts that support a signed-product parent and recover the next 32-word block with an AND. The selected control replayed at 893 cycles. For a second family we required aligned 16-word pages and a clear tag bit in every parent address. Two layouts meet the signed-product equation in the enumerated domain. For the first, define the branch bits as `b0…b4` and rank as `r = 7 − 4b0 − 2b1 − b2`. Its parent address is

```text
P3 = 2048 + (6 if b0 else 70) + (-5 if b1 else -26) * (b2 - 2)
P5 = (P3 | (139 if b4 else 143)) - 8*b3
   = 2048 + 143 + 16*r - 8*b3 - 4*b4
```

The eight parent starts relative to 2048 are 11, 16, 32, 58, 75, 80, 96 and 122. Their page numbers encode the rank and each has bit 2 clear. The masks fill the low bits required by the selected child while retaining the page. The final FMA selects one of the two remaining rows. The generic mask finder derives candidate OR and AND masks from all reachable input/output pairs and checks each equation over the entire domain. In the physical producer we also prove that the old low-digit producer ORs with −2 on every lane on both ABIs and that the rewritten producer has a single consumer. Those facts allow us to normalize the digit with AND 1 at its existing issue.

Each D5 record carries three live words at a four-word stride. Sixteen eight-word stores cover all 32 records. Six more stores cover the eight reused D3/D14 records. All written words lie in disposable index storage on both ABIs. The last load window can read padding beyond that region. We audit the whole eight-word window, including padding. The latest parent store occurs at tick 54 before the first read at 55 in the source. The last child store occurs at 100 before the first read at 102. Pairing the stores saves 64 literal loads and 66 stores relative to the same tagged layout with unpaired staging.

| Full program | Cycles | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Previous packed canonical, reallocated | 893 | 10,631 | 5,279 | 1,663 | 841 | 174 |
| Signed parent with explicit block recovery, reallocated | 893 | 10,633 | 5,273 | 1,665 | 857 | 176 |
| Tagged and paired, source replay | 1,080 | 10,514 | 5,241 | 1,684 | 857 | 118 |
| Same instructions, previous scheduling pipeline | 897 | 10,514 | 5,241 | 1,684 | 857 | 118 |
| Same greedy seed builder and reallocation, original priority | 895 | 10,514 | 5,241 | 1,684 | 857 | 118 |
| Same instructions, setup prioritized by first use and reallocated | **886** | 10,514 | 5,241 | 1,684 | 857 | 118 |

The last two rows use the same greedy seed builder and reallocator. Changing the setup priority alone improves the schedule by nine cycles. The older 897 pipeline also used a different seed builder. Moving only constant setup operations in the initial priority order lets the list scheduler and scratch allocator find 886. The resulting allocation peaks at 1,140 live words and checks 145,237 reaching reads. Both ABIs replay correctly at 886 for four seeds each, preserving the header and producing all 256 expected values. The program uses 511 Tree words as temporary storage under the graded Values contract. All nine vendored submission tests pass.

## What 860 would require

The tagged program issues 52,442 arithmetic lanes. An 860-cycle schedule has 51,600. Even with free reassignment between scalar and vector arithmetic, this operation count requires at least 875 cycles. Retaining the encodings, 10,507 scalar ALUs cannot issue before tick 2. Twelve scalar slots per tick give a lower bound of 878 with scratch reuse edges removed. With the final 886 tape's **physical scratch binding** and memory dependencies fixed, one-worker CP-SAT reported incumbent 886 and bound 884. It received a budget of 2 deterministic units and consumed 3.06694. The first recorded incumbent was 886. The final tape matches the supplied hint. An independent issue-window certificate reproduces the 884 bound. At a horizon of 883, ticks 171 through 873 must issue 8,437 scalar operations in 8,436 slots. A later [shared-predecessor certificate](https://github.com/jmalicki/anthropic-perf-eval/pull/811) raises the fixed bound to 885. Its [CP-SAT integration](https://github.com/jmalicki/anthropic-perf-eval/pull/813) reproduces 886 / 885 on this graph. None of these bounds applies to all equivalent programs. [Machine-readable evidence](signed-parent-receipt.json)

The source operation census finds 256 address lanes in R3, 512 in R5, 448 in R7 and 256 in R14. The corresponding counts in the 861 reference are 256, 256, zero and 224. R5 and R7 account for 704 of the remaining 736 extra address lanes. A promising transformation would change which intermediate a lookup returns or retains so the following round can consume it directly. Such a transformation must price the additional setup, FLOW operations, live scratch and memory dependencies. The full tagged builder is a research producer. Normal compiler integration requires discovering these alternatives from SSA and retaining the original choice.

Reduced CP-SAT controls show why selection matters. With the parent ready all three arms prove 14 cycles. When the parent must also be built, the forced mask needs 19 and both original and open prove 18. Changing a reachable tag bit makes both bitwise alternatives ineligible. [Control definitions and replay scope](mask-controls/README.md)

## Reproduction

Use the project Python containing OR-Tools. Set `migrate` to the D3/D5 study directory in the checkout at `fa6424c3` and `retimer` to the root of the checkout at `a57a8662`. Start from this study's repository root. Use the repository solver slot for the CP-SAT command.

```sh
study="$PWD/docs/research/graded-tree-d7"
out=$(mktemp -d)
PYTHONPATH=. python "$study/canonical_layout.py" "$migrate" --out "$out/source.json" --audit "$out/audit.json" --strip-unused --packed-stage --paired-stage --paired-parent-stage --tagged-parent --full-bias-groups 8
PYTHONPATH=. python "$study/verify_canonical_layout.py" "$out/audit.json" "$out/source.json" --tagged-parent
(cd "$retimer" && PYTHONPATH=.:docs/research/vectorize-scalar-users python "$study/first_use_retime.py" "$out/source.json" "$out/original-priority.json" --priority original)
(cd "$retimer" && PYTHONPATH=.:docs/research/vectorize-scalar-users python "$study/first_use_retime.py" "$out/source.json" "$out/886.json")
PYTHONPATH=. python "$study/pure_replay.py" "$out/886.json"
PYTHONPATH=. python "$study/pure_replay.py" "$out/886.json" --grader
(cd "$retimer" && PYTHONPATH=.:docs/research/vectorize-scalar-users python "$study/fixed_window.py" "$out/886.json" "$out/fixed-window.json")
(cd "$retimer" && PYTHONPATH=. python docs/research/vectorize-scalar-users/full.py "$out/886.json" "$out/fixedcp" --arms original --budget 2)
```
