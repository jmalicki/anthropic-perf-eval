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

Use the verified local 880 capture and the specific no-hint witness and report from the [packet-envelope reproduction](frozen-packet-envelope.md). The witness instruction SHA-256 is `3acccf5b57d59d56fbf359387a99ebcbe7a5c3b86b536b283445b89b20762273`. The default invocation runs all 132 paired replays. Keep the archive and generated programs outside version control.

```sh
uv run --locked python -m scripts.research.frozen_packet_strong_frame \
  "$archive" "$packet_witness" "$packet_report" --emit "$composed"
scripts/check_upstream.sh --strict --kernel "$composed"
uv run --locked pytest -q tests/test_scratch_version_layout.py
```

This establishes a joint executable for the selected packet band and strong frozen7 frame. The frozen exterior retains its donor-derived instruction choices and cycle positions.

## Certified hash extension

The adapter can recertify a sequence of typed hash plans on the packet body before wrapping it. It checks each parent and output instruction digest and re-runs each plan's encoding, typed generated-word, and reaching-definition proof. If a hash plan replaces a previously compiled packet slot, the final slot is attributed to the hash stage. The adapter maps slot ownership through the wrapper insertion and physical recoloring.

A single executable with the 32 certified hash bands across all sixteen depths, the packet compiler, and the strong frozen7 frame runs in **888 cycles**. It passed all 132 strong replays and the strict vendored correctness and speed tests. Its canonical instruction digest is `d7aef893aad4216e1bee0f2a6799d40d1790a2244360f6997b192b2f5d698ced`. The re-certified body uses the plan-rich 32-band capture `c603b4bf7a52e371f8312e4b8f085091d7eb48e4b37afe1094b499cfe454cf24`, a tied alternative to the first all-depth capture.

| Owner in the composed image | ALU | VALU | LOAD | STORE | FLOW | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Frozen exterior | 9,906 | 4,909 | 1,476 | 1,591 | 781 | 18,663 |
| Packet compiler | 192 | 0 | 248 | 0 | 62 | 502 |
| Hash compiler | 264 | 337 | 0 | 0 | 0 | 601 |
| Frame wrapper | 27 | 11 | 20 | 54 | 26 | 138 |
| **Total** | | | | | | **19,904** |

The hash planner supersedes 56 packet XORs and retains all 248 packet loads and 62 packet selects. Compiler-body issue clocks are preserved in donor coordinates. The shared scratch proof checks 148,467 reaching operands. Physical scratch reaches 1,536 words with a peak of 1,343 versions in the half-tick model.

The constructor assigns logical homes to the frame address builders and long-lived backup values before any native scratch relocation. It can keep additional spill backups in logical homes if their ordinary scratch homes conflict. A capacity repair moves seven wrapper-only VALU issues to nearby free slots after one VALU capacity conflict at donor bundle 858. The repair leaves memory issues fixed, constrains scratch read and write order against native and wrapper slots, and reruns the frame's snapshot, spill, and restore proof. The final physical verifier checks that every slot uses the proved version after recoloring.

An already recorded 80-band tranche passed the certificate chain and the logical frame checks. The physical first-fit allocator could not place the component at logical s1422. The verified physical result covers 32 hash bands, and the 80-band result establishes a limitation of this allocator on that tape.

From the repository root, first run the [packet-envelope commands](frozen-packet-envelope.md#reproduce) and the [two hash-band commands](connected-frozen-hash-bands.md#reproduce) through `connected-all-depths.kernel.json`. The following command uses their generated filenames and writes to a new output path. The optional expected-body file provides a byte-level check on the re-certified canonical instructions. A multi-stage report can also be supplied if its source digest matches the preceding stage.

```sh
uv run --locked python -m scripts.research.frozen_packet_strong_frame \
  "$CAPTURE" /tmp/ape-880-retimed-independent.json /tmp/ape-880-retimed-independent-report.json \
  --hash-plan connected-eighteen.report.json --hash-plan connected-all-depths.report.json \
  --expect-body connected-all-depths.kernel.json --emit framed-32.kernel.json
sh scripts/check_upstream.sh --strict --kernel framed-32.kernel.json
```
