# Joint frozen D3→D4 packet splice in the public 880 tape

The batch experiment starts from the [single-stream frozen-calendar test](frozen-packet-splice.md).
It replaces **62 of 64** inferred parity streams in one cumulative
executable witness. Both parities fit in 30 groups. One parity fits in
each of the other two groups. The complete tape stays at 880 cycles.

## Discovery and compilation

The scanner follows lane-level scratch versions under the machine's
read-before-commit rule. It looks for a live VSELECT result whose
shifted arms come from words 0 and 1 of one VLOAD, with an XOR using
word 2 from that load. There are 112 such structural streams across
the full tape, including one with two demanded lanes. Eight discovery
inputs match the pre-bundle packet pointer, parent state and branch
predicate against the encoded reference D3/D4 trace. This identifies
64 coherent parity streams across the 256 batch lanes. The other
48 structural streams fall outside this set. The scanner uses no
group-specific PCs or scratch addresses.

Each inferred stream is an instance of the same semantic fragment.
For each lane, load a packet, XOR word 2 with its parent state, and
select between words 1 and 0 using its predicate. Each stream receives
actual scratch input versions and output deadlines from the tape.
Aliased port addresses are handled by version order, so a writer
may reuse an input's word in the bundle that reads the old value.
The compiler infers compatible full-width predicate and output
views and solves root issue, select issue and scratch placement.
The joint CP-SAT step fixes the offered calendars and repacks their
temporaries together. It enforces slot capacity, physical pin writes,
scratch exclusions across overlapping anchor windows, and required
companions. It puts all 62 offers into one witness. Seven anchor
windows overlap at the peak and reserve 98 packet scratch words
between them. The witness has the same engine slot counts in every
bundle as the donor tape.

| Operation accounting | Count |
| --- | ---: |
| Compiler-emitted VLOADs, with donor pointer versions and memory issue cycles | 248 |
| Compiler-scheduled root XORs and VSELECTs | 310 |
| Total emitted operations | 558 |
| Operations with changed operands or issue | 558 |
| VLOADs with changed scratch destinations | 248 |
| XORs or VSELECTs with changed issue cycle | 0 |

The tape supplies the donor-derived semantic boundary, including
which original memory reads grant permission and which physical
input and output versions must connect to unchanged instructions.
The compiler owns the generated operands, temp placements and
root/select schedule. The vector fragment emits the same opcode
families as this donor motif. The joint result applies to the offered
schedules, with each temp span reserved for its entire anchor window.

## Exterior obligations

Eight streams appeared to export an additional packet word when
each stream was considered alone. All eight words were read in
lane 7 of another VSELECT whose corresponding result lane has zero
readers. For six streams the consuming instruction is itself a
discovered companion. The joint model admits each of those streams
only when its companion is also replaced. This includes group 15 odd
and group 16 odd, which require each other.

Two streams retain an exterior read from a consumer outside the
compiled set. The proof requires preserving every physical operand
of these unchanged VSELECTs, including lane 7.

| Retained donor | Additional packet word | Original write | First exterior read | Latest producer issue |
| --- | ---: | --- | --- | ---: |
| Group 30 even | 784 | LOAD 0 at 626 | FLOW 0 at 629 | 628 |
| Group 31 even | 770 | LOAD 0 at 649 | FLOW 0 at 670 | 669 |

Both reads are the true operand at lane 7. The relocated eight-output
fragment supplies no packet word at those addresses. This is a
boundary exclusion under the frozen exterior policy. Both donor
streams stay in the cumulative tape.

The final verifier rescans the full substituted tape. It checks
full-width operand bounds, writes and issue capacity, and identifies
the original or proved replacement producer for all **145,067**
outside scratch reads. It checks the semantic root and child
operands at each generated site. Every relocated VLOAD uses the
original entry pointer version at its original issue cycle, which
preserves memory ordering with outside stores. On 32 independent
full-program replays, the cumulative witness matched the original
final memory image and all 256 reference outputs. It executed 880
cycles on every replay.

## Reproduce

Use the verified local capture from the
[public archive instructions](public-kernels/README.md). Keep the
input and substituted tapes outside version control. The witness path
must be new.

```sh
uv run python -m scripts.research.frozen_packet_batch \
  --kernel artifacts/public-kernels/880.kernel.json \
  --cases 32 --witness /tmp/ape-d3-d4-splice.json > /tmp/ape-d3-d4-report.json
PUBLIC_880_TAPE=artifacts/public-kernels/880.kernel.json uv run pytest -q tests/test_frozen_packet_batch.py
```
