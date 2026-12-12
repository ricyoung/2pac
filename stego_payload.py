"""
Shared payload format and encryption for the 2PAC embedders (LSB, RDH, DCT).

What gets hidden is a :class:`Payload`: text, or a file with its name.

Two wire formats are written.

**Keyed** (a password was given). Nothing in it is recognisable without the
password: there is no marker, and the length is encrypted::

    salt (16 B) | AES-GCM(length, 4 B) + tag (16 B) | AES-GCM(container) + tag (16 B)

``salt`` is random, so it looks like any other low-bit noise. Argon2id turns
the password and that salt into the AES-256 key *and* the seed for the
scattered pixel order, so both are unique to the image. The embedder writes
the salt first, in plain order, and everything after it in keyed order.

**Open** (no password). Anyone who knows 2PAC can find and read it::

    MAGIC (4 B) | flag (1 B) | length (4 B, little-endian) | checksum (8 B) | body

``flag`` says what ``body`` is:

* ``0`` – plain UTF-8 text
* ``3`` – a container (file, or compressed text)
* ``1`` – legacy repeating-key XOR  (read-only: images from old versions)
* ``2`` – legacy AES-GCM envelope   (read-only: pre-release builds)

The container, used inside the keyed format and for flag 3::

    kind (1 B: 0 text, 1 file) | compression (1 B: 0 none, 1 zlib)
    | [file only: name length (1 B) | name (UTF-8)] | data
"""

from __future__ import annotations

import hashlib
import os
import struct
import zlib
from dataclasses import dataclass
from typing import Callable, NamedTuple, Optional, Tuple, Union

FLAG_PLAIN = 0
FLAG_XOR_LEGACY = 1
FLAG_AEAD = 2          # legacy envelope; no longer written
FLAG_CONTAINER = 3

HEADER_BYTES = 4 + 1 + 4 + 8  # magic + flag + length + checksum = 17
HEADER_BITS = HEADER_BYTES * 8

# Keyed format
KEYED_SALT = 16
KEYED_HEADER = 4 + 16                       # encrypted length + tag
KEYED_OVERHEAD = KEYED_SALT + KEYED_HEADER + 16   # + body tag = 52 bytes
_NONCE_HEADER = b'\x00' * 12   # the key is unique per salt, so fixed
_NONCE_BODY = b'\x00' * 11 + b'\x01'  # nonces are never reused under a key

# Legacy AES-GCM envelope (flag 2)
_AEAD_VERSION = 1
_SALT_LEN = 16
_NONCE_LEN = 12
_TAG_LEN = 16
_AEAD_PREFIX = 4 + _SALT_LEN + _NONCE_LEN
AEAD_OVERHEAD = _AEAD_PREFIX + _TAG_LEN  # 48 bytes
_AAD = b'2PAC-AEAD-v1'

# RFC 9106 "second recommended" Argon2id profile: t=3, m=64 MiB, p=4.
_T_COST = 3
_M_COST_LOG2 = 16  # 2**16 KiB = 64 MiB
_LANES = 4
# Upper bounds accepted when reading the legacy envelope (see decrypt()).
_MAX_T_COST = 4
_MAX_M_COST_LOG2 = 17  # 128 MiB
_MAX_LANES = 8

_LEGACY_SCATTER_DEFAULT = '2pac-default-scatter'

KIND_TEXT = 0
KIND_FILE = 1
_COMP_NONE = 0
_COMP_ZLIB = 1

# Largest container accepted after decompression. zlib can expand about
# 1000:1, so a small hostile payload must not be allowed to fill memory.
MAX_DECOMPRESSED = 64 * 1024 * 1024


class PayloadError(Exception):
    """Raised when a payload cannot be decoded (bad password, corrupt data)."""


# ----------------------------------------------------------------------
# What gets hidden
# ----------------------------------------------------------------------

