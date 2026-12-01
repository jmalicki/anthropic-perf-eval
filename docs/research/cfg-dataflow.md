# CFG-aware dataflow replay for branching kernels

`verification/cfg_dataflow.py` proves that a kernel with jumps computes its specification on
every path, for all inputs. It also proves that every indirect target is in the declared case
table, and gives the exact cycle count of every path. The worst case is a maximum proved over
all paths, not a sample. `verification/kernel_dataflow.py`, the straight-line replay, is
unchanged. The new module imports its term store (`Terms`) and slot semantics (`_execute`), so
both replays apply the same normalisations.

Before this module, branching code was checked in three ways, none of which is an all-path
proof of machine code against a specification:
- sampled execution: the native-dispatch and control-dispatch fragments, the cold typed region;
- case-summary theorems: `solver/control_dispatch/theorem.py`, which does not prove that the
  bodies implement their summaries;
- target-domain and length abstraction: `solver/finite_jump_domains.py`, which proves no
  values.

## Machine model

The semantics are those of `problem.Machine.run` and `step`, and are the same in
`upstream/tests/frozen_problem.py`:
- A bundle reads the state before it and commits its scratch and memory writes at its end.
- The PC advances by one unless the single FLOW slot jumps:
  - `jump a` goes to `a`;
  - `cond_jump c a` goes to `a` when `s[c] != 0`;
  - `cond_jump_rel c o` goes to `pc + 1 + o`;
  - `jump_indirect r` goes to `s[r]`.
- `halt` stops after its bundle. A PC at or past the end of the program stops.
- `pause` is a no-op, because the graded harness sets `enable_pause = False`.
- A bundle that is empty, or holds only `debug` slots, costs no cycle. Execution that lands in
  padding slides to the next bundle.

## Algorithm

1. **States.** A state holds a PC, the scratch and memory terms, a path condition (a set of
   0/1 terms) and the cycle count as a term. Live-in scratch words are atoms `("in", a)`.
   Fixed scratch words and a known memory prefix, such as the frozen header, are constants.
2. **Forks.**
   - `cond_jump` forks on `c != 0` and `c == 0`. A branch that Z3 proves infeasible is
     dropped.
   - `jump_indirect` forks once for each value of the target term:
     - **Split.** When the target is a finite function of a few finite-valued leaves, every
       leaf assignment is evaluated in Python. A typical leaf is the bit `h & 1` of a hash
       word that feeds a select tree. Each target's condition is the disjunction of its
       assignments. Correlated leaves can only add paths that no input takes, so the split
       is complete and needs no Z3. Finite value sets come from a local abstract domain
       (`_value_set`).
     - **Enumeration.** Otherwise Z3 enumerates the values: find a model, block it, and
       repeat until the query is UNSAT.
     - **Table check.** A case table is optional. If one is declared, any feasible target
       outside it is refuted with the jump's dynamic cycle and a concrete input that reaches
       it.
3. **Merges.** States that meet at one PC are merged:
   - Each word that differs becomes a select over the conditions that the paths do not share.
   - The merged condition is the shared part when those conditions cover it. Cover is known
     when the conditions are exactly one fork's full set; otherwise Z3 proves it.
   - Paths are disjoint at all times, so the merge is exact. The cycle term is merged the
     same way, so the cycle count of each path survives merging.
   - At the end the candidate cycle values are enumerated. This over-approximates: hash words
     are free in the cut encoding, and a split can keep a leaf assignment that no input
     takes. Each candidate is then kept only if Z3 finds an input for it under the full
     encoding and the premises. The worst case is therefore **exact**: the length of a path
     that some input takes. If Z3 cannot decide a candidate, it is kept, and the report says
     "worst <= N" (an upper bound, never optimistic).
4. **Scheduling.** Single-entry single-exit regions are therefore proved compositionally,
   with a symbolic summary (the merged state) at the rejoin, and the product of stages is
   never enumerated.
   - `order="pc"` (the default) is exact for forward-only code: every state that can reach a
     PC is processed before that PC.
   - `order="time"` orders states by elapsed cycles, then by PC. Use it when stages rejoin
     at PCs that are not in stage order. The public 861 is such a kernel: its case tables
     are interleaved, and each case jumps straight into the next stage's table, so there is
     no common rejoin until the end.
   - `merge=False` enumerates every path. It gives exact keys and cycles per path, for small
     regions.
