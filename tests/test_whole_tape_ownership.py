from collections import defaultdict
from types import SimpleNamespace

from scripts.research.whole_tape_ownership import encode_membership, native_marginal, site_digest


def test_factored_membership_preserves_the_selected_issue_sets():
    a = (0, "load", 0)
    b = (1, "alu", 0)
    c = (3, "flow", 0)
    expected = [{a}, {b}, {a, b, c}]
    rows = [{"selected": sorted(issues)} for issues in expected]
    groups = encode_membership(rows, "selected")
    for index, issues in enumerate(expected):
        expanded = {site for row in groups if int(row["mask"], 16) >> index & 1
                    for site in row["issues"]}
        assert expanded == issues
        assert site_digest(expanded) == site_digest(issues)


def test_marginal_cut_cannot_release_a_provider_with_a_kept_nonport_user():
    a = (0, "load", 0)
    b = (1, "alu", 0)
    outside = (2, "alu", 0)
    output = (*b, 0)
    ledger = SimpleNamespace(
        roots={"prefix34": {output}},
        ownership={a: {"prefix34"}, b: {"prefix34", "deep5_9"}},
    )
    users = defaultdict(set, {a: {b}, b: {outside}})
    port_users = defaultdict(set, {b: {output}})
    indexed = ({a, b}, users, port_users)
    assert native_marginal(ledger, ("prefix34",), set(), indexed) == set()
    assert native_marginal(ledger, ("prefix34",), {outside}, indexed) == {a, b}
