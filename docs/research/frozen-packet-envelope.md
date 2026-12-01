# Retiming the frozen public 880 D3→D4 packet envelope

The [pinned load control](frozen-packet-batch.md) at `786e6ae5` placed
62 donor-derived parity streams in one witness while keeping their
248 VLOAD issue cycles fixed. This experiment releases those cycles
and solves the same semantic fragments and frozen exterior together.
Group 30 even and group 31 even retain the same outside lane-7 read
obligations and remain outside the compiled set.

| Scope | Streams | No-hint VLOADs moved | No-hint root XORs moved | No-hint load–store crossings proved disjoint | Cycles |
| --- | ---: | ---: | ---: | ---: | ---: |
| Group 0 even | 1 | 0 | 0 | 0 | 880 |
| First four groups, both parities | 8 | 2 | 2 | 2 | 880 |
| All admissible streams | 62 | 124 | 116 | 852 | 880 |

The all-stream solve models 248 VLOADs, 248 root XORs and 62 VSELECTs.
Of the 248 load domains handed to CP-SAT, 243 contain multiple issue
cycles. The domains contain between 1 and 17 cycles before the solver
applies simultaneous constraints. These counts measure allowed issue
domains, and the moved-operation counts describe the reported witnesses.

## Issue windows and memory versions

The anchors come from the earliest packet pointer release and the
latest required output write. Each VLOAD domain intersects its
pointer version's lifetime, the root and child consumer deadlines,
the allowed memory epoch, and actual free LOAD issue slots. Root and
select clocks are variables. Packet overlap constrains the relative
load order and protects full-width writes and demanded fields under
same-bundle read-before-commit. The joint model accounts for issue
capacity, inference of full-width select views, scratch reservations
across overlapping anchor windows, and the pin versions shared with
other regions. Packet scratch reservations cover their entire anchor
windows.

The memory analysis propagates finite value supersets through the
original machine instructions using the frozen header and zero initial
indices. Tree and input values are arbitrary u32 words. It keeps
loads and stores on the same pre-bundle state and commits stores in
slot order. Unknown addresses conservatively may alias. In this
capture all 1,675 load and 1,591 store address supersets are finite.
A VLOAD is compared using its entire eight-word footprint. It can
cross an outside store only when the two footprints are proved
disjoint. A store that may alias acts as a memory-version fence.
An earlier store's commit releases the load on the next cycle.
The load may still share a bundle with a later store because loads
read pre-commit memory.

Source load references identify the pointer and the memory version
to preserve. The original clocks are absent as issue equalities,
and appear as CP-SAT hints only when explicitly enabled. Memory
fences narrow 16 of the 248 raw time windows. For example, an
outside store at 59 intersects the D3 packet footprint. It caps
one pre-store issue window at 59 and raises post-store release to
60 for other loads. When no store may alias, the load's domain
depends on its pointer, consumers and the issue calendar.

For group 0 even, all four load variables initially allow 37–40.
An overlapping packet would overwrite a demanded field if the
packets were loaded out of order, and there is one available LOAD
slot in each of these cycles. The no-hint witness reconstructs
37, 38, 39, 40, with the select at 51. In the four-group case,
a group 3 even load moves from 62 to 64 while a group 3 odd load
moves from 64 to 62. Each crosses the disjoint store in slot 0 at 62.

## Independent verification

Both full solves emitted executable witnesses and checked 145,067
outside scratch reads. The verifier independently checks the
actual crossed stores for every materialized VLOAD issue and
rechecks physical scratch producers and issue capacity in the
substituted tape. Both passed 32 full frozen replays, matching
the original final memory and all 256 reference outputs. The
no-hint solve used zero timing hints. A standalone no-hint-only
process reproduced the same witness byte for byte and passed all
32 replays again. The separately built hinted model used 558
timing hints and moved eight loads and eight root XORs
across 40 load–store pairs. Neither witness changed a select
issue cycle. Feasibility applies to this frozen exterior and
these selected semantic forms.

## Reproduce

Use the verified local capture from the
[public archive instructions](public-kernels/README.md). Keep
the source capture and witness outside version control. Use a
new witness path.

```sh
CAPTURE=artifacts/public-kernels/880.kernel.json
uv run python -m scripts.research.frozen_packet_envelope --kernel "$CAPTURE" --stream 0:0 --cases 8
uv run python -m scripts.research.frozen_packet_envelope --kernel "$CAPTURE" --groups 4 --cases 8
uv run python -m scripts.research.frozen_packet_envelope --kernel "$CAPTURE" --seconds 45 --cases 32 \
  --witness /tmp/ape-880-retimed.json > /tmp/ape-880-retimed-report.json
uv run python -m scripts.research.frozen_packet_envelope --kernel "$CAPTURE" --seconds 45 --cases 32 \
  --no-hint-only --witness /tmp/ape-880-retimed-independent.json > /tmp/ape-880-retimed-independent-report.json
PUBLIC_880_TAPE="$CAPTURE" uv run pytest -q tests/test_frozen_packet_envelope.py
```
