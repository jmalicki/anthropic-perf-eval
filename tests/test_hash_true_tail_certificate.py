from collections import Counter
import hashlib
import json

from scripts import public_hash_trace
from scripts.research import hash_true_tail_certificate as certificate


def test_census_profiles_authenticated_instructions_after_input_replacement(tmp_path, monkeypatch):
    tape = tmp_path / "tape.json"
    instructions = [{}]
    tape.write_text(json.dumps({"instrs": instructions}))
    digest = hashlib.sha256(json.dumps(instructions, separators=(",", ":")).encode()).hexdigest()
    reads = []
    original_read = type(tape).read_bytes

    def replace_after_read(path):
        snapshot = original_read(path)
        if path == tape:
            reads.append(path)
            tape.write_text(json.dumps({"instrs": [{}, {}]}))
        return snapshot

    def trace(snapshot, _seed):
        assert snapshot == instructions
        seen = {"tail C5 into e": {(15, 0)}, "tail restore lazy": {(8, 0)}}
        placement = {label: Counter({"alu": 1}) for label in seen}
        return len(snapshot), seen, placement, Counter({"alu": 2}), Counter()

    monkeypatch.setattr(type(tape), "read_bytes", replace_after_read)
    monkeypatch.setattr(public_hash_trace, "trace", trace)
    monkeypatch.setattr(certificate, "PACKED_DIGEST", digest)
    result = certificate.tape_census(tape)

    assert reads == [tape]
    assert result["source_sha256"] == digest
    assert result["cycles"] == 1
    assert sum(result["repair_lanes_by_round"]) == 2
