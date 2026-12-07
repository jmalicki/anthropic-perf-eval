"""Find exclusive three-bit addresses with an existing high-bit bias in native SSA."""

import argparse
import json
from pathlib import Path

from scripts.address_forms_producer import match_sites


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("--forms", type=Path, required=True)
    parser.add_argument("--sites", type=Path, required=True)
    args = parser.parse_args()
    source = json.loads(args.ssa.read_text())
    sites = [site for site in match_sites(source) if site["offsets"][2] is not None]
    # These keys are used only for the reproducer, to request the native
    # form on the exact same ordinary SSA. They play no role in recognition.
    forms = {f"v{site['dest']}": "c" for site in sites}
    if len(forms) != len(sites):
        raise ValueError("two witnesses name the same SSA output")
    args.forms.write_text(json.dumps(forms, indent=2, sort_keys=True) + "\n")
    args.sites.write_text(json.dumps(sites, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
