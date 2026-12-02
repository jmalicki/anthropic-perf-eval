import base64
import json
from pathlib import Path
import zlib

import pytest

from scripts import public_kernel_archive as archive


def source_and_entry(sparse):
    bundles = [{"load": [["const", 1, 7]]}, {}, {"flow": [["halt"]]}]
    payload = [len(bundles), [[0, bundles[0]], [2, bundles[2]]]] if sparse else bundles
    packed = zlib.compress(json.dumps(payload, separators=(",", ":")).encode())
    text = base64.b64encode(packed).decode() if sparse else base64.b85encode(packed).decode()
    variable = "_TAPE" if sparse else "_PAYLOAD"
    raw = (variable + " = " + repr(text) + '\nraise RuntimeError("must not execute")\n').encode()
    entry = {
        "source_sha256": archive.sha256(raw),
        "program_sha256": archive.sha256(archive.canonical(bundles)),
        "decoder": "sparse-base64-zlib-json" if sparse else "base85-zlib-json",
        "variable": variable,
        "source_url": "https://invalid.example/no-network",
    }
    return raw, entry, bundles


@pytest.mark.parametrize("sparse", [True, False])
def test_literal_decoding_is_data_only_and_checks_both_digests(sparse):
    raw, entry, bundles = source_and_entry(sparse)
    assert archive.decode_source(raw, entry) == bundles
    with pytest.raises(ValueError, match="source SHA-256"):
        archive.decode_source(raw + b"\n", entry)
    with pytest.raises(ValueError, match="program SHA-256"):
        archive.decode_source(raw, entry | {"program_sha256": "0" * 64})


def test_offline_missing_source_never_calls_network(tmp_path, monkeypatch):
    _, entry, _ = source_and_entry(True)
    monkeypatch.setattr(archive.urllib.request, "urlopen", lambda *a, **k: pytest.fail("network attempted"))
    with pytest.raises(FileNotFoundError, match="offline source missing"):
        archive.obtain_source(entry, tmp_path / "missing.py", True)


def test_import_verify_and_replay_never_run_unverified_program(tmp_path, monkeypatch):
    _, entry, bundles = source_and_entry(True)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"kernels": {"861": entry}}))
    monkeypatch.setattr(archive, "MANIFEST", manifest)
    monkeypatch.setattr(archive, "CACHE", tmp_path / "cache")
    source = tmp_path / "original.json"
    source.write_text(json.dumps({"instrs": bundles}))
    assert archive.main(["import", "861", str(source)]) == 0
    calls = []
    monkeypatch.setattr(archive.subprocess, "run", lambda *args, **kwargs: calls.append(args))
    assert archive.main(["replay", "861"]) == 0
    assert calls and "--strict" in calls[0][0]
    source.write_text(json.dumps({"instrs": bundles[:-1]}))
    with pytest.raises(ValueError, match="program SHA-256"):
        archive.main(["replay", "861", "--kernel", str(source)])
    assert len(calls) == 1


def test_existing_file_is_never_replaced(tmp_path):
    path = tmp_path / "source.py"
    archive.write_new_or_equal(path, b"first")
    archive.write_new_or_equal(path, b"first")
    with pytest.raises(ValueError, match="different bytes"):
        archive.write_new_or_equal(path, b"other")
    assert path.read_bytes() == b"first"


def test_failed_download_leaves_no_cached_source(tmp_path, monkeypatch):
    _, entry, _ = source_and_entry(True)

    def unavailable(*args, **kwargs):
        raise OSError("network unavailable")

    monkeypatch.setattr(archive.urllib.request, "urlopen", unavailable)
    path = tmp_path / "missing.py"
    with pytest.raises(OSError, match="network unavailable"):
        archive.obtain_source(entry, path, False)
    assert not path.exists()


def test_existing_equivalent_program_is_not_overwritten(tmp_path):
    _, entry, bundles = source_and_entry(False)
    path = tmp_path / "kernel.json"
    contents = json.dumps({"note": "local metadata", "instrs": bundles}, indent=2)
    path.write_text(contents)
    archive.write_program(path, bundles, entry)
    assert path.read_text() == contents
    path.write_text('{"instrs": []}')
    with pytest.raises(ValueError, match="program SHA-256"):
        archive.write_program(path, bundles, entry)


def test_sandbox_receives_verified_private_source_snapshot(tmp_path, monkeypatch):
    raw, entry, bundles = source_and_entry(True)
    entry["decoder"] = "sandbox-capture"
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"kernels": {"880": entry}}))
    monkeypatch.setattr(archive, "MANIFEST", manifest)
    monkeypatch.setattr(archive, "CACHE", tmp_path / "cache")
    source = tmp_path / "builder.py"
    source.write_bytes(raw)

    def capture(path, *, sandbox_exec):
        assert sandbox_exec and path != source and path.read_bytes() == raw
        source.write_bytes(b"changed after hash")
        return bundles

    monkeypatch.setattr(archive, "capture", capture)
    assert archive.main(["fetch", "880", "--source", str(source)]) == 0
    assert source.read_bytes() == b"changed after hash"


def test_replay_passes_a_verified_private_snapshot(tmp_path, monkeypatch):
    _, entry, bundles = source_and_entry(False)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"kernels": {"864": entry}}))
    monkeypatch.setattr(archive, "MANIFEST", manifest)
    target = tmp_path / "kernel.json"
    target.write_text(json.dumps({"instrs": bundles}))

    def run(command, **kwargs):
        snapshot = Path(command[-1])
        assert snapshot != target and json.loads(snapshot.read_bytes())["instrs"] == bundles
        target.write_text('{"instrs": []}')
        assert json.loads(snapshot.read_bytes())["instrs"] == bundles

    monkeypatch.setattr(archive.subprocess, "run", run)
    assert archive.main(["replay", "864", "--kernel", str(target)]) == 0
