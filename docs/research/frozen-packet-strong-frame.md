# Composing the packet compiler and frozen7 frame

One executable runs in **888 cycles** with the [strong frozen7 frame](public-880-frozen-frame.md) and all 558 slots of the [independent 62-stream packet compiler](frozen-packet-envelope.md). It preserves the header and tree and matches all 256 reference values. The index array is disposable. The tested entry has the fixed frozen7 header and holds the four early-read index words at zero.

The construction verifies the public 880 capture pin and reconstructs the fixed no-hint packet witness from the independent report. It checks 145,067 outside scratch reads, including every original store operand. With only the four early-read index words fixed, it also proves all 852 crossed store commits disjoint from the affected loads. The replacements retain the donor-relative issue times and opcodes of the 248 VLOADs, 248 XORs, and 62 VSELECTs. The original wrapper insertion before donor bundle 42 advances subsequent physical bundle numbers by one. The wrapper still adds one inserted and seven suffix bundles.

## Scratch conflicts and repair

A direct overlay clashes at boundary 3, where the wrapper writes s1324 and the packet tape has a live word there. Packet loads also reach seven of the twelve resident backup vectors in s1440–1495, starting at donor bundle 204. Additional packet writes reach the tail backup and scratch zero. The strong-frame verifier detects these conflicts even when engine capacity is legal.

The constructor moves the early spill pointer to s512 in the intermediate layout and uses the native zero. It places the resident vectors and the two scalar tail backups into a 1,634-word logical namespace, so the wrapper verifier can follow each snapshot to its restore without confusing it with a packet temporary. The logical namespace is an intermediate proof object. It supplies no extra storage to the physical program.

The physical allocator ties contiguous vector operands to their reaching word versions and translates each resulting component as a unit. It uses read-before-commit half-ticks in the interference check and allocates long live ranges first. It propagates the final physical mapping through native and wrapper operands together. An independent verifier compares every opcode, non-scratch argument, slot position and each of the 148,467 reaching scratch word definitions before and after coloring. The physical scratch high-water mark is 1,536 words, with a peak of 1,342 live versions under the half-tick model. It contains 19,953 issues and moves 8,845 scratch version components, with no new copy instructions.

The fixed-timing experiment with the prior scratch assignment reserved a 14-word temporary view across each packet anchor window. It ran out of legal placements at stream 21:0, with anchors [402,443). Reserving existing physical words and merely rescheduling the wrapper copies also runs into saturated arithmetic, flow and load issue in the relevant body windows. The composed witness instead changes scratch allocation without changing either issue calendar.

## Verification and reproduction

The composed tape passed 132 strong frozen-machine replays at 888 cycles. These include paired tests that perturb the other 252 initial index words. The same tape passed strict vendored upstream correctness and all eight speed tests at 888. Its canonical instruction SHA-256 is `7acec215fceba4b9289904e56e12b342a067faa95ed587cdd85108dd91657c12`.

Use the verified local 880 capture and the specific no-hint witness and report from the packet-envelope reproduction at `a4b750e8`. The witness instruction SHA-256 is `3acccf5b57d59d56fbf359387a99ebcbe7a5c3b86b536b283445b89b20762273`. The default invocation runs all 132 paired replays. Keep the archive and generated programs outside version control.

```sh
uv run --locked python -m scripts.research.frozen_packet_strong_frame \
  "$archive" "$packet_witness" "$packet_report" --emit "$composed"
scripts/check_upstream.sh --strict --kernel "$composed"
uv run --locked pytest -q tests/test_scratch_version_layout.py
```

This establishes a joint executable for the selected packet band and strong frozen7 frame. The frozen exterior retains its donor-derived instruction choices and cycle positions.
