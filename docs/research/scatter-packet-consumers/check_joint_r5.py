"""Exercise source and arithmetic preconditions of the R5 palette reuse."""

from joint_r5 import rewrite
from route_replay import Extra


def exercise(mutation):
    zero, one, comp_zero, comp_one, weight = 16, 24, 32, 40, 48
    ref0 = ["vselect", 64, 8, comp_zero, zero]
    ref1 = ["vselect", 72, 8, comp_one, one]
    hi = ["vselect", 80, 8, one, zero]
    mid = ["multiply_add", 88, 56, 56, 80]
    low = ["multiply_add", 96, 8, weight, 88]
    values = [10, 14, 6, 10, 0xFFFFFFFC]
    if mutation == "pair":
        values[2] = 9
    if mutation == "weight":
        values[4] = 1
    code = [{"load": [["const", j, values[j]] for j in range(i, min(i + 2, 5))]} for i in (0, 2, 4)]
    code.extend(
        [
            {"valu": [["vbroadcast", r, i] for i, r in enumerate((zero, one, comp_zero, comp_one, weight))]},
            {"flow": [ref0]},
            {"flow": [ref1]},
            {"flow": [hi]},
        ]
    )
    if mutation == "high":
        code.append({"alu": [["+", 81, 0, 0]]})
    code.append({"valu": [mid]})
    if mutation == "late":
        code.append({"valu": [["vbroadcast", 88, 0]]})
    if mutation == "reader":
        code.append({"alu": [["+", 105, 91, 1]]})
    code.append({"valu": [low]})
    return rewrite(code, Extra(), [ref0, ref1], [[hi, mid, low]], [])


def main():
    for case, text in [
        ("valid", None),
        ("pair", "unproved complementary"),
        ("weight", "digit weight"),
        ("high", "intermediate reaching"),
        ("late", "intermediate reaching"),
        ("reader", "other R5 intermediate"),
    ]:
        try:
            exercise(case)
        except ValueError as e:
            if not text or text not in str(e):
                raise
        else:
            if text:
                raise ValueError(f"accepted mutation {case}")


if __name__ == "__main__":
    main()
