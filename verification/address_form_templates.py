"""Z3: every catalog alternative computes base + s*(4*b0 + 2*b1 + b2) modulo 2^32.

Proved for all 32-bit base and stride s and all Boolean bits (0/1 words, the output of
x & 1), using the machine semantics vselect(c, a, b) = c != 0 ? a : b and
multiply_add(a, b, c) = a*b + c (mod 2^32). The offsets are the scalars base + 2*k*s
(materialised as base - |2ks| or base + |2ks|; the same word mod 2^32), broadcast per lane.
Because each alternative writes the same 32-bit word into the same destination VReg,
every reader (the eight VLOAD lanes and the downstream carry multiply_add, and any later
arithmetic) sees an identical value. Base is symbolic, so the identity holds for every
header layout (7- or 8-word): the header only changes the loaded base scalar.
UNSAT of the negation = proved.
"""

import z3

W = 32


def check(name, lhs, rhs, pre):
    s = z3.Solver()
    s.add(*pre)
    s.add(lhs != rhs)
    r = s.check()
    print(f"{name}: {'PROVED' if r == z3.unsat else 'FAILED ' + str(s.model())}")
    return r == z3.unsat


def main():
    base, s, b0, b1, b2, k = z3.BitVecs("base s b0 b1 b2 k", W)
    pre = [z3.Or(b == 0, b == 1) for b in (b0, b1, b2)]
    sel = lambda c, a, b: z3.If(c != 0, a, b)
    two, three = z3.BitVecVal(2, W), z3.BitVecVal(3, W)
    canon = base + s * (4 * b0 + 2 * b1 + b2)
    off = lambda kk: base + 2 * kk * s
    ok = True
    # (a) the two 902 covers, as found in the graph (discover.py checks P exhaustively too)
    q2_sel = sel(b0, sel(b1, three, two), b1)
    ok &= check("a/select-form", (q2_sel * two + b2) * s + base, canon, pre)
    q2_fma = b0 * two + b1
    ok &= check("a/fma-form", (q2_fma * two + b2) * s + base, canon, pre)
    # (b) three selects of shared offsets + one multiply_add
    low = sel(b1, off(1), off(0))
    high = sel(b1, off(3), off(2))
    ok &= check("b/3sel+1fma", b2 * s + sel(b0, high, low), canon, pre)
    # (c) one select + two multiply_adds (t = 2*b1 + b2 reuses the vector 2 and the stride)
    t = b1 * two + b2
    ok &= check("c/1sel+2fma", t * s + sel(b0, off(2), off(0)), canon, pre)
    # Complete offset tree uses the oldest ready bit in four independent first-level choices.
    left = [sel(b0, base + (4 + i) * s, base + i * s) for i in range(4)]
    full = sel(b2, sel(b1, left[3], left[1]), sel(b1, left[2], left[0]))
    for bits in range(8):
        binding = [(bit, z3.BitVecVal((bits >> n) & 1, W)) for bit, n in ((b0, 2), (b1, 1), (b2, 0))]
        ok &= check(f"d/7sel-bits-{bits}", z3.substitute(full, *binding), z3.substitute(canon, *binding), [])
    # offset materialisation: base - m == base + 2ks whenever m == -(2ks) mod 2^32
    m = z3.BitVec("m", W)
    ok &= check("offset base-m", base - m, off(k), [m == -(2 * k * s)])
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
