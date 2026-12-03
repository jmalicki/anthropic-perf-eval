from itertools import product

import problem
from scripts.research.packed_d9_continuation import replay
from upstream.tests import frozen_problem


def test_paid_packed_carry_and_native_signed_bit_control():
    for model, pitch in product((frozen_problem, problem), (63, 64)):
        plain = replay(model, pitch, packed=False, live_bit=False)
        packed = replay(model, pitch, packed=True, live_bit=False)
        live_bit = replay(model, pitch, packed=True, live_bit=True)
        assert plain["body"] == packed["body"] == {"valu": 11, "flow": 3}
        assert live_bit["body"] == {"valu": 10, "flow": 3}
        assert plain["paths"] == packed["paths"] == live_bit["paths"] == 512
        assert packed["packet_load_slots"] == 24
        assert packed["raw_consumer_load_slots"] == 8
