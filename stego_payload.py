"""
Shared payload format and encryption for the 2PAC embedders.

Every embedder (LSB, RDH, DCT) hides the same framed payload::

    MAGIC (4 B) | flag (1 B) | length (4 B, little-endian) | checksum (8 B) | body

``flag`` says how ``body`` is protected:

* ``0`` – plain UTF-8 text
* ``1`` – legacy repeating-key XOR (read-only; kept so old images still open)
* ``2`` – AES-256-GCM, key derived from the password with Argon2id

The AES-GCM body is self-describing so the KDF cost can be raised later
without breaking old images::

    version (1) | t_cost (1) | log2(m_cost KiB) (1) | lanes (1) | salt (16) | nonce (12) | ciphertext+tag

Unlike the old XOR scheme, a wrong password is *detected* (the GCM tag
fails) instead of silently returning garbage.
"""

from __future__ import annotations

import hashlib
import os
import struct
from typing import Optional, Tuple

FLAG_PLAIN = 0
FLAG_XOR_LEGACY = 1
FLAG_AEAD = 2

HEADER_BYTES = 4 + 1 + 4 + 8  # magic + flag + length + checksum = 17
HEADER_BITS = HEADER_BYTES * 8

_AEAD_VERSION = 1
_SALT_LEN = 16
_NONCE_LEN = 12
_TAG_LEN = 16
_AEAD_PREFIX = 4 + _SALT_LEN + _NONCE_LEN
AEAD_OVERHEAD = _AEAD_PREFIX + _TAG_LEN  # 48 bytes

# RFC 9106 "second recommended" Argon2id profile: t=3, m=64 MiB, p=4.
_T_COST = 3
_M_COST_LOG2 = 16  # 2**16 KiB = 64 MiB
_LANES = 4
# Upper bounds accepted when decrypting (see decrypt()).
_MAX_T_COST = 4
_MAX_M_COST_LOG2 = 17  # 128 MiB
_MAX_LANES = 8
_AAD = b'2PAC-AEAD-v1'

_SCATTER_SALT = b'2PAC-scatter-v2!'  # fixed: extraction must rebuild the order
_LEGACY_SCATTER_DEFAULT = '2pac-default-scatter'


class PayloadError(Exception):
    """Raised when a payload cannot be decoded (bad password, corrupt data)."""


# ----------------------------------------------------------------------
# Key derivation / encryption
# ----------------------------------------------------------------------

def _argon2id(password: str, salt: bytes, t_cost: int, m_cost_log2: int,
              lanes: int, length: int = 32) -> bytes:
    from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

    kdf = Argon2id(
        salt=salt,
        length=length,
        iterations=t_cost,
        lanes=lanes,
        memory_cost=1 << m_cost_log2,
    )
    return kdf.derive(password.encode('utf-8'))


def encrypt(plaintext: bytes, password: str) -> bytes:
    """Encrypt with AES-256-GCM using an Argon2id-derived key."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = os.urandom(_SALT_LEN)
    nonce = os.urandom(_NONCE_LEN)
    key = _argon2id(password, salt, _T_COST, _M_COST_LOG2, _LANES)
    prefix = bytes([_AEAD_VERSION, _T_COST, _M_COST_LOG2, _LANES]) + salt + nonce
    return prefix + AESGCM(key).encrypt(nonce, plaintext, _AAD)


def decrypt(blob: bytes, password: str) -> bytes:
    """Decrypt a blob produced by :func:`encrypt`. Raises PayloadError."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if len(blob) < AEAD_OVERHEAD:
        raise PayloadError("Encrypted payload is truncated")
    version, t_cost, m_log2, lanes = blob[0], blob[1], blob[2], blob[3]
    if version != _AEAD_VERSION:
        raise PayloadError(f"Unsupported encryption version {version}")
    # A crafted image could ask for huge Argon2 costs (memory/CPU exhaustion,
    # e.g. in the public web app). Accept only a small margin above what
    # encrypt() writes.
    if not (1 <= t_cost <= _MAX_T_COST and 10 <= m_log2 <= _MAX_M_COST_LOG2
            and 1 <= lanes <= _MAX_LANES):
        raise PayloadError("Invalid key-derivation parameters in payload")
    salt = blob[4:4 + _SALT_LEN]
    nonce = blob[4 + _SALT_LEN:_AEAD_PREFIX]
    key = _argon2id(password, salt, t_cost, m_log2, lanes)
    try:
        return AESGCM(key).decrypt(nonce, blob[_AEAD_PREFIX:], _AAD)
    except InvalidTag:
        raise PayloadError("Wrong password or corrupted data (authentication failed)")


