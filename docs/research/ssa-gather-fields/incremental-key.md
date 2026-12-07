# Incremental keys for packed dispatch

The [packed lookup audit](packed-lookup.md) proves 64 ordinary-source lookup
candidates. The [physical placement study](packed-placement.md) finds that 60
cannot use their three original key vectors at one fixed cut. This study asks
whether a partial mixed-radix key can survive instead. It uses the same pinned
ordinary SSA and 883-bundle kernel and the same two-ABI candidate discovery.
The source SHA-256 is
`84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b`; the
kernel SHA-256 is
`d282b6b6b705427dfad2ebf1f29a06e04421fc46de2663552d84b884ebb41213`.
The [receipt](incremental-key-receipt.json) contains each group's source
observations and scratch witnesses. Round labels and issue ticks describe this
source only; none is a compiler matching or timing rule.

For bits `b0,b1,b2`, an equivalent rolling form is
`p = 2*b0+b1`, then `key = 2*p+b2`. The matcher screens original scratch
versions lane by lane: the first two source vectors must coexist before the
last bit, and the last bit must be available before the first original output
use. An existing SSA expression may be reused only if the supported lane-wise
truth-table grammar gives exactly `2*b0+b1` for all four Boolean inputs, and
its physical result is still live when the last bit is read. The grammar is
conservative: an empty result does not exclude an equivalent unsupported
expression.

| Source-calendar screen | Groups |
| --- | ---: |
| Eligible packed lookups | 64 |
| No original three-key cut | 60 |
| First two bits coexist before the last bit | 64 |
| Existing supported exact partial still live at last bit | 2 |
| New eight-word rolling buffer with live source vector-two, ignoring issue slots | 57 |
| Of the original 60 no-cut groups, such a buffer | 55 |
| Both new FMA issues have free VALU slots with source instructions retained | 0 |

The two existing partials are R3 groups 0 and 1: source ops 1664 and 1667 are
VSELECT expressions with the required Boolean truth table, already live at the
last-bit read. They are among the 60 without a three-key cut. Their reuse would
avoid one new vector FMA. In these two cases the final key also already exists: source operations 2148 and 2150 produce the exact full key, and all eight physical lanes remain live at the dispatch cut. The buffer screen reserves an eight-word
contiguous lifetime from prefix write to prospective dispatch cut, including
the added reads of the first two bits, the last bit and a proven existing
vector-two. It preserves all original source scratch reads and writes. It does
not allocate the record table, case outputs or the rest of the dispatch
fragment. It therefore establishes only this partial-key scratch prerequisite,
not 57 legal transformations.

For an optimistic source-calendar sensitivity, the checker also removes the
eight old loads and child selects conceptually, and credits an address-cover
slot only if every physical reader of each of its written words is inside that
cover or the removed set. Thirty covers pass this exclusivity screen; thirty
last-bit windows gain a VALU slot, and one first-bit-pair window has a slot.
No group has both ordered slots. This conditional accounting is not a proof
that the loads, selects or whole cover can be retired in a correct compiled
program. Retiming, ALU-lane lowering, altered scratch assignment or a different
key representation can change all of these counts. No schedule is ruled out
beyond the stated fixed-calendar screen.

## Distributing the pair target

For two three-bit keys `a=4a0+2a1+a2` and `b=4b0+2b1+b2`, and a relocated
case base `B`, the machine's 32-bit arithmetic gives

```text
B + 8*a + b
= B + 16*(2*a0+a1) + 2*(2*b0+b1) + 8*a2 + b2   (mod 2^32).
```

Thus the partial vector can feed a pair-specific prefix before either last
bit arrives; the last contribution is `8*a2+b2`. Tests enumerate all 64 bit
combinations at multiple bases including wraparound, and reject non-Boolean
inputs. The algebra holds for any 32-bit `B` by expansion.

The following counts cover only key and target formation for four lane pairs;
case copies, jumps, record acquisition and all setup remain separate. The
source [fragment](../../../scripts/research/native_dispatch_pair.py) issues
two vector FMAs, eight scalar masks, twelve doublings and eight additions.
The alternate scalar-shift rows assume the relevant shift constants and case
bases are already resident, and the existing-prefix row assumes that exact
value is already live.

| Key/target form | VALU | ALU | Pooled lanes |
| --- | ---: | ---: | ---: |
| Emitted fragment | 2 | 28 | 44 |
| Boolean keys, direct scalar shift by three | 2 | 12 | 28 |
| Distributed prefix, newly formed vector partial | 1 | 28 | 36 |
| Distributed prefix, already-live partial | 0 | 28 | 28 |