@dataclass
class Payload:
    """Text, or a file with its name."""
    kind: int
    data: bytes
    filename: str = ''

    @property
    def is_file(self) -> bool:
        return self.kind == KIND_FILE

    @property
    def text(self) -> str:
        return self.data.decode('utf-8', errors='replace')

    @classmethod
    def from_text(cls, text: str) -> 'Payload':
        return cls(KIND_TEXT, text.encode('utf-8'))

    @classmethod
    def from_file(cls, path: str) -> 'Payload':
        with open(path, 'rb') as f:
            return cls(KIND_FILE, f.read(), os.path.basename(path))


PayloadLike = Union[str, Payload]


def as_payload(data: PayloadLike) -> Payload:
    return data if isinstance(data, Payload) else Payload.from_text(data)


def safe_filename(name: str, default: str = 'extracted.bin') -> str:
    """A bare file name from an embedded (untrusted) one: no directories."""
    name = name.replace('\\', '/').split('/')[-1].replace('\x00', '').strip()
    if name in ('', '.', '..'):
        return default
    return name[:255]


def pack(payload: Payload) -> bytes:
    """Serialise a payload to container bytes, compressing if that is smaller."""
    head = bytes([payload.kind])
    name = b''
    if payload.is_file:
        raw = safe_filename(payload.filename, '').encode('utf-8')[:255]
        name = bytes([len(raw)]) + raw
    packed = zlib.compress(payload.data, 9)
    if len(packed) < len(payload.data):
        return head + bytes([_COMP_ZLIB]) + name + packed
    return head + bytes([_COMP_NONE]) + name + payload.data


def unpack(blob: bytes) -> Payload:
    """Parse container bytes. Raises PayloadError."""
    if len(blob) < 2 or blob[0] not in (KIND_TEXT, KIND_FILE) or blob[1] not in (_COMP_NONE, _COMP_ZLIB):
        raise PayloadError("Hidden data is damaged (unknown container)")
    kind, comp, pos, name = blob[0], blob[1], 2, ''
    if kind == KIND_FILE:
        if len(blob) < 3 or len(blob) < 3 + blob[2]:
            raise PayloadError("Hidden data is damaged (truncated file name)")
        name = safe_filename(blob[3:3 + blob[2]].decode('utf-8', errors='replace'))
        pos = 3 + blob[2]
    data = blob[pos:]
    if comp == _COMP_ZLIB:
        try:
            inflater = zlib.decompressobj()
            data = inflater.decompress(data, MAX_DECOMPRESSED + 1)
        except zlib.error:
            raise PayloadError("Hidden data is damaged (bad compression)")
        if len(data) > MAX_DECOMPRESSED or not inflater.eof:
            raise PayloadError(
                f"Hidden data expands past the {MAX_DECOMPRESSED // (1024 * 1024)} MB limit; refused")
    return Payload(kind, data, name)


# ----------------------------------------------------------------------
# Key derivation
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


def keyed_derive(password: str, salt: bytes) -> Tuple[bytes, int]:
    """Return ``(AES-256 key, scatter seed)`` for this password and image salt."""
    material = _argon2id(password, salt, _T_COST, _M_COST_LOG2, _LANES, length=40)
    return material[:32], int.from_bytes(material[32:], 'big')


def _keyed_aad(magic: bytes) -> bytes:
    # Binds the ciphertext to the embedding method it was written with.
    return b'2PAC-keyed-v3|' + magic