5. **Comparison.** The final effects are compared with a specification. The specification
   is one of:
   - a reference program run by the same executor (for example the select form of a
     dispatch);
   - an explicit map of scratch and memory terms;
   - an SSA scheduler JSON (whole kernels);
   - nothing, which gives status `EXPLORED`: target domains, tables and cycles only.

   Equality is decided by congruence first. Z3 is used only where congruence fails, under
   the path condition:
   - Z3 first runs with unbounded subterms (hash and load words) cut to free variables.
     This is sound, because a proof that uses fewer facts is still a proof.
   - If that fails, Z3 runs on the full encoding.
   - A counterexample is replayed along its own path. The replay names the dispatch keys
     taken, the store, and the slot and cycle that produced the wrong value.

## Results

Tests are in `tests/test_cfg_dataflow.py`. They need no Rust build and run in about 4 s.

| Check | Result |
|---|---|
| Switch provider (`solver/control_dispatch/switch.py`), dispatch form against select form, merged and per path | PROVED on all 4 keys; one site with targets 5..8; every path is 8 cycles, matching `Alternative.path_cycles`. With the ABI premise that the 3 output addresses differ, Z3 discharges Assumption D |
| Broken case body: key 2 copies the wrong payload | REFUTED. Key `pc 4 -> 7`; the stored value was produced at cycle 5 (pc 7); the witness input has `s1&1 = 1`, `s2&1 = 0` |
| Missing case: key 3 is padding and the declared table has 3 cases | REFUTED: `target-outside-table` at the pc 4 jump, cycle 4, target 8, with a witness. Without a table, the stale stores are refuted on that key's path |
| Off-by-one table base | REFUTED: target 9 is outside the table |
| Correlated branches (`paths.correlated_example`) | Worst case **7**, exact (witnessed by an input); independent stage maxima would give 10 |
| Two spellings of one key bit (`s1 & 1`, `s1 % 2`) | The split sees 4 targets; the paths through the 2 unreachable ones (9 and 8 cycles) are dropped by the witness check, so the worst case is the exact 7 |
| Review regression: store, store at two live-in addresses | PROVED only with Assumption D listed; with the premise `s1 != s2` the assumption is discharged and the premise is listed |
| Uneven arms, `cond_jump_rel` + `halt`, an infeasible branch, metadata-free target enumeration, SSA spec on a branching whole kernel (proved, and refuted after a mutation with the right cycle) | as asserted |
| Two-stage chain with interleaved tables | PROVED in both orders; time order merges between stages and executes fewer bundles |

**Public 861** (`program_sha256 e25422b9…`, frozen header, no specification). Run it with
`uv run python -m verification.cfg_dataflow --kernel 861.kernel.json --frozen-header --order time`.
It takes 8.5 s on one core and makes 0 Z3 queries; every fork is decided by the split.
- 961 jump sites: the root at pc 772 and 15 × 64 case bundles that jump into the next stage.
- 16 stages, at cycles 772, 774, …, 802.
- 64 targets at every site and 1,024 distinct targets, none in padding.
- **Every path takes exactly 861 cycles**, and every path executes the same issues: 10,307
  ALU, 5,149 VALU, 1,684 LOAD, 1,434 STORE and 849 FLOW. That is the calendar of
  `public-reference-calendars.md`, which was sampled, now holding on every path. Both are
  exact: each is witnessed by an input, not only bounded.
- 2,877 bundle executions, which equals the number of occupied code positions.
- The targets and the length agree with `solver/finite_jump_domains.py`, which was computed
  independently (861 / 861, the same 1,024 targets).
- The test is skipped when the tape is absent. Supply it with `PUBLIC_861_TAPE=...` or
  `artifacts/public-kernels/`.

## The 861's first stage against the reference routing

`scripts/research/cfg_861_stage.py` proves values for one 861 dispatch stage: the root jump at
pc 772 and its 64 two-bundle cases. It takes about 3 s.

What the stage does:
- It routes one depth-3 record per lane for two items (lanes a and b).
- It XORs each lane's node into the lane's hash word: the round-14 prehash XOR, into scratch
  words 1135 and 273.
