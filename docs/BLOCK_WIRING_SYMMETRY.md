# Block wiring: group symmetry without a uniform address setup

Status: design, PARKED (ranked low on measured data, below). Not implemented. Reviewers: cpsat-search (symmetry rows), dominance-doc (proof).

## Problem

`--cpsat-symmetry-rows checked` orders the anchors of structurally identical vector groups
(`cpsat_scheduler/group_symmetry.rs`). On main's emission (r3b64, open-all export), groups 0-2
fall out of the orbit:

| Group | Address of its value block | Why it differs |
|---|---|---|
| g0 | `val_p + s0` (op 95) | reads the zero word, no constant op |
| g1 | `val_p + c8`, `c8` = ConstChoice {load, add_imm, ALU add} | value <= 15: ALU derivations offered |
| g2 | `val_p + v31` (shared const 16, op 30) | CSE with a setup constant used elsewhere |
| g3+ | `val_p + c(8g)`, ConstChoice {load, add_imm} | one orbit ([5] at b64, [29] at b256) |

With the uncapped constant filter (feat/const-alt-dominance) every `8g` gains ALU derivations
from earlier constants (`8(g-1) + 8`, ...), all different, and the orbit disappears entirely.
The pointer-increments transform (R35) builds `B + 8g` from `B + 8(g - p)`, which chains the
groups the same way (w1b's prefix models: no orbit at all).

## Why a uniform emission-side setup cannot keep every option

A per-group template over *shared operands only* that is identical for every group can only
differ between groups in immediates: {load 8g, add_imm(s0, 8g)} and, new, a flow
`add_imm(val_p, 8g)` that yields the address directly. Every ALU form of `8g` reads registers
whose values depend on g. The symmetry check maps values outside both groups to themselves,
so those registers would have to be group-local, i.e. produced by the template itself. That
form is dominated: a load of `g` followed by a shift costs a load slot plus an ALU op, against
a single load of `8g`.

The options that break the orbit are not dominated. Removing them would lose schedules:

* g0: the address is `val_p` itself (no op, no slot). It strictly beats any setup the other
  groups have.
* g2: reusing a constant that is produced anyway saves a load or flow slot.
* g1 and the filter's derivations, and the pointer increments: an ALU or chained form instead
  of a LOAD. That is the 880's startup advantage (docs/research/endpoint-fill.md, section 7).

So "all G groups in one orbit by a uniform setup" is reachable only by removing
non-dominated options. Under "only dominated options may be removed", it is not reachable.

## Proposal: wire bodies to blocks inside the model

Split each group into its **setup** (the ops that compute its block's addresses: offset
constants, `B + K` adds, pointer increments) and its **body** (everything that reads those
addresses: the value/index vloads, the rounds, the final vstores). Bodies of the same structure
are interchangeable. Any body can process any block, because the computation of a block
depends on its index only through the addresses.

Model (an alternative, like the alternative groups of #327):

* For bodies `j` and blocks `b` within one body orbit: a literal `w[j][b]`, with exactly one
  `b` per `j` and exactly one `j` per `b` (a perfect matching). The hint is the identity
  wiring.
* Every address-reading op of body `j` (the vload of values, of indices if loaded, and the
  vstores) gets, per `b`, `op >= visible(setup_b address)` enforced by `w[j][b]`. These rows
  replace the fixed RAW edge to the group's own setup.
* Scratch: setup `b`'s address value lives until the last reader among the bodies wired to it
  (end >= reader cycle, enforced by `w[j][b]`).
* Memory: body `j`'s loads and stores access block `b`'s region under `w[j][b]`. There are no
  memory edges between blocks today (`mem_deps` is empty for emitted kernels). If an emission
  ever has them, wiring is refused.
* Resolution: rewrite body `j`'s address operands (and `MemLocation`s) to block `w(j)`'s setup
  outputs, then run the dataflow replay as for any kernel.

Symmetry: in the wired model, permuting bodies within an orbit, together with their wiring
rows, maps solutions to solutions of the same makespan. The setups are not permuted, so they
need not be identical. The existing check runs on bodies only: setup ops become shared, and
the block address values are inputs that every body in the orbit may read. Its anchor chain
`anchor(body_1) <= anchor(body_2) <= ...` then excludes no makespan, by the same argument as in
`group_symmetry.rs`.

Superset: the identity wiring is today's model, so the wired model's optimum is <= today's.
No setup option is removed: g0's free address, g2's reuse, the filter's derivations and the
pointer-increment chains all stay, in the setup layer.

Size: with G bodies in one orbit, G^2 literals and about 3 G^2 conditional precedence rows,
plus G^2 scratch rows. At 16 rounds with G = 32: about 1k literals and 4k rows, against
480k constraints in the whole model.

## Proof obligations

1. **Bodies interchangeable** (mechanical, per instance): `check_identical` on the bodies with
   setup outputs as shared inputs. This is the existing check on a smaller op set.
2. **Wiring is semantics-preserving** (class proof, Z3 or replay): body `j` on block `b`
   computes `reference(block b)`. That holds if body ops read memory only through the wired
   addresses, and use no constant that depends on the block index except through the setup.
   This holds for the emitted bodies under both memory contracts, because the blocks are
   disjoint (MemLocation blocks). It is checked per kernel by the dataflow replay after
   resolution.
3. **Symmetry rows valid on the wired model** (class proof): extend
   `verification/group_symmetry.py` with wiring literals, permuted with the bodies.

## Also in scope

* g0's `val_p + s0` copy is dominated by using `val_p` directly (same value, visible no later,
  no slot, no extra scratch). Proof: trivial. Removing it is allowed and saves one ALU op.
* A uniform flow `add_imm(val_p, 8g)` address alternative can be offered to every body as an
  added option (setup layer), independent of wiring.

## Pointer increments

No uniform (swap-symmetric) form exists. The chain `B + 8g = (B + 8(g - p)) + p` is a tree
over g rooted at g0, and its saving is exactly the cross-group sharing. Under block wiring this
does not matter: the chain is setup-only, and the bodies stay symmetric.

## Measured value (cpsat-search, 2026-12-02): parked

cpsat-search measured an upper estimate of what wiring buys. On the 3-round main exports, it
added an H anchor chain over ALL groups (each group's first vload, with the checked rows
removed): the ordering wiring would make valid, minus wiring's extra freedom. At budget 30:

| Groups | Checked rows only | Chain over all groups |
|---|---|---|
| 5 | OPTIMAL 42 in 20.1 dtime | OPTIMAL 42 in 11.1 dtime |
| 6 | [43, 45] | unchanged |
| 7 | [48, 49] | unchanged |
| 8 | [53, 55] | unchanged |

The chain is worth about 2x at the edge of provability and closes nothing beyond it. The
roughly 10x cost per added group is on the bound side (select/FLOW contention, cpsat-bounds).
The wiring would also weaken precedence propagation (each body's start depends on G
literals), and the search has never moved choice literals off a hint. Revisit only if a
select/FLOW bound row closes G = 6 to 8 and symmetry becomes the remaining cost.

## Proof review (dominance-doc, 2026-12-02)

Obligation 3 holds as a class statement. The wired model has an automorphism group S_G that
acts on bodies and their wiring literals together (`w'[σj][b] = w[j][b]`) and fixes the
setups. It preserves:
* body rows;
* wiring precedences (they depend only on b);
* setup scratch ends (the same multiset of reader cycles per block);
* slots, makespan and the tie-breaker (a sum).

The anchor chain is then the lex-leader argument, and it composes with lane sorting. It holds
under two conditions:

* (i) Nothing else may distinguish bodies. Per-op domains (ASAP/ALAP under the identity
  wiring, the greedy cycle + 15 cap, resource bounds, window pins) must be symmetrised over
  the orbit, as `checked` does, and the declared sym rows must stay off.
* (ii) Every (j, b) gets wiring rows of the same shape.

A proof in the style of `lane_model.py`, per row shape, would make this a class proof. A
`group_symmetry.py` extension on random instances is CHECKED-INSTANCE only.

Gaps in obligation 2:

* (a) The per-kernel replay proves each built kernel. That is not a class proof, and is
  labelled as such.
* (b) Body memory not addressed through the wired setup must be uniform across groups
  (gathers at `forest_p + idx` are fine) or carried with the body. Per-group temporary
  regions, CHAIN records and banks, and input-overwrite regions must be wired too if their
  addresses come from the setup layer.
* (c) There is one orbit per plan class: groups with different tree-access encodings are
  different bodies.
* (d) Full-output index stores are wired like value stores.

g0's copy: D (dominated), agreed. On the phase timeline, val_p's extended lifetime replaces
the copy's word.

Next step (coordinator): prototype on exported protos (r3b40, r3b64) with cpsat-search before
any Rust. Code it only if it clearly beats the H chain, or if it lets the const-alt filter
keep the 29-group orbit at 16 rounds.

## Prototype on exported protos (2026-12-02)

`scripts/research/block_wiring_proto.py` and `block_wiring_run.sh` (branch
study/block-wiring-proto) apply wiring to cpsat-search's 3-round main exports (open-dom.pb,
gsweep-main r3b40..r3b56, levels/r3b64):
* wiring literals and the matching;
* conditional address precedences and scratch sizes;
* domains made symmetric (hull) over bodies;
* the checked group rows replaced by a chain over all bodies' vloads.

