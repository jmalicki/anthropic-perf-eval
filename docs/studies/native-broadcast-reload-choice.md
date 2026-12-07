# Optional native broadcast reload

`--broadcast-reload-limit COUNT` offers up to COUNT scalar broadcasts to the
whole-kernel solver. The greedy hint keeps the ordinary `vbroadcast`. The other
option is eight scalar stores and a vector reload. Every selected use has the
usual memory rows. The stores precede their reload, the reload precedes reuse,
and the original covering store follows the temporary writes and reads.

All staged sites use one slice. The physical analysis discovers the slice
either from a covering store or from an untouched vector in already disposable
indices. It checks complete access widths on both header layouts. The restored
case also checks the covering store's exact annotation and rejects an observer
inside the source interval. Scratch address operations use ordinary optional
producers and are paid once if any staged site needs them. A zero offer limit
preserves the baseline. The prototype inherits the alternative-group scheduler's
restrictions. The current expansion keeps original shared SUB CSE definitions
mandatory and declines any overlap. Shared pure address setup is appended so
that the source hint's operation indices remain stable.

The restored lease authenticates every original memory access that could
overlap its physical span. A contiguous annotation must cover the actual
intersection, and an accepted pair must cover each complete possible access
on both header layouts. Every overlapping store lane therefore aliases the
authenticated footprint under the scheduler's region mapping. Earlier readers
keep their old values through the staged stores' WAR edges. The chosen reloads
precede the original covering store, and the original memory edges order that
restore before later readers. Missing or mislabelled annotations for a real
prior reader cause the offer to decline.

## Current small native control

Three rounds, 16 items and height 5. Each arm uses the same frame-preserving
contract, one worker, seed zero and two configured deterministic units. All
tapes passed machine-to-SSA verification and simulator comparison. Comparing
the entire final memory images of the three arms also passed at both seeds
on both headers, including the end-of-program contents of the borrowed window.

| Whole-kernel choice | Incumbent / bound | Staged sites | DT consumed | Peak scratch words | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Disabled | 50 / 50 | 0 | 1.420542851 | 227 | 36 | 126 | 16 | 14 | 2 |
| Open | 50 / 50 | 0 of 2 | 1.522633896 | 227 | 36 | 126 | 16 | 14 | 2 |
| Both staged | 57 / 57 | 2 of 2 | 1.854523846 | 219 | 25 | 125 | 22 | 13 | 18 |

The forced tape writes one shared Values window. Each stage issues eight scalar
stores before its vector reload at tick 8 or 12. The first reload precedes
every store of the second stage, and both reloads precede the original covering
store at tick 52. The whole-tape resource counts include the solver's other
instruction choices, such as scalar versus vector encodings. The grouped
template itself pays for the sixteen stores and two reloads, with one shared
set of address suppliers.

## Current full native comparison

On the archived height-10, batch-256, 16-round input, the current physical
analysis offers two sites on Indices +0 with covering store 151. The disabled
and open arms emit the same verified 904-cycle tape, with lower bound 878.
Their consumed deterministic times were 2.013396620 and 2.012827569 at the same
configured 2 DT, one worker and seed zero. The open incumbent retains both
broadcasts. Forcing both staged forms ends UNKNOWN with no incumbent after
2.0246 DT. The full forced outcome remains unresolved.

## Historical full native control

With the offer disabled, the #357 recipe reproduced 884 cycles and the
archived instruction digest `03078db45b7f5412c0a939a90b565c7569274ed76017c6640ab56b09c34c875c`.
Simulator replay and the kernel-to-SSA proof passed.

The full graph had 32 live broadcasts eligible for matching. The initial
physical analysis declined all offers because it could not prove the address
of the round-9, group-0 tree `vload` (SSA op 7186). Its address comes from
lane 0 of FMA op 7181. The address analysis in #377 proves the finite
round-7 record stride and reduces the product of that stride and the round-9
multiplier in 32-bit arithmetic. This establishes the round-9 pointer range
and checks all eight accessed words on both supported headers.

The proof enables two offers sharing `Indices + 0`. Original store operation
151 covers this window. The zero-offer control took its 904-cycle incumbent
from the complete greedy hint. The optional model also chose the original
broadcasts and emitted the same tape. Both tapes passed simulation and the
kernel-to-SSA proof.

| Whole-kernel choice | Cycles | Staged sites | Deterministic time used |
|---|---:|---:|---:|
| Disabled | 904 | 0 | 2.00237 |
| Solver chooses | 904 | 0 of 2 | 2.00026 |
| Both staged | No incumbent | 2 required | 2.27661 |

All three use one worker and a budget of two deterministic time. The forced
model removes the complete baseline hint because it uses the original
broadcasts. A follow-up with a budget of ten and a wall backstop also finished
`UNKNOWN`, incomplete at 15.1807 deterministic time with no incumbent. The
cost of forcing the full rewrite remains unresolved. The 884-cycle greedy
replay uses the pinned greedy pipeline and remains a separate control.

## Reproduce

With the native release extension built, use the repository build slot
workflow to run each mode. Omit `--plan` for the small fixture, or pass the
archived plan for the full controls. [Native 884 plan](stage1-graded-884-plan.json)

```sh
uv run python -m scripts.research.native_broadcast_reload --mode off --out /tmp/reload-off
uv run python -m scripts.research.native_broadcast_reload --mode choose --out /tmp/reload-choose
uv run python -m scripts.research.native_broadcast_reload --mode force --out /tmp/reload-force
```

### Interaction with other compiler controls

Set the reload options on a whole-kernel CP-SAT build. Greedy layout
screening and the plan driver's address-source prebuild use the original
instruction set and clear the reload options for those trials. The chosen
source keeps the caller's options for its final solve. The native binding
rejects the options on a callable cut, where the whole-kernel matcher
cannot run.

The native model rejects fixed-graph makespan certificates and certified
encoding restrictions when there are live structural alternatives. Those
proofs were derived from the original program rather than the model with
optional producers and template dependencies. The guard leaves manual
encoding controls available. The reduced structural-selection fixture
proves seven cycles on the original graph and five with the alternatives
open. The test obtains seven from the exact original native solve using
one worker, seed zero and one deterministic unit per arm. That value is
accepted as a floor on the unchanged graph and rejected on the expanded
graph.
