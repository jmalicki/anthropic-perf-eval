from scripts.origin_choice import choose


def test_independent_compilations_and_tie_fallback():
    calls = []

    def builder(**kwargs):
        calls.append(kwargs)
        if "origin_certificate_json" in kwargs:
            return ["candidate"], {"cycles": 7, "peak_live": 11}
        return ["original"], {"cycles": 7, "peak_live": 12}

    tape, _, receipt = choose(builder, {"use_cpsat": False}, "proof")
    assert tape == ["candidate"] and receipt["selected"] == "narrowed"
    assert calls == [
        {"use_cpsat": False},
        {
            "use_cpsat": False,
            "origin_certificate_json": "proof",
            "origin_speculative": True,
        },
    ]

    def tied(**kwargs):
        return [kwargs.get("origin_certificate_json", "original")], {
            "cycles": 7,
            "peak_live": 12,
        }

    assert choose(tied, {}, "proof")[2]["selected"] == "original"


def test_candidate_refusal_keeps_original_and_reports_reason():
    def builder(**kwargs):
        if "origin_certificate_json" in kwargs:
            raise ValueError("stale witness")
        return [], {"cycles": 2, "peak_live": 3}

    _, _, receipt = choose(builder, {}, "proof")
    assert (
        receipt["selected"] == "original"
        and "stale witness" in receipt["candidate_error"]
    )

    for kwargs in (
        {"output_json": "result.json"},
        {"origin_certificate_json": "prior"},
        {"origin_speculative": True},
    ):
        try:
            choose(builder, kwargs, "proof")
        except ValueError:
            pass
        else:
            raise AssertionError("accepted an unsafe comparison input")


def test_cli_passes_exact_certificate_bytes_and_records_digest(tmp_path):
    import hashlib
    import json

    from kernel_build_args import args_to_build_kwargs

    path = tmp_path / "origin.json"
    raw = b'{"displacements":[],"selected":[],"literals":[]}\n'
    path.write_bytes(raw)
    kwargs = args_to_build_kwargs(
        None, use_greedy=True, use_git_sha=False, origin_certificate=path
    )
    assert kwargs["origin_certificate_json"].encode() == raw
    assert (
        json.loads(kwargs["run_options_json"])["origin_certificate_sha256"]
        == hashlib.sha256(raw).hexdigest()
    )
