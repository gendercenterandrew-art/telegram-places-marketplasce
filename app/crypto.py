"""Authenticated encryption for child-bot tokens at rest (stdlib only).

Format: ``enc:v1:<base64(nonce || ciphertext || tag)>`` where the keystream
and tag are HMAC-SHA256 based (encrypt-then-MAC). The master key comes from
the TOKEN_ENCRYPTION_KEY environment variable and is never stored in the DB.
Generate one with:
    python3 -c "import secrets; print(secrets.token_urlsafe(48))"
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os

PREFIX = "enc:v1:"


class TokenEncryptionError(RuntimeError):
    pass


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = b""
    counter = 0
    while len(out) < length:
        out += hmac.new(key, nonce + counter.to_bytes(4, "big"),
                        hashlib.sha256).digest()
        counter += 1
    return out[:length]


class TokenCipher:
    def __init__(self, master_key: str):
        if not master_key or len(master_key) < 32:
            raise TokenEncryptionError(
                "TOKEN_ENCRYPTION_KEY is missing or too short (need 32+ chars). "
                "Generate one: python3 -c \"import secrets; "
                "print(secrets.token_urlsafe(48))\" and put it in .env. "
                "Child-bot tokens are never stored without it.")
        material = master_key.encode()
        self._enc_key = hmac.new(material, b"places-marketplace/token-enc/v1",
                                 hashlib.sha256).digest()
        self._mac_key = hmac.new(material, b"places-marketplace/token-mac/v1",
                                 hashlib.sha256).digest()

    @classmethod
    def from_env(cls, value: str = "") -> "TokenCipher | None":
        value = value or os.environ.get("TOKEN_ENCRYPTION_KEY", "")
        return cls(value) if value else None

    def encrypt(self, plaintext: str) -> str:
        if not plaintext:
            return ""
        data = plaintext.encode()
        nonce = os.urandom(16)
        stream = _keystream(self._enc_key, nonce, len(data))
        ciphertext = bytes(a ^ b for a, b in zip(data, stream))
        tag = hmac.new(self._mac_key, nonce + ciphertext,
                       hashlib.sha256).digest()
        return PREFIX + base64.urlsafe_b64encode(
            nonce + ciphertext + tag).decode()

    def decrypt(self, stored: str) -> str:
        if not stored:
            return ""
        if not is_encrypted(stored):
            raise TokenEncryptionError("stored token is not encrypted")
        try:
            raw = base64.urlsafe_b64decode(stored[len(PREFIX):].encode())
        except Exception as exc:
            raise TokenEncryptionError("stored token is corrupt") from exc
        if len(raw) < 16 + 32:
            raise TokenEncryptionError("stored token is corrupt")
        nonce, ciphertext, tag = raw[:16], raw[16:-32], raw[-32:]
        expected = hmac.new(self._mac_key, nonce + ciphertext,
                            hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected):
            raise TokenEncryptionError(
                "cannot decrypt child-bot token (wrong TOKEN_ENCRYPTION_KEY?)")
        stream = _keystream(self._enc_key, nonce, len(ciphertext))
        return bytes(a ^ b for a, b in zip(ciphertext, stream)).decode()


def is_encrypted(stored: str) -> bool:
    return bool(stored) and stored.startswith(PREFIX)
