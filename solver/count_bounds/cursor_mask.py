"""Recover physical record cursors using a conditional bitwise mask."""

from dataclasses import dataclass

WORD = (1 << 32) - 1


@dataclass(frozen=True)
class CursorMask:
    opcode: str
    masks: tuple[int, ...]

    def apply(self, word, arm):
        word &= WORD
        mask = self.masks[arm]
        return word | mask if self.opcode == "|" else word & mask


def cursor_masks(rows):
    """Find every supported opcode and a mask per arm on the complete finite domain.

    Each row contains an input cursor and the desired output cursor for each arm.
    Callers supply proven reachable rows from one memory version. All arms must
    use the same opcode so that selecting the mask needs one bitwise instruction.
    """
    rows = tuple((x & WORD, tuple(y & WORD for y in arms)) for x, arms in rows)
    if not rows:
        return ()
    n = len(rows[0][1])
    if not n or any(len(targets) != n for _, targets in rows):
        raise ValueError("a target for every arm is required in every row")
    result = []
    for opcode in ("|", "&"):
        masks = [0 if opcode == "|" else WORD] * n
        for x, targets in rows:
            for j, y in enumerate(targets):
                if opcode == "|":
                    masks[j] |= y & ~x
                else:
                    masks[j] &= ~(x & ~y)
        fit = CursorMask(opcode, tuple(masks))
        if all(fit.apply(x, i) == y for x, targets in rows for i, y in enumerate(targets)):
            result.append(fit)
    return tuple(result)
