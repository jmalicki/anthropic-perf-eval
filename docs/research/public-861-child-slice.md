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
| Protected memory at exit | The literal route fails the strict frame. The first concrete residual found by the checker is word 2064, where the following owner's first word remains. The donor gives a new owner the bank there and also writes four Values sinks. A production port needs authorization for the exact later ownership or additional layout and restoration. The current diagnostic declares those words disposable at the boundary. |

The explicit joint epoch verifies 256 predicate masks on each of two normalized
ABI layouts. Both native witnesses compare every output lane and every committed
memory word with an independent oracle on both simulators. The 24 whole donor
runs confirm the actual depth-six XOR for all eight lanes and reach 861 cycles on
the frozen machine. In those traces, the only load that reads the twelve bank
stores before a subsequent overwrite is the PC91 reload. This sampled fact
does not establish an unrestricted future-reader proof for the donor tape.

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
