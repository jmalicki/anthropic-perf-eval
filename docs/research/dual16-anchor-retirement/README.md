# What retires with the entire R7 anchor bank?

Giving the ten-group 889 program its 32 exact R7 pointer vectors for free leaves **51,709 arithmetic lanes** after the old scalar bank and its private helpers disappear. That is **109 lanes above 860 capacity**. An independent cleanup of the source itself saves 17 arithmetic lanes. Combining both gives **51,692 lanes**, still 92 too many before paying for any replacement producer. All original high and low predicate producers are retained.

| Endpoint on the same physical calendar | ALU + 8 × VALU | Excess over 51,600 |
| --- | ---: | ---: |
| Ten-group source | 52,054 | 454 |
| Existing source cleanup, real executable | 52,037 | 437 |
| Exact free R7 pointer, private loads removed and every original store held | 51,734 | 134 |
| Also retire the R7-specific store and helper work | 51,709 | 109 |
| Also take the independent source cleanup | 51,692 | 92 |

The pointer grant replaces the final R7 FMA's eight outputs at each group's original date. Each group still executes the computations producing its two input predicates, including wordwise outputs of 197 physical predicate-producing slots. Its existing D7 gather and exact downstream R9/R10 observers remain live. The conditional endpoints use an external value oracle and have no scored makespan.

## Whole-array retirement

On both header layouts, the native abstract interpreter provides finite address sets for every source memory instruction with unconstrained tree and Values payloads and initially zero Indices. The analysis computes the stores that may last have written each word. A read observes the pre-bundle memory. When a new store might miss a word, both the older and newer versions remain possible. All 58 bank VLOADs are among the 60 private LOAD instructions already granted by the fixed-store control.

* Holding every physical word of every remaining load as an observer blocks 11 of the 464 scalar supplier stores and allows 453 to retire. The blocked accesses read VLOAD padding. Protecting only actually demanded scratch words allows all 464 suppliers to retire.
* Following the retained scratch and memory words removes another three whole VSTOREs and leaves 58 newly unobserved words in surviving VSTOREs. Requiring restoration only for protected words that surviving stores may touch releases six more entire restores. Together these are **473 R7-specific STORE slots**. The retained program writes 48 fewer protected words. Existing snapshots or address definitions used elsewhere stay charged.
* The extra helper credit over fixed stores is **nine scalar additions, one vector addition and one broadcast**, or 25 arithmetic lanes. Thirteen FLOW slots and one additional LOAD also retire. No retained arithmetic instruction acquires another unused lane from this R7 replacement. All final Indices and Values words are preserved along with the full protected frame.
* The scalar stores trace back to 64 distinct D5 pointer fields. Their 64 defining scratch-lane versions are exactly the same 64 versions used as the physical addresses of the still-needed D7 staging VSTOREs. That is 63 scalar additions and one load. Removing the R7 anchor bank leaves all 64 of those producers live.

The final protected-memory requirement is computed to a fixed point. The first backward walk roots all potentially reaching writes to the complete Indices and Values regions plus the real predicates. For every retained STORE, including its otherwise unobserved lanes, the next pass enforces original final values for its possible protected footprint. The source closes with 256 protected word-lane roots; the conditional cut closes with 208. With no surviving write, the protected word retains its entry value. The reported credits describe this instruction graph and its specific oracle boundary.

## Whole-machine checks

The [original ten-group source](../dual16-anchor-supply/README.md) has one scalar arithmetic and two vector arithmetic instructions already dead under this word-level analysis. The [cleaned 889-cycle tape](cleaned-889.json.gz) is executable on the unchanged Machines, uses 52,037 arithmetic lanes and also frees nine FLOW slots and one LOAD. The static protected-frame check passes for both ABIs. It preserves complete source memory and reference Values on seeds 1, 67, 123 and 9241 under both layouts.

For the conditional replay, each original execution records its 32 R7 output vectors. A separate execution of the sliced tape receives these values after each corresponding source bundle. All eight executions match the original memory image word for word, including the 256 Indices. Building a separate reaching-writer graph solely from those eight observed traces yields the same surviving whole-slot sets as the all-input analysis in this study. The all-input claim uses the abstract address-set and liveness checks.

The [receipt](receipt.json) records the individual private arithmetic helpers, the nine additional VSTOREs, source-cleanup slots, exact instruction digests, both frame iteration histories and the sampled control. No retiming is used.

```sh
PYTHONPATH=. python docs/research/dual16-anchor-retirement/measure.py
```
