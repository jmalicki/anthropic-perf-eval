import json

from z3 import BitVecs, Solver, unsat

word_modulus = 1 << 32
source_base, target_base, source_offset, target_offset, row, suffix = BitVecs(
    "source_base target_base source_offset target_offset row suffix", 32
)
variants = 0
for old_stride in range(1, 9):
    even = old_stride & -old_stride
    for stride in range(1, 9):
        for levels in (2, 3):
            span = 1 << levels
            numerator = stride * span
            if numerator % even:
                continue
            scale = ((numerator // even) * pow(old_stride // even, -1, word_modulus)) % word_modulus
            ptr = source_base + source_offset + old_stride * row
            want = target_base + target_offset + stride * (span * row + span - 1 - suffix)
            bias = target_base + target_offset + stride * (span - 1) - scale * (source_base + source_offset)
            got = scale * ptr + bias - stride * suffix
            solver = Solver()
            solver.add(got != want)
            assert solver.check() == unsat, (old_stride, stride, levels)
            variants += 1

gap = 2047
scale = (4 * pow(3, -1, word_modulus)) % word_modulus
predicted = (gap * scale) % word_modulus
true_p7 = source_base + 119 + 3 * row
bad_p7 = source_base + gap + 119 + 3 * row
r9_bias = source_base + target_offset + 3 - scale * (source_base + 119)
solver = Solver()
solver.add(scale * bad_p7 + r9_bias - suffix != scale * true_p7 + r9_bias - suffix + predicted)
assert solver.check() == unsat
print(
    json.dumps(
        dict(
            checked_geometries=variants,
            machine_word_bits=32,
            bad_r7_delta=gap,
            r9_scale=scale,
            predicted_r9_delta=predicted,
        )
    )
)
