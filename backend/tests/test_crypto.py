import pytest

from exhibition_assistant.auth.crypto import Sealer, SealError

MASTER_KEY = bytes(range(32))


def test_a_sealed_value_opens_with_the_same_purpose_and_context() -> None:
    sealer = Sealer(MASTER_KEY, "session-tokens")

    sealed = sealer.seal(b"refresh token", b"session-1")

    assert sealer.open(sealed, b"session-1") == b"refresh token"
    assert b"refresh token" not in sealed


def test_sealing_twice_gives_different_ciphertexts() -> None:
    sealer = Sealer(MASTER_KEY, "session-tokens")

    assert sealer.seal(b"same") != sealer.seal(b"same")


def test_a_value_sealed_for_one_purpose_cannot_be_opened_for_another() -> None:
    sealed = Sealer(MASTER_KEY, "login-transaction").seal(b"state")

    with pytest.raises(SealError):
        Sealer(MASTER_KEY, "session-tokens").open(sealed)


def test_a_value_is_bound_to_its_context() -> None:
    sealer = Sealer(MASTER_KEY, "session-tokens")
    sealed = sealer.seal(b"tokens of session 1", b"session-1")

    with pytest.raises(SealError):
        sealer.open(sealed, b"session-2")


def test_another_master_key_cannot_open_a_value() -> None:
    sealed = Sealer(MASTER_KEY, "session-tokens").seal(b"secret")

    with pytest.raises(SealError):
        Sealer(bytes(32), "session-tokens").open(sealed)


@pytest.mark.parametrize("position", [0, 12, -1])
def test_a_changed_byte_is_detected(position: int) -> None:
    sealer = Sealer(MASTER_KEY, "session-tokens")
    sealed = bytearray(sealer.seal(b"secret"))
    sealed[position] ^= 0x01

    with pytest.raises(SealError):
        sealer.open(bytes(sealed))


@pytest.mark.parametrize("sealed", [b"", b"short", bytes(12)])
def test_a_value_too_short_to_be_sealed_is_refused(sealed: bytes) -> None:
    with pytest.raises(SealError):
        Sealer(MASTER_KEY, "session-tokens").open(sealed)


def test_text_sealing_round_trips_and_refuses_garbage() -> None:
    sealer = Sealer(MASTER_KEY, "login-transaction")

    sealed = sealer.seal_text(b'{"state": "abc"}')

    assert sealer.open_text(sealed) == b'{"state": "abc"}'
    for garbage in ["", "not base64!", "ünïcode", sealed[:-4] + "AAAA"]:
        with pytest.raises(SealError):
            sealer.open_text(garbage)


def test_a_short_master_key_is_refused() -> None:
    with pytest.raises(ValueError, match="at least 32 bytes"):
        Sealer(bytes(31), "session-tokens")
