# A generic Boolean affine join suggested by the 861

The [861 packet trace](../studies/packet-fma-recurrence.md) follows actual
node operands and their load addresses: at depth 5 its reference address is
`P3 - (24 - 8*b3)*(1+b4)`, one FMA after selecting a factor. The traced
895 compiler tape uses two FMAs per item there. The two programs' packet
representations and frame contracts differ, so this correspondence does not
establish an interchangeable physical layout or an additive cycle saving.

A layout-preserving **SSA** opportunity is visible in the compiler's own
address graph:

```text
  bias = select(early, c1, c0)
  tmp  = m*a + bias
  out  = tmp + w*late
```

For a 0/1 `late`, all operations wrapping modulo 2^32, it equals

```text
  shifted = select(early, c1+w, c0+w)
  joined  = select(late, shifted, bias)
  out     = m*a + joined
```

The early predicate need only obey the original select's nonzero semantics.
The bit-vector checker in [affine_bit_join_audit.py](affine_bit_join_audit.py)
proves the identity for arbitrary 32-bit operands and gives a counterexample
when `late` is not Boolean: with `late=2`, `early=0`, `m*a=0`, `c0=5`,
`c1=9` and `w=3`, the old result is 11 and the proposed result is 8.

With both shifted vectors already available, the proposed recipe retains the
original bias select, deletes one vector FMA and adds two vector selects.
Recomputing the shifted vectors, shared users of `tmp`, auxiliary aliases,
trapping/observable producer chains, and lifetime or allocation constraints
can remove the benefit or make a rewrite illegal. An opt-in native whole-kernel
choice now offers this recipe only when its conservative checks succeed. The
original two-FMA implementation remains an explicit solver alternative.

The matcher checks typed Boolean `late`, private intermediate dataflow,
existing live shifted vectors, zero-register integrity, metadata and non-value
ordering dependencies. It refuses a weight ancestry that carries a potential
fault or ordering requirement: the alternate no longer reads that weight, even
when another consumer keeps the producer alive. The expanded alternatives are
checked against the scheduler's actual effect roots; newly optional memory,
fault-capable, live-out, ordered, or metadata-sensitive operations are refused.
Because the current alternative model cannot shift optional operations to ALU,
the matcher also refuses an offer that would make an original shiftable vector
producer optional when VALU shifting is enabled. These conservative checks do
not establish any speedup. To avoid unproved conditional ancestry interactions,
the offer currently refuses to coexist with other alternative groups. The
compiler keeps the option off by default.

## Real compiler graphs

The read-only prototype scans full exported SSA rather than a synthetic graph.
It identifies select → FMA → FMA structure, proves the late operand is an
AND with a known one, and uses a conservative affine value-numbering screen
to find earlier vector values equal to the two shifted arms. It counts explicit
SSA readers only. Hidden uses, alternative encodings, fault retention and
future scratch placement still require the compiler's native graph and surgery
checks before any match may be rewritten.

| Compiler input | SSA ops | Structural chains | Late AND-one | Both shifted vectors and private explicit reads |
|---|---:|---:|---:|---:|
| h10/b256/r16, graded 884 plan | 12,030 | 88 | 88 | 24 |
| h10/b256/r9, first 9 plan rounds | 7,138 | 56 | 56 | 24 |

All 24 conservative palette matches in each build are round-5 sites; the
full graph's other chains are 32 in round 7 and 32 in round 9. On the full
graph one example is select SSA 4031 → FMA 4032 → FMA 4033. The existing
shifted vector candidates are v8017 and v8015. These are **screened
opportunities**, not 24 proven legal rewrites or 24 measured savings.

The related [881 physical-tape study](joint-packet-bias.md) has an independent
matcher with 56 eligible groups and 32 missing palette cases; it produced one
strictly replayed 881-cycle placement. That study is a physical fixed-calendar
result. It neither installs this generic SSA choice nor measures the 24-site
proposal above. Reverse factoring of XOR around selection was also examined:
the compiler already provides the factored form before its `pack-xor` lowering,
and its alternative data packing changes the work and resource demand.

