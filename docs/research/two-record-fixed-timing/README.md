# Fixed-instruction optimum for the paid two-record arm

The protected two-record compiler tape takes **888 cycles** after selecting
its scalar and vector instruction forms. Keeping those forms and the
source scratch order, 888 is optimal. The lower bound holds even if
main-memory operations can change order freely.

The ordinary compiler produced this arm at height 10, batch 256 and
16 rounds. It uses two typed record families in the frame-preserving
recipe. The archived tape has 5,303 VALU, 10,555 ALU, 1,653 LOAD,
95 STORE and 847 FLOW issues. Four seeds on each ABI match all final
Values and preserve the protected frame. The ordered instruction digest
is `8418d02ad72eade4d8203e8cab75be3894920a1c7e95f22dd614b27c82fbae09`.
[Archived tape](two-record-888.json.gz) · [Checked receipt](receipt.json)

## Exact lower bound

Retain each source scratch word's read-after-write, write-after-read and
write-after-write edges. Reads of the retiring version may share a tick
with a write, because the machine reads before committing scratch
writes. Adjacent writes to one word need distinct issue ticks. The graph
includes 124,390 scratch edges and zero main-memory edges. Source
instruction clocks serve only to identify the original scratch versions
and establish the executable upper bound.

At horizon 887, weighted predecessor and successor paths compel 2,881
distinct one-tick VALU issues inside **inclusive ticks 227 through 706**.
Those 480 ticks supply 2,880 VALU slots. The verifier reconstructs each
issue's release and deadline from the source scratch graph and repeats
the exact capacity check. No solver or source-date window is required.

This certificate concerns a fixed instruction multiset and a fixed
original scratch order. Scratch recoloring may change the WAR and WAW
relations and falls outside the 888 bound. Vector-to-scalar
instruction shifts, different provider choices and native re-emission
also fall outside it.

## Recoloring probe

A separate arm retains the source's scratch value dependencies and the
relative offsets of tied scratch versions, while releasing the original
allocation between components. It retains a conservative memory
frontier for both header ABIs. Disjoint memory footprints are unordered.
Overlapping writes retain source STORE order, including the ability to
share a tick in that slot order. Reads precede potentially clobbering
writes or follow the source writes that supplied their values.

The 81,767-edge model receives a lower bound of 886 from another VALU
overload. At horizon 885, ticks 1–883 hold 5,302 issues in 5,298 slots.
The 887 decision reaches **UNKNOWN**, with no incumbent, at **7.866014
deterministic units** consumed for a requested budget of four, seed zero
and one worker. The interleaved solver exceeded its requested budget and
no wall-clock backstop fired. The horizon uses proved issue windows and
keeps all legal dates in this graph. The existing 888 schedule remains
its upper bound. [Solver receipt](recolor-receipt.json)

Run from the repository root with the project's Python. The exact fixed
scratch certificate and eight physical checks run without a solver budget.

```sh
export PYTHONPATH=.:packages/cpsat_lab:docs/research/ssa-gather-fields
study=docs/research/two-record-fixed-timing
python "$study/prove.py"
python -m scripts.build_slot run --slot S --who two-records-tied \
  --purpose "Test fresh scratch colors at horizon 887" --minutes 6 -- \
  python "$study/recolor.py" "$OUT" --horizon 887 --budget 4
```
