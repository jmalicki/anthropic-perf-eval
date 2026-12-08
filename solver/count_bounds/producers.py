"""Materialisers: how a site kind's encodings reach the compiler (interface spec section 7).

``MATERIALISERS[kind]`` turns per-site encoding facts into the scheduler's
``CpsatTuning.choice_restrictions`` JSON. The compiler then schedules, allocates and lowers the
kernel as usual. Stage 2 cycles or addresses are never spliced into a kernel. A kind without a
materialiser can be described to Stage 1 but never restricted: ``to_scheduler`` raises.

No OR-Tools import here: this module is loaded by the generator next to scheduler_rs.
"""

from __future__ import annotations


def _select_choice(fix_not, rows):
    for encs in fix_not.values():
        for e in encs:
            if e not in ("vselect", "fma"):
                raise ValueError(f"SelectChoice has no encoding {e!r}")
    return fix_not, rows


def _const_choice(fix_not, rows):
    for enc in [e for encs in fix_not.values() for e in encs] + [row["enc"] for row in rows]:
        if enc not in ("load", "add_imm"):
            raise ValueError(f"ConstChoice has no materialisable encoding {enc!r}")
    return fix_not, rows


MATERIALISERS = {"select_choice": _select_choice, "const_choice": _const_choice}


def to_scheduler(cert):
    """``choice_restrictions`` for the scheduler from a FULL-PROGRAM certificate (pipeline.py).

    Refuses a window certificate (pinned boundary: it may never constrain the full kernel), a refused
    or contradicted certificate, and any site whose kind has no materialiser."""
    if "refused" in cert or "contradiction" in cert:
        raise ValueError("certificate is refused or contradicted: nothing to apply")
    if "program" not in cert or "PINNED" in (cert.get("scope") or ""):
        raise ValueError("only a full-program certificate (no window, no pins) may restrict the full-kernel model")
    kinds = cert["program"]["kinds"]
    restr = cert.get("restrictions") or {}
    fix_not, rows = {}, []
    for site, encs in (restr.get("fix_not") or {}).items():
        fix_not.setdefault(kinds.get(site), {})[site] = encs
    for row in restr.get("count_rows") or []:
        ks = {kinds.get(s) for s in row["sites"]}
        if len(ks) != 1:
            raise ValueError(f"count row {row.get('name')} spans site kinds {ks}")
        rows.append((ks.pop(), row))
    out_fix, out_rows = {}, []
    for kind in sorted(set(fix_not) | {k for k, _ in rows}, key=str):
        if kind not in MATERIALISERS:
            raise ValueError(f"no materialiser for site kind {kind!r}")
        f, r = MATERIALISERS[kind](fix_not.get(kind, {}), [row for k, row in rows if k == kind])
        out_fix.update(f)
        out_rows += r
    out = {}
    if out_fix:
        out["fix_not"] = out_fix
    if out_rows:
        out["count_rows"] = [{k: row[k] for k in ("name", "sites", "enc", "lo", "hi") if k in row} for row in out_rows]
    out["certified"] = True
    out["scope"] = (
        f"{cert.get('scope')}; instance sha256 {cert.get('instance_sha256')}; "
        f"U={cert.get('U')} ({cert.get('U_source')})"
    )
    return out


def force_vector(kinds, encoding):
    """Restrictions forcing a complete encoding vector (oracle enumeration, not a certified run):
    every other encoding of every site is forbidden."""
    alts = {"select_choice": ("vselect", "fma")}
    fix_not = {}
    for site, enc in encoding.items():
        kind = kinds[site]
        if kind not in alts:
            raise ValueError(f"no complete-vector forcing for site kind {kind!r}")
        fix_not[site] = [e for e in alts[kind] if e != enc]
    return {"fix_not": fix_not, "scope": "manual forcing of a complete encoding vector (oracle, not certified)"}
