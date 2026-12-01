# Protected writes in the mixed 861/895 cut

The best exterior union in the [whole-tape ownership study](whole-tape-exterior-ownership.md) adds **44 protected write events at 12 distinct addresses** through 16 STORE issues on each of the nine sampled paths. They are the second-child routing for two late R15 groups. Rebasing these effects to disposable Indices can remove every marginal protected write with **five ALU issues and one FLOW issue**, keeping LOAD and STORE counts fixed. The concrete repair adds one bundle to the public donor and has no timing result for the mixed cut. The already-priced D5–D9 stores still need their own frame repair.

## Exact observed obligations

The audit verifies receipt membership digests for both native arms and rejoins word-level donor versions with their actual load readers. All nine ownership seeds agree on the following late effects.

| Per path | Count |
|---|---:|
| Scalar / vector STORE issues | 12 / 4 |
| Written word versions / distinct addresses | 44 / 12 |
| Written versions actually read / unread | 16 / 28 |
| Final surviving versions in the donor | 12 |
| VLOAD issues reading the case versions | 2 |
| Readers in the paid deep set | 0 |
| Distinct destinations also written by paid deep | 6 |

Both reloads read `[0,8)` at executed ticks 789 and 827. Each observes eight distinct writers from its preceding case chain, including one lane from each of the two preceding VSTOREs. No other original donor read observes these writes on the nine paths. Four unread padding versions survive at addresses 8–11. The six shared addresses are `[6,12)`. Deep's last protected STORE is tick 116, long before the first marginal write at tick 773. The two epochs share locations without sharing the reaching versions consumed at the late reloads.

The paid deep set has 64–66 protected STORE issues, 498–514 protected write events and 496–512 distinct protected destinations. Adding the late writes increases the distinct count by only six, to 502–518. Every affected original word is physically read by some selected load before its clobber, based on reaching versions in all nine traces. Raw availability at that read does not establish that the original can be kept live to restoration.

## Lowerings and budgets

| Late lowering | Incremental ALU | LOAD | STORE | FLOW | Extra donor cycles |
|---|---:|---:|---:|---:|---:|
| Six literal relocation addresses | 0 | +6 | 0 | 0 | +3 |
| One literal plus five offset additions | +5 | +1 | 0 | 0 | +2 |
| Immediate base plus five offset additions | +5 | 0 | 0 | +1 | +1 |
| Scalar forwarding plus two vector identities, abstract | +32 pooled | −2 | −16 | 0 | Unscheduled |

The three emitted relocations leave the source registers, issue indices, original branch targets and memory payloads intact. They change 1,024 static STORE alternatives and 65 static VLOAD forms. Six previously dead scratch addresses hold the six adjusted address registers, including the shared load base. The immediate variant computes the base at the original dispatch, moves its indirect transfer to the first empty fallthrough PC and coissues the five ALUs there. All three variants run against the frozen seven-word simulator. Each passed 18 paired replays, using the nine public ownership inputs with both canonical and randomized disposable Indices. Every memory slot was checked for exact payload and address modulo the intended translation. The resulting Values match the frozen reference, and the original routing range is left at its pre-R15 contents.

The temporary range is logical Indices `[42,54)`, frozen absolute `[2096,2108)`. The audit observed no earlier donor reads or writes to this range on the nine paths. The full native arms access it in 22–35 issues on the nine paths, but every one of those observed issues belongs to the native deep or exterior exclusion. There are zero observed retained native touches on either layout. The tape patch edits the whole static late table and checks scratch disjointness over all its instructions. Reaching-version preservation and native exclusion are sampled. A mixed placement must still prove its logical ABI base, scratch assignments, late branch availability and memory leases against all retained instructions.

Dropping the 28 unread word versions does not eliminate an issued STORE by itself. Every scalar issue is live, and each of the four VSTOREs has one live lane. Narrowing those four slots to scalar stores preserves the issue count and shrinks the payload footprint to eight addresses, but needs the two extra lane-adjusted address forms. A pure scratch alternative uses eight temporary words, one scalar identity per read version, and one vector identity at each of the two original reload destinations. This changes issue totals as tabulated if the reload destinations must stay fixed. It needs an ALU/VALU placement and fresh temporary scratch across each route epoch.

Keeping the late addresses in place instead permits snapshot-and-restore of the pre-R15 frame. Two eight-word loads and two eight-word stores at starts 0 and 4 cover the 12 words. At least two stores are necessary to restore all twelve if none is covered by an existing restore. This is a snapshot of the **post-deep** memory version. A final original-tree restoration can cover the six shared addresses after the late reload instead, in which case the marginal six words can fit in one overlapping restore vector if it has the correct payload for the shared lanes. Restoring all protected words in place takes **62–64** width-eight issues for deep alone and **63–65** for the full union, conditional on keeping every observed destination potentially clobbered and adding explicit stores to restore it. The checker greedily covers the address set with eight-word intervals and grants compatible data in every written lane. It excludes the cost of preserving, rematerializing or assembling those values.

Simply moving the paid-deep and late stores into the 512 disposable Indices/Values words at their traced issue times also fails. For each loaded memory word the lower bound keeps its version live from the end of its writer until the start of its last reader, including the selected full-width physical read lanes and original Values inputs. It counts existing disposable versions too. The observed minimum capacity at the busiest pre-bundle instant is **827–844 words**, even allowing arbitrary single-word placement without alignment constraints. A different calendar, dead-lane elimination, scratch forwarding or an alternate representation can change this bound.

With the audited shallow LOAD sharing, the immediate-base option takes the sampled arithmetic shortfalls to **172/162** for the seven/eight-word arms. It leaves **two LOADs** and **17 FLOW issues** of count slack. These margins cover the marginal late relocation alone, with the paid-deep frame, kernel placement and any general input-independent lowering open.

## Reproduce

```sh
python -m scripts.research.cut_frame_effects "$PUBLIC/861.kernel.json" \
    "$OUT/whole-tape-stage1-nine.json.gz" \
    --woven "$OUT/woven-native.kernel.json" > "$OUT/cut-frame-effects.json"
python -m pytest -q tests/test_cut_frame_effects.py tests/test_whole_tape_ownership.py
```

The JSON records the native observer identities, protected address sets, memory live-word peak and each paired replay. The executable patch is constructed in memory and does not write a donor tape.

The same command with `--all-six` joins the six-section ownership trial that also replaces terminal D10 and final Values publication. It reproduces the 44 marginal protected write events at 12 distinct addresses, two reloads, discounted address setup and zero observed retained-window touches on both arms across the same nine paths. The later whole-path resource totals are separate from this four-section budget table.
