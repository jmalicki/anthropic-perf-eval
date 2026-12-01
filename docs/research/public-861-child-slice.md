# Typed coverage of one public 861 child-route slice

The pinned public 861 tape routes depth-five packet children into the
depth-six hash input of group 0. This slice begins at the live loaded
children, deferred hash state, ABI bases and next-owner payload. Those are
input contracts. It covers their address-table preparation, predicate
extraction, bank transfer, same-bundle successor store and the consuming XOR.
The public D5 packet layout and its upstream lookup are outside the slice.

The diagnostic imports strategy descriptors from the pinned trace and builds
separate native witnesses through the existing typed memory and provider
interfaces. The archive is read-only input. Production selection does not
read its tape, priorities or group identifiers.

## Coverage and first refusal

| Public mechanism | Current result |
| --- | --- |
| Overlapping address views and signed/boolean selection | The 13 address words bind to one shared table. The VSELECT reads two overlapping views at offsets 0 and 5. The actual public table has 13 distinct immediate ALU definitions in the sampled executions. |
| Overlapping vector stores and per-lane overrides | The checked memory provider binds the four wide stores and eight scalar stores in observed order. Four odd-lane defaults target the bank. The other odd stores may target four separate Values sinks. |
| Reload of the old bank in the same bundle as the next owner's VSTORE | With separate exclusive owner windows, the old route is rejected as exceeding its epoch. An epoch ending at the boundary cannot include that bank read under the current API. A joint memory-effect provider includes the read and overwrite in one bundle and retains both. The read observes pre-bundle memory. |
| Final XOR into the next hash | A distinct typed consumer reads the reloaded child and the already available deferred hash state. The same output port is used by the scratch alternative. |
| Intermediate memory frame | If every owned word must equal its entry value when the slice exits, the checker rejects word 2064. This is frozen index word 10, where the following owner's first word remains. The native values-only exit allows overwritten indices. Even when the diagnostic relaxes the entire index bank, preserving the four live Values sink words at this intermediate boundary still fails. The first reported case writes 2486, frozen Values word 176. |

The explicit joint epoch verifies 256 predicate masks on each of two normalized
ABI layouts. Both native witnesses compare every output lane and every committed
memory word with an independent oracle on both simulators. The 24 whole donor
runs confirm the actual depth-six XOR for all eight lanes and reach 861 cycles on
the frozen machine. In those traces, the only load that reads one of the twelve bank
stores before a subsequent overwrite is the PC91 reload. The following owner's
PC91 store has a separate later reader at PC116. The four Values sinks have
observed subsequent writes at PCs 108, 107, 109 and 113 in relative Values order.
The complete frozen runs check the final output vector against the reference.
These traces associate owners and later observations for the sampled executions.
They do not prove that every input has the same ownership across the whole tape.

The owned bank footprint is index-relative words [10,25), or absolute
[2064,2079) and [2065,2080) on the seven- and eight-word headers. The four
sinks are Values-relative 152, 176, 200 and 248. Their absolute addresses
are 2462, 2486, 2510 and 2558 on the frozen header and each shifts by one
on the eight-word header. At full-program exit the Values buffer must contain
the final graded output. This is a different contract from holding its entry
contents fixed at this intermediate slice boundary.

The diagnostic includes the observed 13 scalar address additions. It also
materializes 13 offset constants and one parity mask, extracts eight flags
and issues a vector address select, once for either route. This setup is an
explicit rebuilt cost. The donor shares earlier values with other work, so
the micro witness does not estimate its whole-program marginal setup cost.

| Complete diagnostic witness | ALU | VALU | LOAD | STORE | FLOW | Bundles |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Pinned bank route | 21 | 1 | 15 | 13 | 1 | 19 |
| Scratch route and the same following-owner VSTORE | 45 | 1 | 14 | 1 | 2 | 15 |

The unpinned Stage 1 companion returns the scratch cover at a pooled count
floor of seven. The pinned bank has fifteen loads and a count floor of eight
in this diagnostic. A supported alternative can therefore lose on this
objective. Neither count controls a different surrounding calendar.

A separate companion adds a one-VLOAD observation of the next owner's
eight-word contribution. This is a rebuilt typed live-out check on each mask
and both ABIs. The actual donor later reads the cover data at PC116. In the
companion, that common extra load raises the scratch count to eight and leaves
the bank count at eight, so the solver keeps both as ties. The explicit
witnesses take 20 and 16 bundles, respectively. These figures omit the
outside donor schedule and its intermediate memory versions.

The split-owner refusal concerns the representation of the boundary. A
joint epoch retains the two committed events without an additional solver.
It does not supply a stronger memory frame. The exact next extension is a
typed boundary transfer that exports the old read value and the new memory
version while proving that outside observers agree across the owner change.
Full D5 row layout and path-address binding can be upstream providers once
they have a matching ownership proof for the applicable ABI.

## Reproduce

Use the [pinned archive procedure](public-kernels/README.md) to extract the
public tape into scratch. Then run:

```sh
uv run python -m scripts.research.public_861_child_slice /path/to/861.kernel.json --seeds 24
uv run pytest -q tests/test_public_861_child_slice.py
```

The JSON report identifies the requested and realized providers, explicit
boundary effects, witness counts and the other admitted cover.