def keyed_open_header(magic: bytes, key: bytes, header: bytes) -> int:
    """Authenticate the encrypted length field. Raises PayloadError if the
    password is wrong or there is no keyed payload here (the two cannot be
    told apart, by design)."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        plain = AESGCM(key).decrypt(_NONCE_HEADER, bytes(header), _keyed_aad(magic))
    except InvalidTag:
        raise PayloadError("No keyed payload for this password")
    return struct.unpack('<I', plain)[0]


def keyed_open_body(magic: bytes, key: bytes, body: bytes) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        return AESGCM(key).decrypt(_NONCE_BODY, bytes(body), _keyed_aad(magic))
    except InvalidTag:
        raise PayloadError("Hidden data is damaged (authentication failed)")


# ----------------------------------------------------------------------
# Building
# ----------------------------------------------------------------------

class Framed(NamedTuple):
    """Bytes ready to embed.

    ``head`` goes first, in plain order. ``tail`` follows it; when ``seed`` is
    set and the embedder scatters, ``tail`` is written in the order that seed
    gives. ``size`` is the number of hidden bytes that count against capacity
    (everything except the 17-byte open header).
    """
    head: bytes
    tail: bytes
    seed: Optional[int]
    size: int
    encrypted: bool

    @property
    def stream(self) -> bytes:
        return self.head + self.tail


def encoded_size(data: PayloadLike, password: Optional[str]) -> int:
    """Bytes ``data`` will occupy, comparable with an embedder's capacity."""
    payload = as_payload(data)
    if password:
        return KEYED_OVERHEAD + len(pack(payload)) - HEADER_BYTES
    if payload.is_file:
        return len(pack(payload))
    return len(payload.data)


def build(magic: bytes, data: PayloadLike, password: Optional[str]) -> Framed:
    """Frame ``data`` for embedding."""
    payload = as_payload(data)
    if password:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        salt = os.urandom(KEYED_SALT)
        key, seed = keyed_derive(password, salt)
        aead, aad = AESGCM(key), _keyed_aad(magic)
        body = aead.encrypt(_NONCE_BODY, pack(payload), aad)
        header = aead.encrypt(_NONCE_HEADER, struct.pack('<I', len(body)), aad)
        tail = header + body
        return Framed(salt, tail, seed, KEYED_SALT + len(tail) - HEADER_BYTES, True)

    if payload.is_file:
        flag, body = FLAG_CONTAINER, pack(payload)
    else:
        flag, body = FLAG_PLAIN, payload.data
    checksum = hashlib.md5(body).digest()[:8]  # catches carrier damage; not security
    header = magic + bytes([flag]) + struct.pack('<I', len(body)) + checksum
    return Framed(header + body, b'', None, len(body), False)


# ----------------------------------------------------------------------
# Reading
# ----------------------------------------------------------------------

def not_found_message(password: Optional[str]) -> str:
    if password:
        # A protected payload has no marker, so a wrong password and an
        # image with nothing in it look exactly the same.
        return ("No hidden data found with this password. Either the password or the "
                "settings (method, bits/channel, scatter) are wrong, or nothing is hidden here")
    return ("No hidden data found. If the image holds a password-protected payload, "
            "it cannot be seen without the password")


def parse_header(header: bytes, magic: bytes) -> Tuple[int, int, bytes]:
    """Return ``(flag, length, checksum)``; raises PayloadError on bad magic."""
    if len(header) < HEADER_BYTES or header[:4] != magic:
        raise PayloadError("No hidden data found (invalid magic number)")
    flag = header[4]
    length = struct.unpack('<I', header[5:9])[0]
    return flag, length, bytes(header[9:17])


def decode_open(flag: int, body: bytes, checksum: bytes, password: Optional[str]) -> Payload:
    """Verify and decode the body of an open-format payload. Raises PayloadError."""
    if hashlib.md5(body).digest()[:8] != checksum:
        raise PayloadError("Data corruption detected (checksum mismatch)")
    if flag in (FLAG_PLAIN, FLAG_CONTAINER):
        if password:
            # Anyone can write an unencrypted payload. Returning it to a
            # reader who supplied the shared password would let a forged
            # message pass as one protected by that password.
            raise PayloadError(
                "This payload is NOT encrypted, so it was not protected by your password "
                "and anyone could have written it. Extract without a password to read it.")
        return Payload(KIND_TEXT, bytes(body)) if flag == FLAG_PLAIN else unpack(body)
    if not password:
        raise PayloadError("Data is encrypted but no password provided")
    if flag == FLAG_AEAD:
        return Payload(KIND_TEXT, decrypt(body, password))
    if flag == FLAG_XOR_LEGACY:
        return Payload(KIND_TEXT, xor_legacy(body, password))
    raise PayloadError(f"Unknown payload flag {flag}")


