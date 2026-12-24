"""Cryptography helpers for Remote Play Takion sessions using `cryptography`."""

from __future__ import annotations

import hashlib
import hmac as std_hmac
import logging
import os
from struct import pack_into

from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.ciphers.modes import ECB
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

try:
    from cryptography.hazmat.decrepit.ciphers.modes import CFB
except ImportError:  # pragma: no cover - older cryptography fallback
    from cryptography.hazmat.primitives.ciphers.modes import CFB

from .const import TYPE_PS5
from .errors import CryptError
from .keys import HMAC_KEY_PS4, HMAC_KEY_PS5
from .util import from_b, log_bytes, strxor, to_b

_LOGGER = logging.getLogger(__name__)

GMAC_REFRESH_IV = 44910
GMAC_REFRESH_KEY_POS = 45000


def get_gmac_key(gmac_index: int, key: bytes, init_vector: bytes) -> bytes:
    """Return GMAC key."""
    gmac_index *= GMAC_REFRESH_IV
    out_array = counter_add(gmac_index, init_vector)
    out_key = b"".join([key, out_array])
    gcm = hashlib.sha256(out_key).digest()
    return strxor(gcm[0:16], gcm[16:])


def counter_add(counter: int, init_vector: bytes) -> bytes:
    """Increment little-endian IV by counter."""
    iv = bytearray(init_vector)
    for index, value in enumerate(iv):
        add = value + counter
        iv[index] = add & 0xFF
        if (counter := add >> 8) <= 0 or index >= 15:
            break
    return bytes(iv)


def get_base_key_iv(secret: bytes, handshake_key: bytes, index: int) -> tuple[bytes, bytes]:
    """Return Base Key and IV."""
    key_iv = b"".join([bytes([0x01, index, 0x00]), handshake_key, bytes([0x01, 0x00])])
    digest = std_hmac.new(secret, key_iv, hashlib.sha256).digest()
    return digest[0:16], digest[16:]


def get_gmac_tag(data: bytes, key: bytes, init_vector: bytes) -> bytes:
    """Return 4-byte GMAC tag of packet."""
    return AESGCM(key).encrypt(init_vector, b"", data)[:4]


