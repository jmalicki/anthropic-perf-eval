"""Read the pinned public builder's compressed instruction data without executing code."""

import ast
import base64
import hashlib
import json
import sys
import zlib
from pathlib import Path

SOURCE_SHA = "743b3588e9f5c3f1a173c412e163654ddb601452bc0c685a80e3f45f5fdd3230"
PROGRAM_SHA = "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"
raw = Path(sys.argv[1]).read_bytes()
if hashlib.sha256(raw).hexdigest() != SOURCE_SHA:
    raise ValueError("source SHA-256 does not match pinned public builder")
tree = ast.parse(raw)
values = [
    node.value
    for node in tree.body
    if isinstance(node, ast.Assign)
    and len(node.targets) == 1
    and isinstance(node.targets[0], ast.Name)
    and node.targets[0].id == "_TAPE"
]
if len(values) != 1:
    raise ValueError("expected one literal _TAPE assignment")
compressed = base64.b64decode(ast.literal_eval(values[0]), validate=True)
decoder = zlib.decompressobj()
payload = decoder.decompress(compressed, 8 * 1024 * 1024)
if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
    raise ValueError("invalid or oversized compressed payload")
size, entries = json.loads(payload)
if type(size) is not int or not 0 < size <= 100000:
    raise ValueError("invalid program size")
code = [{} for _ in range(size)]
seen = set()
for pc, bundle in entries:
    if type(pc) is not int or not 0 <= pc < size or pc in seen or not isinstance(bundle, dict):
        raise ValueError("invalid or duplicate code entry")
    code[pc] = bundle
    seen.add(pc)
digest = hashlib.sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest()
if digest != PROGRAM_SHA:
    raise ValueError("decoded program SHA-256 mismatch")
Path(sys.argv[2]).write_text(json.dumps({"forest_height": 10, "batch_size": 256, "rounds": 16, "instrs": code}))
print("source", SOURCE_SHA, "program", digest, "positions", size, "nonempty", len(seen))