def xor_legacy(data: bytes, password: str) -> bytes:
    """The pre-2026 repeating-key XOR scheme. Symmetric; decode-only use."""
    key = hashlib.sha256(password.encode()).digest()
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


# ----------------------------------------------------------------------
# Framing
# ----------------------------------------------------------------------

def encoded_size(text: str, password: Optional[str]) -> int:
    """Bytes the body will occupy (excluding the 17-byte header)."""
    n = len(text.encode('utf-8'))
    return n + AEAD_OVERHEAD if password else n


def build_payload(magic: bytes, text: str, password: Optional[str]) -> Tuple[bytes, int, bool]:
    """Return ``(framed_bytes, body_length, encrypted)``."""
    body = text.encode('utf-8')
    if password:
        body = encrypt(body, password)
        flag = FLAG_AEAD
    else:
        flag = FLAG_PLAIN
    checksum = hashlib.md5(body).digest()[:8]  # integrity of the carrier, not security
    header = magic + bytes([flag]) + struct.pack('<I', len(body)) + checksum
    return header + body, len(body), bool(password)


def parse_header(header: bytes, magic: bytes) -> Tuple[int, int, bytes]:
    """Return ``(flag, length, checksum)``; raises PayloadError on bad magic."""
    if len(header) < HEADER_BYTES or header[:4] != magic:
        raise PayloadError("No hidden data found (invalid magic number)")
    flag = header[4]
    length = struct.unpack('<I', header[5:9])[0]
    return flag, length, bytes(header[9:17])


def decode_body(flag: int, body: bytes, checksum: bytes, password: Optional[str]) -> str:
    """Verify and decode a payload body to text. Raises PayloadError."""
    if hashlib.md5(body).digest()[:8] != checksum:
        raise PayloadError("Data corruption detected (checksum mismatch)")
    if flag == FLAG_PLAIN:
        if password:
            # Anyone can write an unencrypted payload. Returning it to a
            # reader who supplied the shared password would let a forged
            # message pass as one protected by that password.
            raise PayloadError(
                "This payload is NOT encrypted, so it was not protected by your password "
                "and anyone could have written it. Extract without a password to read it.")
        return body.decode('utf-8', errors='replace')
    if not password:
        raise PayloadError("Data is encrypted but no password provided")
    if flag == FLAG_AEAD:
        return decrypt(body, password).decode('utf-8', errors='replace')
    if flag == FLAG_XOR_LEGACY:
        return xor_legacy(body, password).decode('utf-8', errors='replace')
    raise PayloadError(f"Unknown payload flag {flag}")


def success_message(flag: int, length: int) -> str:
    """Status line for a successful extraction, with a warning where due."""
    msg = f"Successfully extracted {length} bytes"
    if flag == FLAG_XOR_LEGACY:
        msg += (" (WARNING: legacy XOR protection - weak and not authenticated; "
                "the text may have been altered. Re-hide it with the current version)")
    return msg


# ----------------------------------------------------------------------
# Scatter (pixel permutation) seeds
# ----------------------------------------------------------------------

def scatter_seed(password: Optional[str]) -> int:
    """Seed for the scattered pixel order.

    With a password the seed comes from Argon2id, so the 4-byte magic
    check after a permutation can't be used as a fast password-guessing
    oracle (the old SHA-256 seed allowed billions of guesses per second).
    """
    if not password:
        return legacy_scatter_seed(None)
    digest = _argon2id(password, _SCATTER_SALT, _T_COST, _M_COST_LOG2, _LANES, length=8)
    return int.from_bytes(digest, 'big')


def legacy_scatter_seed(password: Optional[str]) -> int:
    seed_str = password if password else _LEGACY_SCATTER_DEFAULT
    return int.from_bytes(hashlib.sha256(seed_str.encode()).digest()[:8], 'big')