Bodies (the forward cone of each value vload) are opcode-identical for every group, g0 to g2
included: 43 ops each at 3 rounds. With the const-alt filter at 16 rounds, all 32 bodies are
identical (308 ops each), so under wiring the filter's asymmetry stays in the setups. This is
an opcode-sequence check only, not `check_identical`.

Solves: budget 30, preset prod, 4 workers, one seed. Certified floors: cpsat-bounds'
time-indexed LP, `levels/ti_ip_sweep.json`.

| G | Floor | Checked rows | H chain (cpsat-search) | Wired, no chain | Wired + body chain |
|---|---|---|---|---|---|
| 5 | 41 | OPTIMAL 42, 20.1 dtime | OPTIMAL 42, 11.1 | OPTIMAL 42, 21.6 | **OPTIMAL 42, 6.2** |
| 6 | 43 | [43, 45] | [43, 45] | [43, 45] | [43, 45] |
| 7 | 48 | [48, 49] | [48, 49] | [48, 50] | [48, 49] |
| 8 | 53 | [53, 55] | [53, 55] | [53, 55] | [53, **54**] |

Reading: wiring plus the body chain proves G = 5 about 3x faster than checked rows and 1.8x
faster than the H chain. It closes no gap at G >= 6; the G = 8 incumbent of 54 is one seed. As
cpsat-search predicted, the cost beyond G = 5 is on the bound side. Status stays parked: revisit
when a select/FLOW bound row closes G = 6 to 8, or when the const-alt filter needs the 16-round
orbit.