The distributed prefix uses four scalar issues per pair for its early prefix
(two shifts and two additions) and three for its late contribution (one shift
and two additions). It needs scalar shift values 1, 3 and 4, four pair bases,
and an eight-word vector-two at the relevant issues. These values must be
proved available or their actual producer issues and lifetimes charged; the
rows do not grant them for free in a full compiler model. In particular,
comparison only with the unoptimized emitted fragment would overstate the
advantage: the Boolean/shift baseline is cheaper in pooled arithmetic than a
new distributed prefix under the same resident-input assumption. The existing
partial ties it in pooled lanes but changes the engine mix. Four pair-prefix
words and the contiguous partial/result vector also need valid live ranges.

This is a source-bound eligibility and cost audit, not a native SSA rewrite. A next compiler change would
need to form or reuse a typed partial at its actual source definitions, prove
Boolean/overflow semantics and all retained readers, allocate the prefix and
case-target words, and re-schedule the complete dispatch with every setup,
memory dependency and original alternative intact.

## Borrowing a complete existing key

The two supported partials both already feed a full-key vector in this source. The [physical replay receipt](borrowed-key-replay.json) records the matched fixed-calendar runs.
Their exact eight-word physical versions survive at their respective dispatch
cuts. An offline splice borrows those values unchanged and pays for the header
read, three record VLOADs, masking, target arithmetic and all four dispatch
families. For each site the source 883-cycle calendar becomes 899 cycles;
both ABIs passed whole-memory and reference replay for five seeds. This is a
physical fixed-calendar experiment, not a native compiler transform.

A fixed-exterior retiming graph covering source ticks [32,65) has a feasible
33-tick original calendar and a 39-tick lower bound for either borrowed-key
variant. For the first site, one-worker seed-zero CP-SAT at two deterministic
units proved original 33 and open 33 (choosing original); the forced dispatch
found 42 with bound 39. All three resulting tapes replayed on both ABIs for four
seeds, with total cycles 883, 892 and 883 respectively. This compares exact
physical issue identities under the graph's conservative scratch and memory
dependencies; it is not an unrestricted compiler optimum. For the second site, original and open again proved 33; forced found 46 with bound 39. Its emitted physical tape replays at 896 cycles on both ABIs, matching the model. One otherwise idle tick is explicitly filled by a self-preserving FLOW add-immediate, adding one FLOW issue. The archived regional receipts for [site 0](borrowed-key-regional-0.jsonl) and [site 1](borrowed-key-regional-1.jsonl) contain every solver result and physical replay.

## Reproduce

The study is based on [placement commit `4f8b795c`](https://github.com/jmalicki/anthropic-perf-eval/commit/4f8b795c2ba99a57d354b1a3216e041e17aa53f0).
With the two matching original archive paths set as `SSA` and `KERNEL`, the
following recomputes the receipt byte for byte without running a solver:

```sh
PYTHONPATH=.:docs/research/ssa-gather-fields python docs/research/ssa-gather-fields/incremental_key.py \
  "$SSA" "$KERNEL" --verify-receipt docs/research/ssa-gather-fields/incremental-key-receipt.json
PYTHONPATH=.:docs/research/ssa-gather-fields python docs/research/ssa-gather-fields/borrowed_key_emit.py \
  "$SSA" "$KERNEL" --out NEW_RECEIPT.json --tape-directory NEW_TAPE_DIR
python -m pytest -q tests/test_incremental_dispatch_key.py
```

The regional adapter depends on the source-bound boundary study from [#743](https://github.com/jmalicki/anthropic-perf-eval/pull/743), specifically commit `487b856b`; it pins the helper source, input kernel, generated tapes and replay receipt by SHA-256. With that checkout at `STUDY`, the preceding emission command's `NEW_TAPE_DIR`, and a shared S solver lease, reproduce each 2-deterministic-unit control with:

```sh
PYTHONDONTWRITEBYTECODE=1 python docs/research/ssa-gather-fields/borrowed_key_regional.py \
  --study-root "$STUDY" --kernel "$KERNEL" --trial NEW_TAPE_DIR/offer-00.json \
  --receipt docs/research/ssa-gather-fields/borrowed-key-replay.json --site 0 --solve
# Repeat with offer-01.json and --site 1.
```

Omit `--solve` for a solver-free source, boundary and incumbent-calendar check. The adapter uses the same original [32,65) boundary for both sites; all source, scratch and conservative memory crossing dependencies remain in the graph. The pinned boundary-study checkout supplies the two-ABI original address proof.
