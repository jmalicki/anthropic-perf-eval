# Original-word retention for the all-six deep cut

Across the nine signed all-six ownership paths, D5–D9 clobbers **496–512**
protected words. One is fixed header word 6. The other **495–511** all have
an exact original-word LOAD with its full observed ancestry already charged
to the cut. The nine destination sets match the independently emitted
all-six frame receipt.

The addresses form disjoint eight-word groups at bases congruent to 6.
Every group above `[6,14)` has an already-charged VLOAD of the eight raw
originals at the identical address. That gives **61–63 direct restore
cohorts** plus one mixed group. The literal store floor is **62–64 VSTOREs**.
The raw cohorts can avoid per-word decode if the allocator keeps each
cohort together until its store. The first eight-word group needs separate
assembly. The retained address operands also consume scratch or need
rematerialization.

## Signed-calendar pressure

The analysis follows exact reaching scratch definitions at observed donor
issue times. A backup consumes additional scratch from the end of its
carrier's last naturally live use until the restore reads it. A naturally
live copy already belongs to the baseline. Each carrier is a certified
entry word, either raw or XOR-masked by a known constant. Its executing
issue and ancestry are matched to the selected ownership receipt. Scratch
is priced in individual words, with unrestricted placement.

| Restore release and carrier choices | Additional backup peak | Overflow with all donor scratch pinned | Ideal added width-eight data LOADs in that control |
|---|---:|---:|---:|
| All selected physical read lanes, raw entry LOADs | 491–507 | 360–387 | 45–49 |
| All selected physical read lanes, any paid carrier | 460–476 | 329–360 | 42–45 |
| Observed demanded lanes, any paid carrier | 262–286 | 99–116 | 13–15 |
| Certified full-donor memory releases, any paid carrier | 464–480 | 356–373 | 45–47 |

Each full-donor overflow peaks at entry to counted epoch 269. The LOAD
column grants a hypothetical width-eight acquisition that can remove eight
entire scratch intervals across this cut. Actual loads also need valid
memory copies, ready pointers, and issue slots. The measured table uses
each word's individually shortest interval. It prices that source policy
with the indicated release rule. Changing the memory calendar or the
scratch carried by other work can change the result. The selected
physical and demanded screens price the deep destinations after taking
the separate late routing relocation as a precondition. They still
charge the original late readers in their release times.

Counting only scratch versions observed by the selected donor issues
removes the overflow on all nine paths. With all selected physical reads,
the projected scratch calendar has **32–57 words** of uniform additional
headroom after raw retention and **62–88** after choosing paid carriers. The selected-only projection
omits the simultaneous scratch needs of the retained native exterior,
the frame restore assembly, and physical placement. The full-donor
control keeps the actual public donor background. It rules out the
measured full-background interval plan at the all-six 20-plus LOAD count
allowance of 23–26 slots. The measured range stays **42–45** even when
the three proved restore groups are granted for free in that physical
release control. The scratch calendar of a placed mixed kernel remains
a separate requirement.

## CP-SAT placement and the Stage 1 envelope

The interval model can choose an already-paid raw LOAD or a surviving
paid raw or XOR carrier, then place the restore at or after its physical
release. It also offers an idealized memory offload that removes one word
interval. The objective minimizes offloaded words, with eight such words
per ideal data LOAD. The solver enforces the selected donor's STORE
occupancy and the 1,536-word aggregate scratch limit. Payload packing
and address materialization are separate in this first model.

On seed 1 the solver places all **504 protected words** in **63 VSTOREs**
at epochs **192–827** in the selected-only model. It needs zero ideal
added data LOADs. Its peak carry is **475 words**. This capacity and timing witness grants arbitrary word packing. Physical
register assignment and execution of a mixed image remain open.

A second model keeps same-VLOAD cohorts whole as source groups, budgets
one mixed eight-lane gather and counts scalar address lifetimes. It can
choose to rematerialize a destination through a FLOW slot. Seed 1 is
infeasible when all original address operands must be held in the modeled
word lifetimes. All nine exploratory solves allowing up to 16 pointer rematerializations
returned `UNKNOWN` within their per-path budget. The known 24-word frozen7 provider remains
a concrete restore for three of these groups at +24 ALU, +3 LOAD and
+3 STORE. It has its own verified decode and allocation.

Stage 1 can price a candidate with the exact STORE floor and a separate
scratch lease over the signed capture-to-restore intervals. It can price
explicit address and gather alternatives in addition to data LOADs.
An evidenced candidate keeps the raw cohorts together and trades late
address arithmetic for long-lived address registers. Its prerequisites
are a scratch allocator that preserves the eight-word groups, a pointer
and first-group gather schedule at remaining engine capacity, a
path-invariant lowering for the differing group sets, and exact retained
native observer bounds on each ABI. The current records supply
per-path source identities and late release constraints. The mixed
schedule and strong-frame replay remain open.

## Reproduce

Run on the pinned public capture and existing receipts. The script emits
a JSON receipt of intervals and issue choices.

```sh
python -m scripts.research.deep_cut_retention "$PUBLIC/861.kernel.json" \
  "$OUT/whole-tape-stage1-nine.json.gz" \
  --frame-receipt "$TMPDIR/cut-frame-effects-six.json"

python -m scripts.research.deep_cut_retention "$PUBLIC/861.kernel.json" \
  "$OUT/whole-tape-stage1-nine.json.gz" --seed 1 --cp --cohorts --pointer-remats 0

python -m scripts.research.deep_cut_retention "$PUBLIC/861.kernel.json" \
  "$OUT/whole-tape-stage1-nine.json.gz" --cp --cohorts --pointer-remats 16
```
