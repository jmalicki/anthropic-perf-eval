from scripts.research.reuse_store_pointers import rewrite


def tape(*bundles):
    return {"forest_height": 6, "batch_size": 8, "rounds": 2, "instrs": list(bundles)}


def test_matching_adds_replace_every_store_address_use():
    src = tape(
        {"load": [["const", 11, 20]]},
        {"alu": [["+", 12, 11, 11]]},
        {"alu": [["+", 13, 11, 11]]},
        {"store": [["store", 13, 14]]},
        {"store": [["vstore", 13, 31]]},
    )
    out, stats = rewrite(src)
    assert stats == {"removed_address_adds": 1, "rewritten_stores": 2}
    assert [out["instrs"][i]["store"][0][1] for i in (3, 4)] == [12, 12]
    assert src["instrs"][2]["alu"]


def test_address_and_payload_uses_cannot_eliminate_the_same_word():
    src = tape(
        {"load": [["const", 11, 20]]},
        {"alu": [["+", 12, 11, 11]]},
        {"alu": [["+", 13, 11, 11]]},
        {"store": [["vstore", 13, 12]]},
    )
    assert rewrite(src) == (src, {"removed_address_adds": 0, "rewritten_stores": 0})


def test_only_both_header_equalities_authorize_an_alias():
    src = tape(
        {"load": [["const", 10, 4], ["const", 11, 7]]},
        {"load": [["load", 12, 10]]},
        {"alu": [["+", 13, 11, 0]]},
        {"store": [["store", 13, 40]]},
    )
    # The header word at address four is seven only under the frozen layout.
    # Scratch word 11 is a separate source that really equals seven on both.
    out, stats = rewrite(src, allow_any_producer=True)
    assert stats["removed_address_adds"] == 1
    assert out["instrs"][3]["store"][0][1] == 11

    # Reuse from address 11 is no longer possible when that word changes.
    src["instrs"][2]["load"] = [["const", 11, 99]]
    assert rewrite(src, allow_any_producer=True)[1]["removed_address_adds"] == 0


def test_rewritten_and_empty_normalized_tapes_preserve_parent_receipt_only_in_report():
    from scripts.research.physical_operand_sharing import instruction_sha

    for src in (
        tape(
            {"load": [["const", 11, 20]]},
            {"alu": [["+", 12, 11, 11]]},
            {"alu": [["+", 13, 11, 11]]},
            {"store": [["store", 13, 41]]},
        ),
        tape({"alu": [], "load": [["const", 10, 1]]}),
    ):
        old = instruction_sha(src)
        src["physical_postpass"] = {"result_instruction_sha256": old}
        result, report = rewrite(src)
        assert "physical_postpass" not in result
        assert report["parent_physical_postpass"] == src["physical_postpass"]
        assert report["parent_instruction_sha256"] == old
        assert report["result_instruction_sha256"] == instruction_sha(result) != old
