# Share D5 pointer fields with D7 staging addresses

Translating the seven-field D5 pointer table by one word removes **50 scalar additions** from the full compiler-generated scatter tape. The translated addresses serve both R7 gathers and R9 arithmetic observers. The matched unshifted encoder exposes zero matching address definitions to the same transformation. Both eight- and seven-word header layouts pass the protected-frame check and the reference Values replay on four seeds. The resulting compact schedule still takes 1,388 cycles.

| Full tape | ALU | VALU | LOAD | STORE | FLOW | Arithmetic lanes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Seven-field scatter | 10,599 | 5,210 | 1,728 | 1,698 | 878 | 52,279 |
| Shifted table and shared address producers | 10,549 | 5,210 | 1,728 | 1,698 | 878 | 52,229 |
| Ordered bank plus shifted table and shared producers | 10,551 | 5,216 | 1,728 | 1,314 | 878 | 52,279 |
| Ordered bank with whole-program constant sharing | 10,543 | 5,216 | 1,721 | 1,314 | 872 | 52,271 |

For D7 row j, the original pointer starts five words before the row at slab + 4j. The four staged words per row have three demanded payload fields followed by padding. Place the padding first. Each VSTORE then reads its existing eight-wide scratch payload starting one word earlier, and the three live words for both rows move one position to the right. The carried pointer becomes slab + 4j − 4. The same gather lanes return the previous values. The last possible gather ends exactly at slab + 511, within both ABI memories. Reducing each R9 additive bias by one makes its address expression independent of this translation. D10 consumes the exact restored R9 pointer.

Of the 128 shifted D5 table entries, 64 now equal D7 staging VSTORE bases. Other consumers include setup loads and arithmetic chains using the same addresses. Symbolic evaluation on both ABIs finds 89 later scalar definitions equal to a table supplier. Extending the earlier versions' lives and relocating conflicting scratch components allows 50 definitions to retire, with 62 redirected word reads. The lowered machine tape is rechecked against every surviving original scratch read. Each changed version must be a declared replacement with matching symbolic values under both headers. The scratch repair is a deterministic placement heuristic.

The ordered bank changes the low two pointer digits' order and preserves the width-four D7 store geometry. The same translation and allocation algorithm retires 48 scalar additions on that full input. Its 1,729-cycle compact tape passes both static frame checks and the eight output replays. A subsequent pass accepting full-program literal words or vectors as suppliers saves another eight ALU, seven literal LOAD and six FLOW instructions on the serialized composition. It still exceeds 860 capacity by 671 arithmetic lanes, one LOAD and twelve FLOW. These measured gains are specific to the respective input tapes.

## Native controls

Whole-program constant sharing also applies directly to the native two-anchor and ordinary tapes. The solver-free pass can use any scratch producer whose word value is proved constant under each ABI. It rebinds only whole operands, charges scratch lifetimes and checks every retained word read. It scans every original bundle.

| Input | ALU removed | LOAD removed | FLOW removed | Cycles | Remaining arithmetic deficit at 860 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Native dual16 | 0 | 5 | 3 | 887 | 520 |
| Ordinary native | 31 | 3 | 5 | 883 | 1,024 |

The new dual16 port counts are 1,710 LOAD and 857 FLOW. These leave ten LOAD and three FLOW slots at 860 before retiring any anchor banks. The ordinary 31-ALU result overlaps the previously measured store-address sharing family. [Earlier store-pointer sharing](../native-store-pointer-reuse.md)

## Reproduce

From the repository root, the first command measures the seven-field tape. The second runs both unshifted native controls. Pass a fresh directory to the native runner's optional output flag to retain the generated instruction files.

```sh
PYTHONPATH=. python docs/research/aligned-seven-pointer/producer.py
PYTHONPATH=. python docs/research/aligned-seven-pointer/native.py --output-directory /tmp/new-pointer-tapes
```

To reproduce the ordered-bank composition, supply the serialized ordered-bank input to the first command with `--input PATH --output NEW.gz`. Then pass the resulting tape to the second command with `--joint-input NEW.gz`. Each receipt pins the input, resulting resources, per-instruction substitutions and replay results. [Seven-field source](../scatter-packet-consumers/README.md) · [Producer receipt](receipt.json) · [Ordered input receipt](ordered-receipt.json) · [Native controls and final joint tape](native-receipt.json)
