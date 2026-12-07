"""Check rejection of register-alias mutations at both edges of a joint R9 chain."""

from route_replay import Extra
from joint_d9 import rewrite


def example(mutation):
    hs = ["vselect", 32, 8, 16, 24]
    mid = ["+", 48, 40, 32]
    lo = ["-", 56, 48, 8]
    code = [
        {"load": [["const", 0, (-1538) & 0xFFFFFFFF], ["const", 1, (-1536) & 0xFFFFFFFF]]},
        {"valu": [["vbroadcast", 16, 0], ["vbroadcast", 24, 1]]},
        {"flow": [hs]},
    ]
    if mutation == "high":
        code.append({"alu": [["+", 35, 1, 1]]})
    code.append({"valu": [mid]})
    if mutation == "mid":
        code.append({"valu": [["vbroadcast", 48, 1]]})
    if mutation == "reader":
        code.append({"alu": [["+", 64, 52, 1]]})
    if mutation == "bit":
        code.append({"valu": [["vbroadcast", 8, 1]]})
    if mutation == "palette":
        code[0]["load"][0][2] = 0
    return [*code, {"valu": [lo]}], [(hs, mid, lo)]


def main():
    for mutation, message in [
        ("valid", None),
        ("high", "wrong reaching high"),
        ("mid", "wrong reaching intermediate"),
        ("reader", "another reader"),
        ("bit", "Boolean or palette"),
        ("palette", "Boolean or palette"),
    ]:
        code, groups = example(mutation)
        try:
            rewrite(code, Extra(), groups)
        except ValueError as exc:
            if not message or message not in str(exc):
                raise
        else:
            if message:
                raise ValueError(f"unexpected acceptance of {mutation}")


if __name__ == "__main__":
    main()