## Matched reduced compiler control

An independently generated h7/b64/r7 compiler build has seven admitted
alternatives. The comparison uses the same ordinary input, a 3-deterministic-
unit budget per arm, one worker, seed zero, VALU shifting disabled, original
constants fixed to LOAD and select choices fixed to VSELECT. The three offered
arms use identical expanded model bytes and differ only in the seven alternative
selectors; raw original is the compiler's model without the offer.

| Arm | Status | Incumbent / bound | Consumed deterministic units |
|---|---|---:|---:|
| Raw original | FEASIBLE | 134 / 117 | 3.000489 |
| Offered, all original | FEASIBLE | 134 / 116 | 3.000691 |
| Offered, open | FEASIBLE, 0/7 joins chosen | 134 / 116 | 3.000626 |
| Offered, all joins | UNKNOWN | — / 116 | 3.008810 |

All three incumbents were lowered and replayed at 134 cycles; symbolic SSA
dataflow and two seeds on each of the two supported headers passed. UNKNOWN
does not establish infeasibility. This run shows no improvement at its budget.

The raw and offered original models are not byte-identical: all 1,412 original
clock names match, but the offered marginal domains are wider, including a
makespan domain of [116,1433] versus [117,1412] for raw. A domain comparison
is not a global proof that the raw model equals the projection of the offered
model with its original implementations selected. The forced/open comparisons
above refer to the shared expanded model, not an asserted exact projection of
the raw solver model. The source-level alternative retains the original code;
its scheduling-model relationship needs separate checking.

The [source models, receipt and drivers](late-bit-affine-join/README.md)
record the exact reduced options, selector fixes, response vectors, and native
replay. They include commands for repeating the comparison under solver slot S.

For one checked 134-cycle original calendar, fixing all 1,412 shared SSA clocks
and asking for model completion succeeded in both directions: raw → offered
forced-original in 0.00000630 deterministic units and the reverse in
0.00000336, with zero branches. This checks that one calendar extends to both
models; it is not a universal two-way projection proof.

A separate constructive control fixed all seven alternatives and doubled the
baseline dates of 1,398 mandatory clocks. It found a complete 267-tick model
assignment in 0.000070783 deterministic units. Lowering and packing that
assignment produced a 149-cycle tape, which passed symbolic values-only proof
and replay on two seeds for both headers. The model horizon and packed physical
cycle count are distinct measures. This witness proves feasibility, not
optimality, and does not replace the matched forced-all UNKNOWN result above.

## Reproduction and provenance

Both graphs used the same previously built compiler extension, SHA-256
`ce01f3bc71b78f2e10349af7075910694eed60a5df88a5e4ad40341516fad109`,
against checkout `c6cbad607fc2d2a8bc2c55edb12885f3f6c64c48`. It contains
an export-only CP-SAT debugging hook; that hook was inactive for these greedy
builds. The h10/b256/r9 input truncates the 16-round plan and its round-indexed
options to nine; it is an independent compiler build, not an extracted slice.
The full and reduced outputs had uncompressed JSON SHA-256 respectively
`505d0b5ac3e409c0c376e227e5e7e729f112f87c8698e8fe21c5d951c948de2b` and
`5b7dae252b38dabbadd7f264832a1004f13e98b13d781d37ef9c251caad5eb89`.
The exporter streams gzip through a separate process to avoid a large temporary
uncompressed file. Greedy schedule ticks were 889 and 507 respectively;
they are context, not measurements of this candidate.

```sh
python docs/research/export_greedy_compact.py --repo /path/to/compiler --out /tmp/full.ssa.json.gz
python docs/research/export_greedy_compact.py --repo /path/to/compiler --rounds 9 --out /tmp/r9.ssa.json.gz
python docs/research/affine_bit_join_audit.py /tmp/full.ssa.json.gz
python docs/research/affine_bit_join_audit.py /tmp/r9.ssa.json.gz
```
