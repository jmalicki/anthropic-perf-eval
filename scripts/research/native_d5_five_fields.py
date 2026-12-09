"""Five-field experimental packet layout with two original VSTORE address tokens."""

from scripts.research import native_d5_one_anchor as one

PARAMS = (235, 5, 20, 30, -120, 50)
NEGATIVE_FOUR = None


def layout(params=PARAMS, banks=(7, 47, 71)):
    a, delta, first, second, left, right = params
    d3 = []
    for row in range(8):
        h = 7 - row
        d3.append(a + delta * (h >> 2) + (second if h & 2 else first) * (2 - (h & 1)))
    d5 = []
    for row in range(32):
        h = 3 - row % 4
        d5.append(d3[row // 4] + (right if h & 2 else left) * (2 - (h & 1)))
    return one.Layout(tuple(d3), tuple(d5), banks, fields=5)


def build(archive):
    return one.build(archive, layout=layout(), install_address_routes=False)


LAYOUT = layout()
