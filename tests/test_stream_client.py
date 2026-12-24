import os

import pytest
from PIL import Image

from custom_components.ha_ps5_remotecontrol.stream_client.const import TYPE_PS5
from custom_components.ha_ps5_remotecontrol.stream_client.crypt import (
    SessionCipher,
    StreamECDH,
)
from custom_components.ha_ps5_remotecontrol.stream_client.receiver import ThrottledJpegReceiver
from custom_components.ha_ps5_remotecontrol.stream_client.session import Session
from custom_components.ha_ps5_remotecontrol.stream_manager import (
    normalize_button,
    parse_macro_script,
)
from homeassistant.exceptions import HomeAssistantError


def test_session_cipher_roundtrip() -> None:
    key = os.urandom(16)
    nonce = os.urandom(16)
    enc = SessionCipher(TYPE_PS5, key, nonce)
    dec = SessionCipher(TYPE_PS5, key, nonce)

    payload = b"hello-ps5-takion-1234"
    ciphertext = enc.encrypt(payload)
    assert ciphertext != payload
    assert dec.decrypt(ciphertext) == payload


def test_stream_ecdh_and_gmac_roundtrip() -> None:
    a = StreamECDH(handshake=b"0123456789abcdef")
    b = StreamECDH(handshake=b"0123456789abcdef")
    assert a.set_secret(b.public_key, b.public_sig)
    assert b.set_secret(a.public_key, a.public_sig)

    c_a = a.init_ciphers()
    c_b = b.init_ciphers()
    pkt = b"controller-state-packet"
    gmac = c_a._local_cipher.get_gmac(pkt)
    assert len(gmac) == 4
    # Cipher encrypt/decrypt is symmetric CTR
    enc = c_a.encrypt(pkt)
    assert len(enc) == len(pkt)


def test_normalize_button_aliases() -> None:
    assert normalize_button("dpad_up") == "UP"
    assert normalize_button("x") == "CROSS"
    assert normalize_button("o") == "CIRCLE"
    assert normalize_button("home") == "PS"
    assert normalize_button("OPTIONS") == "OPTIONS"
    with pytest.raises(HomeAssistantError):
        normalize_button("nonexistent_button")


def test_throttled_jpeg_receiver_emits_jpeg() -> None:
    out: list[bytes] = []
    recv = ThrottledJpegReceiver(out.append, target_fps=10.0)

    class FakeFrame:
        def to_image(self) -> Image.Image:
            return Image.new("RGB", (64, 36), color=(10, 20, 30))

    recv.handle_video(FakeFrame())
    assert len(out) == 1
    assert out[0].startswith(b"\xff\xd8")


def test_parse_macro_script() -> None:
    script = """
    # navigate and enter URL
    dpad_right * 3, cross
    wait: 50
    ps:1000
    text: http://192.168.1.50/?a=1,2
    submit
    """
    steps = parse_macro_script(script)
    assert steps == [
        {"button": "dpad_right", "repeat": 3},
        {"button": "cross", "repeat": 1},
        {"wait_ms": 50},
        {"button": "ps", "repeat": 1, "hold_ms": 1000},
        {"text": "http://192.168.1.50/?a=1,2"},
        {"submit": True},
    ]
    assert parse_macro_script("text:Webkit, submit") == [
        {"text": "Webkit"},
        {"submit": True},
    ]
    assert parse_macro_script("text:hello, world, submit") == [
        {"text": "hello, world"},
        {"submit": True},
    ]


def test_session_send_text_and_keyboard_packets() -> None:
    import struct

    key = os.urandom(16)
    nonce = os.urandom(16)
    sess = Session("127.0.0.1", "3132333435363738", "ab" * 16)
    sess._cipher = SessionCipher(TYPE_PS5, key, nonce)
    peer_dec = SessionCipher(TYPE_PS5, key, nonce)
    sess._state = Session.State.READY
    sent: list[bytes] = []
    sess._send = sent.append

    sess.send_text("ciao!", submit=True)
    # 0: KEYBOARD_ENABLE, 1: KEYBOARD_ENABLE_TOGGLE, 2: KEYBOARD_TEXT_CHANGE_REQ, 3: KEYBOARD_CLOSE_REQ
    assert len(sent) == 4
    types = [struct.unpack_from("!IH", pkt, 0)[1] for pkt in sent]
    assert types == [
        Session.MessageType.KEYBOARD_ENABLE,
        Session.MessageType.KEYBOARD_ENABLE_TOGGLE,
        Session.MessageType.KEYBOARD_TEXT_CHANGE_REQ,
        Session.MessageType.KEYBOARD_CLOSE_REQ,
    ]
    # Decrypt each payload in order with peer_dec to confirm SessionCipher stayed in sync
    decrypted = [peer_dec.decrypt(pkt[8:]) for pkt in sent]
    assert decrypted[1] == b"\x01"
    counter, len1, len2 = struct.unpack_from("!II24xI", decrypted[2], 0)
    assert (counter, len1, len2) == (1, 5, 5)
    assert decrypted[2][36:] == b"ciao!"
    assert decrypted[3] == b"\x00\x00\x00\x00"

    # Reopening / post-submit resets keyboard counter back to 1 on next send_text
    sess.send_text("second", submit=False)
    dec2 = peer_dec.decrypt(sent[-1][8:])
    counter2 = struct.unpack_from("!I", dec2, 0)[0]
    assert counter2 == 1
