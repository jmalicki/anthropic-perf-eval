"""Fetch pinned public builders, validate emitted data, and replay the frozen grader.

861/864 are extracted as inert literals. 865/880 need the repository's isolated
macOS sandbox capture; a previously captured JSON can instead be imported offline.
No third-party builder or emitted program is included in the repository.
"""

from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import sys
import urllib.request
import zlib

from scripts.capture_public_kernel import capture, check_bundles

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "docs/research/public-kernels/manifest.json"
CACHE = ROOT / "artifacts/public-kernels"
MAX_SOURCE = 4 * 1024 * 1024
MAX_DECODED = 16 * 1024 * 1024


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def verify_source(raw, entry):
    if sha256(raw) != entry["source_sha256"]:
        raise ValueError("source SHA-256 mismatch")


def canonical(bundles):
    return json.dumps(bundles, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def verify_program(data, entry):
    if not isinstance(data, dict) or "instrs" not in data:
        raise ValueError("kernel JSON must contain instrs")
    bundles = check_bundles(data["instrs"])
    if sha256(canonical(bundles)) != entry["program_sha256"]:
        raise ValueError("program SHA-256 mismatch")
    return bundles


def decode_source(raw, entry):
    """Decode a pinned payload without importing or evaluating its builder."""
    verify_source(raw, entry)
    if entry["decoder"] not in ("sparse-base64-zlib-json", "base85-zlib-json"):
        raise ValueError("source is not a data-only payload")
    tree = ast.parse(raw)
    nodes = [
        n.value
        for n in tree.body
        if isinstance(n, ast.Assign)
        and len(n.targets) == 1
        and isinstance(n.targets[0], ast.Name)
        and n.targets[0].id == entry["variable"]
    ]
    if len(nodes) != 1:
        raise ValueError("expected one literal payload")
    payload = ast.literal_eval(nodes[0])
    if not isinstance(payload, (str, bytes)):
        raise ValueError("payload must be a literal string or bytes")
    compressed = (
        base64.b64decode(payload, validate=True) if entry["decoder"].startswith("sparse") else base64.b85decode(payload)
    )
    inflater = zlib.decompressobj()
    decoded = inflater.decompress(compressed, MAX_DECODED + 1)
    if len(decoded) > MAX_DECODED or not inflater.eof or inflater.unused_data or inflater.unconsumed_tail:
        raise ValueError("invalid or oversized compressed payload")
    result = json.loads(decoded)
    if entry["decoder"].startswith("sparse"):
        size, entries = result
        if type(size) is not int or not 0 <= size <= 100000:
            raise ValueError("invalid sparse program size")
        result = [{} for _ in range(size)]
        seen = set()
        for pc, bundle in entries:
            if type(pc) is not int or not 0 <= pc < size or pc in seen:
                raise ValueError("invalid or duplicate sparse PC")
            seen.add(pc)
            result[pc] = bundle
    verify_program({"instrs": result}, entry)
    return result


def write_new_or_equal(path, data):
    """Never silently replace an existing local source or program."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as f:
            f.write(data)
    except FileExistsError:
        if path.read_bytes() != data:
            raise ValueError(f"{path} exists with different bytes; choose another path")


def write_program(path, bundles, entry):
    if path.exists():
        verify_program(json.loads(path.read_bytes()), entry)
        return
    data = {"forest_height": 10, "batch_size": 256, "rounds": 16, "instrs": bundles}
    write_new_or_equal(path, json.dumps(data, separators=(",", ":")).encode())


def obtain_source(entry, path, offline):
    if path.exists():
        raw = path.read_bytes()
    elif offline:
        raise FileNotFoundError(f"offline source missing: {path}")
    else:
        with urllib.request.urlopen(entry["source_url"], timeout=30) as response:
            raw = response.read(MAX_SOURCE + 1)
        if len(raw) > MAX_SOURCE:
            raise ValueError("source exceeds size limit")
        verify_source(raw, entry)
        write_new_or_equal(path, raw)
    verify_source(raw, entry)
    return raw


def main(argv=None):
    manifest = json.loads(MANIFEST.read_text())["kernels"]
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    fetch = sub.add_parser("fetch", help="fetch/verify source and emit a checked local JSON")
    fetch.add_argument("name", choices=sorted(manifest))
    fetch.add_argument("--source", type=Path, help="use this existing pinned source without network")
    fetch.add_argument("--offline", action="store_true", help="require cached or supplied source")
    fetch.add_argument("--out", type=Path, help="output path; defaults to the project cache")
    imp = sub.add_parser("import", help="validate and cache an existing instruction JSON offline")
    imp.add_argument("name", choices=sorted(manifest))
    imp.add_argument("program", type=Path)
    imp.add_argument("--out", type=Path)
    for name in ("verify", "replay"):
        command = sub.add_parser(name)
        command.add_argument("name", choices=sorted(manifest))
        command.add_argument("--kernel", type=Path, help="default: the verified project cache")
    args = parser.parse_args(argv)
    entry = manifest[args.name]
    default = CACHE / f"{args.name}.kernel.json"
    if args.action == "fetch":
        source = args.source or CACHE / f"{args.name}.source.py"
        raw = obtain_source(entry, source, args.offline or bool(args.source))
        if entry["decoder"] == "sandbox-capture":
            print("Extracting pinned builder in sandbox-exec; refusing unsandboxed execution.", file=sys.stderr)
            # Never reopen the caller's mutable path after hashing it.
            with tempfile.TemporaryDirectory(prefix="public-kernel-source-") as tmp:
                pinned = Path(tmp) / "builder.py"
                pinned.write_bytes(raw)
                bundles = capture(pinned, sandbox_exec=True)
            verify_program({"instrs": bundles}, entry)
        else:
            bundles = decode_source(raw, entry)
        target = args.out or default
        write_program(target, bundles, entry)
    elif args.action == "import":
        data = json.loads(args.program.read_bytes())
        bundles = verify_program(data, entry)
        target = args.out or default
        write_program(target, bundles, entry)
    else:
        target = args.kernel or default
        bundles = verify_program(json.loads(target.read_bytes()), entry)
    print(f"{args.name}: verified program {entry['program_sha256']} at {target}", flush=True)
    if args.action == "replay":
        env = os.environ.copy()
        env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
        # Replay the verified immutable snapshot, not a path that can change after verification.
        with tempfile.TemporaryDirectory(prefix="public-kernel-replay-") as tmp:
            snapshot = Path(tmp) / "kernel.json"
            snapshot.write_text(
                json.dumps(
                    {"forest_height": 10, "batch_size": 256, "rounds": 16, "instrs": bundles}, separators=(",", ":")
                )
            )
            subprocess.run(
                ["sh", str(ROOT / "scripts/check_upstream.sh"), "--strict", "--kernel", str(snapshot)],
                cwd=ROOT,
                env=env,
                check=True,
            )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"public-kernel archive: {error}", file=sys.stderr)
        sys.exit(1)