- It stores both children for round 15 to memory words 1, 2055, 2066 and 2082.
- Only six slots vary across the 64 cases: two XOR sources and four store sources. The other
  slots of the 128 case bundles are identical in every case, as checked.

The specification does not use the case table or the target encoding:
- `idx = 7 + 4·b11 + 2·b12 + b13`, where `b_r = val_r & 1 = (h_r & 1) ^ 1`.
- `x = h13 ^ B ^ tree[idx]`.
- The right child, `B ^ tree[2·idx + 2]`, and the left child, `B ^ tree[2·idx + 1]`, are
  stored at the case's addresses.
- `B = 0xB55A4F09` is the last `HASH_STAGES` constant, which the 861 defers.
- `tree[i]` is initial memory at word 7 + i.
- The bits are the six leaves of the target term. They are assigned to lanes and rounds by
  subterm containment: h11 ⊂ h12 ⊂ h13, and the chain that ends in the XOR's input word
  belongs to that lane.
- The common slots are executed on the same entry state.

Result: **PROVED**. All 1,045 written scratch and memory words equal the specification for
all inputs reaching pc 772. Six words differ syntactically, and Z3 proves each of them, with
6 queries. Every path through the stage takes 3 cycles.

A mutation is caught. When one case XORs another record's node, the check is refuted on
s[1135]. Both runs are in `tests/test_cfg_dataflow.py`, gated on the tape.

The stage itself needs no Assumption D:
- Its four store addresses are constants.
- Its gather addresses have finite value sets, and the memory model is exact for those.

The stage's inputs do need it. They are the hash words replayed by the 772-bundle prefix.
That prefix's gather loads at addresses the value-set domain cannot bound (from pc 117 on)
are assumed not to read words that the prefix wrote: 3,860,224 address pairs. The hash words
are also not proved equal to `reference_kernel2`'s round values. That is a straight-line value
proof of the prefix, and it is separate work.

How the proof scales. Equality is checked by congruence first, then by Z3 with abstraction:
- Unbounded subterms that occur on both sides (the hash words) are abstracted to variables.
- So are unbounded words that are seen only through a finite projection (`h` in `h & 1`).
- A shared term is cut only if it is large. The table word `B ^ mem(c)` also occurs inside
  earlier hashes, and cutting it loses the fact that the spec's computed-index read relies
  on.

## Not proved yet

- **The whole 861 against a semantic specification.** The whole-tape run proves control:
  domains, coverage and length. Values are proved for the first stage only (previous
  section). The reference reducer
  (`public-861-reference-reducer.md`) is concrete per seed and is not a symbolic
  specification. Comparing the 861's final values with the reference kernel needs a symbolic
  reference with tree gathers. That is the job of `verification/ssa_equivalence.py`, which
  works on SSA, not on machine code, and has no driver for a public tape. Proving that one
  stage equals its select-form summary is the next step. The merged state at each stage's
  rejoin is the summary to compare.
- **Premises.** A PROVED rests on the caller's premises, such as distinct output addresses.
  Every premise is listed under "assumes".
- **Memory aliasing (Assumption D).** The memory model is exact for every address with a
  finite value set. A load becomes a select over the stored constant words it may equal, and
  a store guards each word it may hit. Only pairs that involve an address with an unbounded
  value set are assumed distinct. The report counts them and gives an example. Z3 discharges
  them from premises when there are at most 256 such pairs (the switch's three distinct
  output addresses, for example). The whole 861 tape has 3,860,224 such pairs, all from
  prefix loads.
- **Arithmetic is defined.** There is no division by zero, as in `finite_jump_domains`.
- **Correlated leaves in the split.** A target can be split into an assignment that no input
  takes. Such a path is explored anyway, which is sound. A target outside the table is
  reported only if Z3 shows it feasible.
- **Loops.** Backward jumps are executed until a bundle budget runs out. There is no widening
  and no loop invariant, so a loop with a data-dependent trip count gives UNKNOWN.
- **Emission.** `scheduler_rs` cannot emit indirect jumps (`types.rs` has `Jump` and
  `CondJump` only), and `--validate` does not call this module. Wiring it in is part of W10.
- **Both header layouts.** Only the layout given in `header` is replayed. `kernel_dataflow`
  replays both the 7- and the 8-word layouts for whole kernels; this module does not yet.
