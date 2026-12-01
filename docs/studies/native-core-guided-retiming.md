# Bounded 894-cycle retiming of the scratch-rehomed native arms

Both scratch-rehomed 895-cycle arms fail the 894-cycle target when each issue stays
at its source tick or advances one tick. Over ticks `[27,883)`, their propagated
windows confine 10,275 ALU issues to 10,272 slots. The test uses the original
packed instructions and covers each whole tape, including the entry and final
stores. The overload also follows from scratch dependencies alone.

The retimer uses the existing physical graph lifter. Scratch dependencies apply
to individual words, including the lanes of packed instructions. A read binds
to its latest preceding write, WAR allows same-bundle reads before the write,
and WAW requires distinct ticks. Symbolic alias edges preserve memory ordering
under the selected header. The emitter retains source order for stores sharing
a new tick. Together these constraints preserve the source's reads, writes and
final memory frame under the lifted layout assumptions. The search keeps the
source encodings and scratch addresses. It uses the machine's per-engine slot
limits at every tick in the full model.

Each assumed bound controls one side of a group's issue window. A group is a
strongly connected component of zero-lag dependencies, whose members must
co-issue. The initial windows permit one tick earlier and zero later. The hard
envelope permits two earlier and one later. After an infeasibility proof, only
the sides named by the returned core widen by one tick. Every round logs the
active bound counts, model size and the source tick, members and old and new
bound of each core entry.

The focused run first replaces per-tick capacity with necessary aggregate
capacity over `[27,883)`. It retains the whole dependency graph, so an
infeasible core in this relaxation also excludes the same bounds in the full
model. On both layouts, the focused core released earlier limits at source
tick 28 and three later limits at tick 882. Compulsory ALU demand fell to
10,263, clearing this interval. Full per-tick capacity still excluded 894
after that release. With only the focused core assumed, both aggregate models
were infeasible. Deleting any single bound from either core admitted a solution
to its aggregate model, establishing inclusion minimality for that model.

| Solve | Seven-word header | Eight-word header |
| --- | --- | --- |
| Aggregate cut | INFEASIBLE, 12 bounds in core | INFEASIBLE, 13 bounds in core |
| Full capacity after cut release | INFEASIBLE, 8,009 bounds in core | INFEASIBLE, 7,521 bounds in core |
| Full capacity after second release | UNKNOWN at 30 s | UNKNOWN at 30 s |
| Same second release as hard domains | INFEASIBLE in 3.4 s | INFEASIBLE in 12.5 s |

The full assumption models had 96,924 variables and 224,140 constraints for
header 7 and 97,002 variables and 224,494 constraints for header 8. The last
solve rebuilt exactly the widened windows as hard domains, shrinking the
models to 33,375 and 33,452 variables respectively. It was a separate
feasibility solve with eight workers. The infeasibility results apply to the
tested window profiles. A 894-cycle schedule elsewhere in the hard envelope,
with larger shifts or with different encodings remains open.

The emitted 895-cycle controls matched the reference values and preserved
every word outside the index and value arrays on both layouts for seeds 123
and 9241. The seven-word control also passed the strict frozen correctness and
speed suite. No 894-cycle program was emitted.

## Reproduce

The normalized instruction digests are
`70f0c036f7d12f4c66b97d8f29a75f38451326192a474fcdef835f7bf1e5a40f` for the
[#213 rehomed seven-word arm](native-scratch-reuse-distance.md) and
`1cabd5707bf25442f2f1493cfa11677bac712c23c6ce98f9dc53eb0f9bd1112f` for the
rehomed eight-word arm.

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.research.dual_header_deep --out artifacts/retiming-arms
for header in 7 8; do
  root=artifacts/retiming-arms
  uv run python -m scripts.research.scratch_reuse_distance \
    "$root/$header.kernel.json" --out "$root/$header.rehomed.json"
  uv run python -m scripts.research.core_guided_retiming "$root/$header.rehomed.json" \
    --header-words "$header" --horizon 894 --initial 1 0 --caps 2 1 \
    --capacity-cut 27 883 --focus-cut --retry-workers 8 --seconds 30 \
    --report "$root/$header.894-report.json" --out "$root/$header.894.kernel.json"
done
```

Add `--check-cut-core` to reproduce the single-bound deletion checks, each
under the same solve limit. An exit status of 1 means the run emitted no
schedule. The JSON distinguishes a proof from a timeout. For the 895 control, replace the horizon and windows
with `--horizon 895 --initial 0 0 --caps 0 0`, omit the cut options and use
separate output paths.
