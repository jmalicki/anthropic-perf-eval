# Joint scratch placement and exact retiming

A fixed physical tape orders writes that reuse the same scratch word. Translating a
scratch component can remove some of those reuse constraints and add others. This
experiment lets CP-SAT choose both the translations and the issue clocks. The same
model with zero movable components is the fixed-layout control.

The model keeps scratch RAW, both header layouts' memory dependencies, and reuse
within each component at a fixed offset. Initial scratch versions stay pinned.
Each movable component gets up to ten contiguous bases for the measured runs.
Bases must fit the source-clock lifetimes against fixed components. CP-SAT enforces
scratch WAR and WAW order for the selected bases and rules out source-clock
collisions between movable components. Issue capacities are exact at each tick,
including synchronous scalar encoding of eligible vector instructions. A solution
is reallocated and checked at both clock vectors. Emission preserves the solved
clocks, including charged gaps, and compares the program against the original
on both header layouts.

The candidate lists were ranked by their ability to avoid scratch reuse arcs that
block individual pressure-reducing moves in the proposed clock vector. These are
search neighborhoods. The model holds the source order of pairs sharing a word,
limits which components can move, and caps the choices for each component.
A three-tick test in the unit suite needs a translation to fit in two ticks and
checks the emitted two-tick tape.

[#448](https://github.com/jmalicki/anthropic-perf-eval/pull/448) transfers a supplied
donor clock vector to an aligned instruction stream. The
[ordered dual-calendar allocation](../ordered-scratch-tail/README.md) starts from a
proposed retiming, then finds a layout that works at both sets of clocks. Those
workflows produced 881-tick tapes. This model allows a finite set of placement
choices to change while CP-SAT searches the timing.

## Full tape

The input is the recolored 881-tick tape produced by
[ordered-scratch-tail](../ordered-scratch-tail/README.md), with instruction SHA-256
`cf984ff508db1b4a59edc8b04289619d066de967ef49679cee535094f8cd4a00`.
The target was 880 ticks. Advances and delays are measured from each original
issue clock. All runs used one worker. The two 2/1 runs use identical hints.

| Advance / delay | Movable components | Variables | Constraints | Deterministic time used | Branches | Status |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 2/1 | 0 | 54,677 | 92,522 | 8.000328 | 108,815 | UNKNOWN |
| 2/1 | 8 | 54,761 | 92,755 | 8.000260 | 108,836 | UNKNOWN |
| 3/2 | 8 | 91,115 | 194,343 | 12.000374 | 181,987 | UNKNOWN |

All three stopped at their deterministic budgets. No 880-tick program was emitted.
The hottest proposed reuse break in the 2/1 envelope was a read at issue 18041
before writes at issues 18049 and 18051 to scratch words 425 and 427. Translation
could remove those arcs. The exact search did not establish that those changes
enable the target.

## Scratch-independent obstruction

Every external scratch WAR/WAW edge can be discarded as a relaxation of ordered
allocation. This reduces 159,533 edges to 80,333 while keeping all 25,919 memory
edges. The one-tick overload from
[#479](https://github.com/jmalicki/anthropic-perf-eval/pull/479) still holds.
Three saturated STORE and eighteen saturated FLOW intervals tighten the domains.
After propagating their bounds through the remaining dependencies, there are
52,442 compulsory arithmetic lanes for 52,440 slots at ticks `[3,877)`.

Allowing every issue two ticks later still gives the same overload if advances
are capped at one tick. Allowing three earlier and two later at original clocks
`[5,853)`, with one in either direction elsewhere, leaves 52,441 compulsory
lanes. Thus any H880 solution within the global 3/2 envelope must advance some
issue at least two ticks and must move some issue outside that interior by more
than one tick. This assumes the same instructions and the ordered reuse that
remains intrinsic to each operand component. It gives no lower bound for an
unrestricted change to the instruction stream.

## Replay

Set `recolored` to the output path of the ordered-scratch-tail reproducer.
The capacity replay checks the input digest, reconstructs the relaxed graph,
and recomputes each compulsory count with zero solver work.

```sh
uv run --locked python -m docs.research.joint-scratch-calendar.replay_proof "$recolored"
```

The bundled hints are timing proposals in physical issue order. They are not
constraints and need not be feasible. The component IDs below refer to this
specific input tape.

```sh
study=docs/research/joint-scratch-calendar
run=$(mktemp -d)
joint_scratch() {
    uv run --locked python scripts/build_slot.py run --slot S \
        --who joint-scratch --purpose 'Exact retiming and scratch placement comparison' --minutes 6 -- \
        uv run --locked python -m scripts.research.joint_scratch_calendar "$recolored" "$@"
}
joint_scratch \
    --horizon 880 --advance 2 --delay 1 --hint "$study/hint-2-1.json.gz" \
    --dtime 8 --out "$run/fixed.json"
joint_scratch \
    --horizon 880 --advance 2 --delay 1 --hint "$study/hint-2-1.json.gz" \
    --component 72766 72932 72934 2761 2430 70338 72926 73586 \
    --dtime 8 --out "$run/joint-2-1.json"
joint_scratch \
    --horizon 880 --advance 3 --delay 2 --hint "$study/hint-3-2.json.gz" \
    --component 72766 73634 73114 2761 2430 2600 2828 72932 \
    --dtime 12 --out "$run/joint-3-2.json"
```
