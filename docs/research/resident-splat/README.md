# A resident scalar beside seven reloaded copies

A contiguous select arm can combine one live scalar with seven words from a VLOAD. Place the scalar immediately before or after the eight-word load destination. The operand view includes the scalar and the seven neighboring cloned words. The eighth loaded word stays outside the view. Its address must be in bounds, and its scratch destination must be safe to clobber. The scalar and all seven required loaded words must retain their versions through the last consumer.

The [public 861 trace](https://github.com/jmalicki/anthropic-perf-eval/pull/780) observed 472 such arm uses from eight VLOADs. The immediate reaching writes were **31 scalar STOREs and 25 VSTOREs**, touching only 13 demanded Indices words. Those are distinct source sites in that trace. A reaching VSTORE or a shared write can supply several lanes or multiple uses, so the native experiment below claims savings only from the individually proved scalar STORE witnesses.

## Matched exact controls

Each CP-SAT run uses the machine's ordinary issue widths, the same budget of two deterministic units, one worker, seed zero and a makespan objective. The open arm keeps the stock broadcast and the resident-scalar branch as alternatives. Its guarded dependencies order the existing scalar load, seven complete STORE issues, the full VLOAD, VSELECT and the final observer. The resident form pays for seven new LOAD literals for the store addresses and the VLOAD itself. The first store address also supplies the VLOAD base. The operand and scratch intervals are fixed and disjoint except for their declared shared view.

| Fixture | Stock | Resident scalar | Open |
| --- | ---: | ---: | ---: |
| Cold | 5 optimal | 9 optimal | 5 optimal, stock |
| VALU pressure | 16 optimal | 15 optimal | 15 optimal, resident |

The pressure fixture has six observable 12-issue VALU chains. Two FMAs combine the chain results, and a final FMA consumes both results and the VSELECT result before the final VSTORE. At 15 ticks the six chains saturate all VALU slots before their FMA joins. The resident load can finish during those cycles. The stock broadcast would need one more VALU slot before its select. There is no extra VALU quota, and every chain's result affects the final stored words.

In cold, the stock form uses three LOADs, two VALUs, one STORE and one FLOW. The resident form uses 11 LOADs, one VALU, eight STOREs and one FLOW. The pressure fixture adds the same 74 observable VALU issues to both alternatives. Every incumbent passed ten complete physical replays, five input values on each ABI, including zero and `2³²−1`. A deliberately different eighth bank word stays intact and never enters the observable vector. The [earlier shifted-view control from #764](../shifted-view-splat/README.md) uses ALU-produced copies and a separate VSELECT; the current carrier uses the existing consumer directly.

## Full bank witness

The [#774](https://github.com/jmalicki/anthropic-perf-eval/pull/774) native witness has one eight-STORE reload in the restored Tree+7 bank. Keeping its original allocation, the version check finds no legal scratch placement for the nine-word range. Reallocating from the scratch version graph moves the existing scalar producer into the slot immediately before the VLOAD and redirects its scalar and vector readers. The allocated VLOAD starts at scratch 290 and the original scalar writes scratch 289. The VLOAD still accesses the full original bank width. The last memory word keeps its original restore, and the added scalar STORE for that word retires.

| Native program | Cycles | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Source before bank conversion | 889 | 10,518 | 5,192 | 1,720 | 860 | 621 |
| #774 full reload | 890 | 10,518 | 5,191 | 1,721 | 860 | 629 |
| Resident scalar and seven-clone reload | 890 | 10,518 | 5,191 | 1,721 | 860 | 628 |

The scratch verifier checks all 145,502 reaching reads after reallocation. Exact symbolic execution matches the complete #774 memory result and its written-word set on both headers. Static frame verification and eight full reference replays also pass. The original extra LOAD is still charged and exceeds the 860-tick LOAD budget by one. The separate external-R7 control grants the same 32 exact vectors as #774. Both bank reloads use a resident scalar and retire two scalar STOREs plus the now-unused shared FLOW address offset. This leaves 10,508 ALU, 5,146 VALU, 1,660 LOAD, 818 FLOW and 163 STORE issues, with 51,676 pooled arithmetic lanes on the existing calendar. The scratch proof checks 142,642 reaching reads, including the allocator's placement for all granted operands. Exact symbolic injection matches all 728 potentially written final words on each ABI, and static frame and eight complete injected replays pass. The control is still 76 pooled lanes above 860 before paying for any R7 producer.

The prototype legalizes an already-certified clone bank and leaves original broadcast selection open in the reduced model. Discovering shared bank producers and integrating guarded scratch placement into native SSA remain separate work.

## Reproduce

```sh
PYTHONPATH=. python docs/research/resident-splat/reduced.py --deterministic-time 2

bank_root=$(mktemp -d)
git fetch origin refs/heads/research/memory-broadcast-calendar
git worktree add --detach "$bank_root/source" 471c41645fa05a92db8aa95e22f674aeb7793794
(
  cd "$bank_root/source"
  PYTHONPATH=. python docs/research/memory-broadcast-calendar/verify.py --write-tapes "$bank_root/tapes"
)
PYTHONPATH=. python docs/research/resident-splat/full.py "$bank_root/source" "$bank_root/tapes"
```
