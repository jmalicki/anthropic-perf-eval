import pytest

from scripts.research import frozen_packet_strong_frame as composition


@pytest.mark.parametrize("error_type", [composition.frame.ScratchClobber, composition.frame.FrameError])
def test_composition_retries_only_a_scratch_clobber(monkeypatch, error_type):
    frame = composition.frame
    attempts = []

    def construct(*args, **homes):
        attempts.append(homes)
        return frame.FramedSchedule([], [], {}, [])

    def verify(*args, **homes):
        if len(attempts) == 1:
            raise error_type("first frame failed verification")
        assert homes["spilled_homes"].start == attempts[0]["scratch_size"]
        assert len(homes["spilled_homes"]) == len(frame.SPILLED[5:])

    monkeypatch.setattr(frame, "prove_envelope", lambda _: ([], {}, None, None))
    monkeypatch.setattr(frame, "construct", construct)
    monkeypatch.setattr(frame, "verify", verify)
    monkeypatch.setattr(composition, "_color", lambda *_: ([], {}))
    body = composition.CertifiedBody([], {}, ())

    if error_type is frame.ScratchClobber:
        composition.compose_certified(body)
        assert len(attempts) == 2
    else:
        with pytest.raises(frame.FrameError, match="first frame failed verification"):
            composition.compose_certified(body)
        assert len(attempts) == 1
