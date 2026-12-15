"""Authenticated encryption for values the server keeps but nobody else may read or change.

One master key (a Docker secret) yields a separate AES-256-GCM key per purpose through HKDF, so
a value sealed for one purpose can never be opened as another.
"""

import base64
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MIN_KEY_BYTES = 32
NONCE_BYTES = 12


class SealError(ValueError):
    """The value was not sealed with this key, purpose and context, or it was changed."""


class Sealer:
    def __init__(self, master_key: bytes, purpose: str) -> None:
        if len(master_key) < MIN_KEY_BYTES:
            msg = f"the master key must have at least {MIN_KEY_BYTES} bytes"
            raise ValueError(msg)
        key = HKDF(
            algorithm=hashes.SHA256(), length=32, salt=None, info=purpose.encode("utf-8")
        ).derive(master_key)
        self._aead = AESGCM(key)

    def seal(self, plaintext: bytes, context: bytes = b"") -> bytes:
        """Encrypt and authenticate ``plaintext``; ``context`` must match when opening."""
        nonce = os.urandom(NONCE_BYTES)
        return nonce + self._aead.encrypt(nonce, plaintext, context)

    def open(self, sealed: bytes, context: bytes = b"") -> bytes:
        if len(sealed) <= NONCE_BYTES:
            raise SealError
        try:
            return self._aead.decrypt(sealed[:NONCE_BYTES], sealed[NONCE_BYTES:], context)
        except InvalidTag as error:
            raise SealError from error

    def seal_text(self, plaintext: bytes, context: bytes = b"") -> str:
        """Seal into unpadded URL-safe base64, which a cookie carries without quoting."""
        encoded = base64.urlsafe_b64encode(self.seal(plaintext, context))
        return encoded.rstrip(b"=").decode("ascii")

    def open_text(self, sealed: str, context: bytes = b"") -> bytes:
        try:
            padded = sealed.encode("ascii") + b"=" * (-len(sealed) % 4)
            raw = base64.b64decode(padded, altchars=b"-_", validate=True)
        except (ValueError, UnicodeEncodeError) as error:
            raise SealError from error
        return self.open(raw, context)
