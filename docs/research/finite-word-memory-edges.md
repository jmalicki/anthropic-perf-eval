# Retiming with finite memory footprints

The retimer can recover scheduling freedom when a symbolic run proves that every memory access stays inside a finite set of physical words. The emitter's physical tape and its height, batch size and round count are the inputs. Both benchmark headers must succeed. Each read uses the value-set overapproximation of every possible base address plus the instruction width. The checker rejects an unknown base or any vector access that might cross the guaranteed memory extent. Store destinations are fixed words or a selection among fixed words. Potentially trapping arithmetic and control transfers are outside the accepted instruction subset.

For each written word, a read depends on all still-possible writers, with latency one. A write follows the possible writers and readers with latency zero. A definite write starts a fresh history for that word. A conditional write keeps the older versions live. Reads precede writes inside a single issue bundle, and tied writes must retain the original instruction order when materialized. Independent accesses can move. A retimer must also enforce scratch versions and machine resources.

The output is a gzip JSON receipt with both header sizes, benchmark dimensions, the SHA-256 of the ordered instructions, and memory edges as triples of source index, destination index and issue latency. Operation indices follow the source's bundle and engine order. Bind the receipt to both the dimensions and the ordered instruction digest before applying it. Taking the union across headers supports either layout. A retained dependency can be spurious if two data-dependent addresses have overlapping possible sets but can never actually coincide.

| Full input | Instruction digest prefix | Union memory edges | Reads with unknown address sets |
|---|---|---:|---:|
| Three-word D5 and padded D7, after 128 unused scalar definitions were removed | f9227f61 | 39,775 | 0 |
| D7 with stored D9 prefix, direct-copy profile | 97e601f0 | 64,618 | 0 |

For the pruned pitch-four program, pooled issue selection before physical scratch allocation reduced the full 921-cycle source to 919 cycles. The new schedule used 131 synchronous vector-to-scalar shifts and had peak demand of 1,271 scratch words. Its allocator checked all 146,661 reaching scratch reads. Independent symbolic execution compared every final written word and the complete write footprint on each header. Both schedules wrote the same 640 words with equal values, including disposable staging. The contemporary native incumbent takes 880 cycles. Its store-lane screen found 656 candidate definitions and retained every instruction.

Run the constructor with a new output path. [Pruned input and generation recipe](dead-packet-store-lanes/README.md) · [Stored-prefix input recipe](stored-d9-prefix-native.md)

```sh
python -m scripts.build_slot run --slot any-build --who finite-words --minutes 1 --purpose 'construct both-header word dependencies' -- python -m scripts.research.finite_word_memory_edges source.kernel.json new-memory.json.gz
```