def gen_iv_stream(buf: bytearray, init_vector: bytes, key_pos: int) -> None:
    """Pack buf with stream of incremented IVs."""
    length = len(buf)
    assert length % 16 == 0
    blocks = length // 16
    block_offset = (key_pos // 16) + 1
    current = 0
    for block in range(block_offset, blocks + block_offset):
        pack_into("!16s", buf, current, counter_add(block, init_vector))
        current += 16


def get_key_stream(key: bytes, init_vector: bytes, key_pos: int, data_len: int) -> bytes:
    """Return the minimum CTR Keystream at key position."""
    padding = key_pos % 16
    key_pos = key_pos - padding
    assert key_pos % 16 == 0
    key_stream_len = ((padding + data_len + 16 - 1) // 16) * 16

    key_stream = bytearray(key_stream_len)
    gen_iv_stream(key_stream, init_vector, key_pos)

    encryptor = Cipher(algorithms.AES(key), ECB()).encryptor()
    encrypted = encryptor.update(bytes(key_stream)) + encryptor.finalize()
    return encrypted[padding : padding + data_len]


def decrypt_encrypt(
    key: bytes, init_vector: bytes, key_pos: int, data: bytes, key_stream: bytes = b""
) -> bytes:
    """Return Decrypted or Encrypted packet."""
    if not key_stream:
        key_stream = get_key_stream(key, init_vector, key_pos, len(data))
    return strxor(data, key_stream)


class BaseCipher:
    """Base AES CTR Cipher allowing random access."""

    KEYSTREAM_LEN = 0x1000

    def __init__(self, handshake_key: bytes, secret: bytes) -> None:
        self.handshake_key = handshake_key
        self.secret = secret
        self._base_index = 0
        self.base_key: bytes | None = None
        self.base_gmac_key: bytes | None = None
        self.base_iv: bytes | None = None
        self.current_key: bytes | None = None
        self.index = 0
        self.keystreams: list[tuple[int, bytes]] = []
        self.keystream_index = 0

    def _init_cipher(self) -> None:
        self.base_key, self.base_iv = get_base_key_iv(
            self.secret, self.handshake_key, self._base_index
        )
        self.current_key = self.base_gmac_key = get_gmac_key(
            self.index, self.base_key, self.base_iv
        )
        self._next_key_stream()

    def _next_key_stream(self) -> None:
        while len(self.keystreams) < 3:
            key_pos = self.keystream_index * BaseCipher.KEYSTREAM_LEN
            key_stream = get_key_stream(
                self.base_key, self.base_iv, key_pos, BaseCipher.KEYSTREAM_LEN
            )
            self.keystreams.append((self.keystream_index, key_stream))
            self.keystream_index += 1

    def get_key_stream(self, key_pos: int, data_len: int) -> bytes:
        """Return required key stream."""
        self._next_key_stream()
        for index, key_stream in enumerate(self.keystreams):
            ks_index = key_stream[0]
            if key_pos // BaseCipher.KEYSTREAM_LEN > ks_index:
                self.keystreams.pop(index)
            else:
                break
        key_stream = b""
        if self.keystreams:
            start_pos = key_pos % BaseCipher.KEYSTREAM_LEN
            requires_additional = start_pos + data_len > BaseCipher.KEYSTREAM_LEN
            end_pos = (key_pos + data_len) % BaseCipher.KEYSTREAM_LEN
            if requires_additional:
                if len(self.keystreams) < 2:
                    return key_stream
                end_pos = data_len - (BaseCipher.KEYSTREAM_LEN - start_pos)
                key_stream = self.keystreams.pop(0)[1][start_pos:]
                key_stream += self.keystreams[0][1][:end_pos]
            else:
                key_stream = self.keystreams[0][1][start_pos:end_pos]
        return key_stream

    def gen_new_key(self) -> bytes:
        """Generate new GMAC Key."""
        if self.base_gmac_key is None:
            raise CryptError("Base GMAC Key is None")
        self.current_key = get_gmac_key(self.index, self.base_gmac_key, self.base_iv)
        return self.current_key

    def get_gmac(self, data: bytes, key_pos: int) -> bytes:
        """Get GMAC tag of packet."""
        init_vector = counter_add(key_pos // 16, self.base_iv)
        index = (key_pos - 1) // GMAC_REFRESH_KEY_POS if key_pos > 0 else 0
        if index > self.index:
            self.index = index
            key = self.gen_new_key()
        elif index < self.index:
            key = get_gmac_key(index, self.base_key, self.base_iv)
        else:
            key = self.current_key
        return get_gmac_tag(data, key, init_vector)


class RemoteCipher(BaseCipher):
    """Cipher for receiving packets."""

    def __init__(self, handshake_key: bytes, secret: bytes) -> None:
        super().__init__(handshake_key, secret)
        self._base_index = 3
        self.name = "Remote"
        self._init_cipher()

    def decrypt(self, data: bytes, key_pos: int) -> bytes:
        """Decrypt data."""
        key_stream = self.get_key_stream(key_pos, len(data))
        return decrypt_encrypt(self.base_key, self.base_iv, key_pos, data, key_stream)

    def verify_gmac(self, data: bytes, key_pos: int, gmac: bytes) -> bool:
        """Verify GMAC."""
        tag = self.get_gmac(data, key_pos)
        verified = tag == gmac
        if not verified:
            _LOGGER.debug("GMAC Mismatch: Expected %s, RECV: %s", tag.hex(), gmac.hex())
        return verified


class LocalCipher(BaseCipher):
    """Cipher for sending packets."""

    def __init__(self, handshake_key: bytes, secret: bytes) -> None:
        super().__init__(handshake_key, secret)
        self._base_index = 2
        self.name = "Local"
        self._key_pos = 0
        self._init_cipher()

    def get_gmac(self, data: bytes) -> bytes:  # type: ignore[override]
        """Return GMAC Tag."""
        return super().get_gmac(data, self.key_pos)

    def encrypt(self, data: bytes) -> bytes:
        """Encrypt data using key stream."""
        key_stream = self.get_key_stream(self.key_pos, len(data))
        return decrypt_encrypt(
            self.base_key, self.base_iv, self.key_pos, data, key_stream
        )

    def advance_key_pos(self, advance_by: int) -> None:
        """Advance key pos by data length."""
        self._key_pos += advance_by

    @property
    def key_pos(self) -> int:
        """Return Key Pos."""
        return self._key_pos


class StreamCipher:
    """Collection of Local and Remote Ciphers."""

    def __init__(self, handshake_key: bytes, secret: bytes) -> None:
        self._local_cipher = LocalCipher(handshake_key, secret)
        self._remote_cipher = RemoteCipher(handshake_key, secret)
        self._handshake_key = handshake_key
        self._secret = secret

    def encrypt(self, data: bytes) -> bytes:
        return self._local_cipher.encrypt(data)

    def decrypt(self, data: bytes, key_pos: int) -> bytes:
        return self._remote_cipher.decrypt(data, key_pos)

    def get_gmac(self, data: bytes) -> bytes:
        return self._local_cipher.get_gmac(data)

    def verify_gmac(self, data: bytes, key_pos: int, gmac: bytes) -> bool:
        return self._remote_cipher.verify_gmac(data, key_pos, gmac)

    def advance_key_pos(self, advance_by: int) -> None:
        self._local_cipher.advance_key_pos(advance_by)

    @property
    def key_pos(self) -> int:
        return self._local_cipher.key_pos


def get_hmac(host_type: str, nonce: bytes) -> bytes:
    """Return HMAC for the IV."""
    key = HMAC_KEY_PS5 if host_type.upper() == TYPE_PS5 else HMAC_KEY_PS4
    return std_hmac.new(key, nonce, hashlib.sha256).digest()


def get_aes_iv(host_type: str, nonce: bytes, counter: int) -> bytes:
    """Get IV for AES Cipher as the truncated HMAC."""
    shift = 56
    suffix = bytearray(8)
    for index in range(8):
        suffix[index] = (counter >> shift) & 0xFF
        shift -= 8
    payload = b"".join([nonce, bytes(suffix)])
    return get_hmac(host_type, payload)[:16]


def get_cipher(host_type: str, key: bytes, nonce: bytes, counter: int = 0) -> Cipher:
    """Return an AES-CFB-128 Cipher."""
    init_vector = get_aes_iv(host_type, nonce, counter=counter)
    return Cipher(algorithms.AES(key), CFB(init_vector))


class SessionCipher:
    """AES CFB-128 Cipher pair."""

    def __init__(self, host_type: str, key: bytes, nonce: bytes, counter: int = 0) -> None:
        self._host_type = host_type
        self._key = key
        self._nonce = nonce
        self._enc_counter = counter
        self._dec_counter = counter

    def encrypt(self, msg: bytes, counter: int | None = None) -> bytes:
        """Return Encrypted Message."""
        ctr = self._enc_counter if counter is None else counter
        enc_ctx = get_cipher(self._host_type, self._key, self._nonce, ctr).encryptor()
        out = enc_ctx.update(msg) + enc_ctx.finalize()
        if counter is None:
            self._enc_counter += 1
        return out

    def decrypt(self, msg: bytes) -> bytes:
        """Return decrypted Message."""
        dec_ctx = get_cipher(
            self._host_type, self._key, self._nonce, self._dec_counter
        ).decryptor()
        out = dec_ctx.update(msg) + dec_ctx.finalize()
        self._dec_counter += 1
        return out

    @property
    def enc_counter(self) -> int:
        return self._enc_counter

    @property
    def dec_counter(self) -> int:
        return self._dec_counter


class StreamECDH:
    """ECDH Container for Stream."""

    @staticmethod
    def get_handshake_key(handshake: bytes | None = None) -> bytes:
        handshake_key = handshake or os.urandom(16)
        log_bytes("Handshake Key", handshake_key)
        return handshake_key

    @staticmethod
    def set_local_ec(key: bytes | None = None):
        key = key or os.urandom(32)
        private = from_b(key)
        return ec.derive_private_key(private, ec.SECP256K1(), default_backend())

    @staticmethod
    def set_private_key(local_ec) -> bytes:
        return to_b(local_ec.private_numbers().private_value, 32)

    @staticmethod
    def set_public_key(local_ec) -> bytes:
        return local_ec.public_key().public_bytes(
            Encoding.X962, PublicFormat.UncompressedPoint
        )

    @staticmethod
    def get_key_sig(handshake_key: bytes, public_key: bytes) -> bytes:
        return std_hmac.new(handshake_key, public_key, hashlib.sha256).digest()

    @staticmethod
    def get_secret(local_key, remote_key: bytes) -> bytes:
        remote_pub = ec.EllipticCurvePublicKey.from_encoded_point(
            ec.SECP256K1(), remote_key
        )
        secret = local_key.exchange(ec.ECDH(), remote_pub)
        log_bytes("Secret", secret)
        return secret

    def __init__(self, handshake: bytes | None = None, private_key: bytes | None = None) -> None:
        self.handshake_key = StreamECDH.get_handshake_key(handshake)
        self._local_ec = StreamECDH.set_local_ec(private_key)
        self._private_key = StreamECDH.set_private_key(self._local_ec)
        self.public_key = StreamECDH.set_public_key(self._local_ec)
        self.public_sig = StreamECDH.get_key_sig(self.handshake_key, self.public_key)
        self._secret: bytes | None = None
        self._remote_key: bytes | None = None
        self._remote_sig: bytes | None = None

    def _verify_remote_sig(self, remote_key: bytes, remote_sig: bytes) -> bool:
        expected = std_hmac.new(self.handshake_key, remote_key, hashlib.sha256).digest()
        if expected == remote_sig:
            _LOGGER.debug("Remote Signature Verified")
            return True
        _LOGGER.error("Remote Signature Invalid")
        return False

    def set_secret(self, remote_key: bytes, remote_sig: bytes) -> bool:
        if not self._verify_remote_sig(remote_key, remote_sig):
            return False
        self._remote_key = remote_key
        self._remote_sig = remote_sig
        self._secret = StreamECDH.get_secret(self._local_ec, remote_key)
        return True

    def init_ciphers(self) -> StreamCipher:
        return StreamCipher(self.handshake_key, self._secret)