def decode_body(flag: int, body: bytes, checksum: bytes, password: Optional[str]) -> str:
    """Text of an open-format payload (kept for API compatibility)."""
    return decode_open(flag, body, checksum, password).text


def read_stream(read: Callable[[int], bytes], max_bytes: int, magic: bytes,
                password: Optional[str]) -> Tuple[Payload, Optional[int]]:
    """Decode a payload from an embedder that stores one contiguous stream.

    ``read(n)`` returns the first ``n`` bytes of the stream. Returns
    ``(payload, flag)``; ``flag`` is None for the keyed format. Raises
    PayloadError.
    """
    if password and max_bytes >= KEYED_SALT + KEYED_HEADER:
        first = read(KEYED_SALT + KEYED_HEADER)
        key, _ = keyed_derive(password, first[:KEYED_SALT])
        try:
            length = keyed_open_header(magic, key, first[KEYED_SALT:])
        except PayloadError:
            pass   # not keyed (or wrong password): fall through to the open format
        else:
            total = KEYED_SALT + KEYED_HEADER + length
            if total > max_bytes:
                raise PayloadError("Hidden data is damaged (length exceeds the image)")
            body = read(total)[KEYED_SALT + KEYED_HEADER:]
            return unpack(keyed_open_body(magic, key, body)), None

    if max_bytes < HEADER_BYTES:
        raise PayloadError(not_found_message(password))
    try:
        flag, length, checksum = parse_header(read(HEADER_BYTES), magic)
    except PayloadError:
        raise PayloadError(not_found_message(password))
    if HEADER_BYTES + length > max_bytes:
        raise PayloadError("No hidden data found (invalid length in header)")
    body = read(HEADER_BYTES + length)[HEADER_BYTES:]
    return decode_open(flag, body, checksum, password), flag


def text_of(payload: Optional[Payload]) -> str:
    """Text for callers of the text-only ``extract_data`` API ('' for files)."""
    return payload.text if payload is not None and not payload.is_file else ''


def success_message(payload: Payload, flag: Optional[int] = None) -> str:
    """Status line for a successful extraction, with a warning where due."""
    if payload.is_file:
        msg = f"Successfully extracted file '{payload.filename}' ({len(payload.data)} bytes)"
    else:
        msg = f"Successfully extracted {len(payload.data)} bytes"
    if flag == FLAG_XOR_LEGACY:
        msg += (" (WARNING: legacy XOR protection - weak and not authenticated; "
                "the text may have been altered. Re-hide it with '2pac upgrade')")
    return msg


# ----------------------------------------------------------------------
# Legacy schemes (read-only)
# ----------------------------------------------------------------------

def encrypt(plaintext: bytes, password: str) -> bytes:
    """The legacy AES-GCM envelope (flag 2). New payloads use the keyed format;
    this is kept so the envelope can still be produced for tests and tools."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = os.urandom(_SALT_LEN)
    nonce = os.urandom(_NONCE_LEN)
    key = _argon2id(password, salt, _T_COST, _M_COST_LOG2, _LANES)
    prefix = bytes([_AEAD_VERSION, _T_COST, _M_COST_LOG2, _LANES]) + salt + nonce
    return prefix + AESGCM(key).encrypt(nonce, plaintext, _AAD)


def decrypt(blob: bytes, password: str) -> bytes:
    """Decrypt a legacy AES-GCM envelope. Raises PayloadError."""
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


def legacy_scatter_seed(password: Optional[str]) -> int:
    """Pixel-order seed of old versions, and of scatter without a password.

    It depends only on the password (or on nothing), so the order can be
    precomputed for common passwords. The keyed format replaces it with a
    seed derived from a per-image salt.
    """
    seed_str = password if password else _LEGACY_SCATTER_DEFAULT
    return int.from_bytes(hashlib.sha256(seed_str.encode()).digest()[:8], 'big')
