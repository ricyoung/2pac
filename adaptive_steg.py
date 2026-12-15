#!/usr/bin/env python3
"""
Content-adaptive steganography for 2PAC.

The other LSB modes treat every pixel alike. This one follows the approach
modern steganography has used since HUGO (2010):

1. **A cost for changing each value.** Changes hide well in texture and
   noise and badly in smooth areas such as sky. The cost map is HILL
   (Li, Wang, Huang & Li, "A New Cost Function for Spatial Image
   Steganography", 2014): a high-pass filter finds texture, two low-pass
   filters spread it, and the cost is low where texture is.
2. **A code that picks which values to change.** Syndrome-trellis codes
   (Filler, Judas & Fridrich, "Minimizing Additive Distortion in
   Steganography Using Syndrome-Trellis Codes", 2011) find, among all the
   ways of changing the image that carry the message, one of the cheapest.
   The receiver needs only the password: the message is a set of parity
   checks over the pixels, so it does not have to know which were changed
   or what the costs were.

Compared with LSB matching, the same message needs far fewer changes, and
they land where an analyst expects noise anyway. Changes are ±1, so the
structural detectors in RAT Finder are blind to them as well.

A password is required: the order in which pixels enter the code comes from
it and from a per-image salt. Without one the result would be as readable
as any unprotected payload.

Layout in the image (all in the lowest bit of each channel value):

    salt (16 bytes)      first 128 values, in plain order
    header (20 bytes)    next 160 values in the keyed order (encrypted length)
    body                 syndrome-trellis coded over the following values
"""

import hashlib
from typing import Optional, Tuple

import numpy as np
from PIL import Image
from scipy.ndimage import convolve, uniform_filter

import stego_payload as sp
from steg_embedder import NATIVE_MODES

MAGIC_NUMBER = b'APAC'      # bound into the encryption, never written to the image

# Code parameters. Changing any of them changes the format.
CONSTRAINT_HEIGHT = 7       # h: 2^h trellis states. Higher = fewer changes, slower
CHUNK_BITS = 256            # message bits coded per independent chunk
MAX_WIDTH = 32              # most cover values spent per message bit
MIN_WIDTH = 2
SALT_VALUES = sp.KEYED_SALT * 8
HEADER_VALUES = sp.KEYED_HEADER * 8

WET_COST = 1e4              # ceiling for the cost of one change (flat areas)
_BACKPOINTER_BUDGET = 96_000_000   # trellis decisions held in memory at once

_KB = np.array([[-1, 2, -1], [2, -4, 2], [-1, 2, -1]], dtype=np.float64)


# ----------------------------------------------------------------------
# Cost map
# ----------------------------------------------------------------------

def hill_costs(pixels: np.ndarray) -> np.ndarray:
    """Cost of changing each value by ±1; same shape as ``pixels`` (H, W, C) or (H, W).

    Each channel is treated as its own greyscale image.
    """
    if pixels.ndim == 2:
        return hill_costs(pixels[:, :, None])[:, :, 0]
    plane = pixels.astype(np.float64)
    residual = np.abs(convolve(plane, _KB[:, :, None], mode='reflect'))
    texture = uniform_filter(residual, size=(3, 3, 1), mode='reflect')
    cost = uniform_filter(1.0 / (texture + 1e-10), size=(15, 15, 1), mode='reflect')
    return np.minimum(cost, WET_COST).astype(np.float32)


# ----------------------------------------------------------------------
# Syndrome-trellis code
# ----------------------------------------------------------------------

# Sub-matrix columns for the shipped constraint height, one tuple per width.
# Each was the best of 16 candidates in a search for the fewest changes per
# message bit. They define the format: never edit an entry.
_COLUMNS = {
    2: (75, 97),
    3: (73, 123, 119),
    4: (105, 125, 83, 117),
    5: (83, 107, 85, 113, 75),
    6: (119, 93, 107, 95, 77, 81),
    7: (69, 95, 73, 123, 127, 119, 107),
    8: (113, 123, 93, 115, 105, 69, 125, 95),
    9: (81, 73, 67, 109, 91, 83, 103, 125, 119),
    10: (117, 105, 125, 115, 65, 77, 75, 85, 95, 113),
    11: (117, 87, 101, 111, 75, 85, 81, 97, 65, 73, 127),
    12: (103, 115, 73, 117, 85, 95, 109, 101, 121, 93, 91, 81),
    13: (71, 75, 85, 87, 125, 119, 119, 65, 105, 113, 111, 107, 91),
    14: (95, 75, 119, 87, 89, 97, 115, 125, 109, 121, 101, 103, 113, 67),
    15: (107, 115, 85, 97, 121, 127, 67, 103, 123, 71, 95, 107, 65, 83, 69),
    16: (117, 125, 95, 109, 91, 121, 107, 105, 71, 119, 89, 77, 87, 109, 83, 97),
    17: (127, 69, 95, 109, 93, 103, 89, 81, 85, 107, 79, 127, 105, 99, 117, 69, 109),
    18: (91, 71, 87, 105, 77, 93, 87, 103, 111, 117, 125, 69, 111, 111, 99, 73, 115, 95),
    19: (95, 109, 69, 75, 113, 73, 119, 123, 93, 89, 101, 125, 69, 107, 83, 111, 99, 65, 97),
    20: (101, 121, 125, 95, 99, 103, 89, 69, 83, 113, 83, 117, 77, 73, 91, 93, 75, 97, 123, 73),
    21: (93, 119, 75, 87, 121, 77, 111, 101, 113, 91, 117, 127, 125, 105, 99, 79, 123, 107, 65, 125, 101),
    22: (113, 77, 97, 73, 77, 105, 109, 125, 115, 95, 103, 87, 87, 87, 93, 125, 103, 75, 89, 119, 81, 91),
    23: (99, 87, 125, 113, 127, 83, 79, 69, 81, 95, 97, 91, 67, 113, 109, 95, 77, 101, 89, 93, 105, 119, 89),
    24: (111, 123, 115, 103, 95, 77, 121, 75, 101, 73, 83, 107, 117, 77, 117, 65, 105, 111, 113, 89, 93, 79, 127, 93),
    25: (107, 87, 125, 119, 111, 107, 99, 117, 107, 123, 115, 83, 89, 103, 103, 101, 127, 81, 99, 105, 69, 95, 111, 77, 107),
    26: (103, 81, 91, 99, 103, 65, 89, 123, 75, 115, 67, 65, 111, 111, 87, 113, 97, 121, 71, 93, 81, 117, 85, 95, 85, 105),
    27: (113, 67, 99, 117, 107, 115, 89, 73, 109, 83, 97, 95, 65, 109, 111, 85, 97, 125, 75, 121, 71, 93, 127, 97, 65, 79, 127),
    28: (121, 67, 115, 85, 85, 93, 101, 91, 81, 77, 99, 71, 119, 91, 89, 113, 103, 105, 83, 73, 65, 97, 93, 97, 89, 95, 83, 69),
    29: (103, 65, 109, 75, 67, 103, 93, 79, 107, 79, 85, 119, 75, 115, 65, 121, 99, 67, 87, 117, 127, 113, 75, 105, 65, 91, 123, 91, 81),
    30: (83, 85, 91, 115, 69, 119, 93, 79, 67, 71, 125, 103, 87, 87, 109, 119, 105, 107, 95, 89, 73, 89, 83, 113, 67, 111, 75, 75, 123, 81),
    31: (117, 109, 65, 95, 103, 101, 105, 123, 127, 127, 89, 81, 71, 125, 105, 99, 73, 101, 65, 77, 101, 115, 115, 125, 87, 91, 97, 113, 65, 89, 69),
    32: (71, 127, 107, 107, 109, 105, 83, 69, 121, 65, 93, 121, 115, 105, 101, 95, 99, 113, 119, 117, 95, 103, 87, 115, 125, 113, 77, 91, 97, 99, 85, 89),
}


def code_columns(width: int, height: int = CONSTRAINT_HEIGHT) -> np.ndarray:
    """The ``width`` columns of the code's sub-matrix, as ``height``-bit integers.

    The top and bottom bit of every column are set, as the STC paper
    recommends. Sizes outside the table (used only in tests) are derived
    from SHA-256, so nothing depends on a library's random number stream.
    """
    if height == CONSTRAINT_HEIGHT and width in _COLUMNS:
        return np.array(_COLUMNS[width], dtype=np.int64)
    cols = []
    for i in range(width):
        digest = hashlib.sha256(f'2PAC-STC|{height}|{width}|{i}'.encode()).digest()
        cols.append(int.from_bytes(digest[:4], 'big') % (1 << height) | 1 | (1 << (height - 1)))
    return np.array(cols, dtype=np.int64)


def _column_at(cols: np.ndarray, block: int, column: int, n_blocks: int, height: int) -> int:
    # Rows past the end of the chunk do not exist: drop those bits.
    return int(cols[column]) & ((1 << min(height, n_blocks - block)) - 1)


def stc_extract(stego_bits: np.ndarray, width: int, height: int = CONSTRAINT_HEIGHT) -> np.ndarray:
    """Message bits carried by ``stego_bits`` (chunks, n_blocks * width)."""
    chunks = stego_bits.shape[0]
    n_blocks = stego_bits.shape[1] // width
    blocks = stego_bits.reshape(chunks, n_blocks, width)
    cols = code_columns(width, height)
    message = np.zeros((chunks, n_blocks), dtype=np.uint8)
    for row in range(height):
        if row >= n_blocks:
            break
        for column in range(width):
            if (int(cols[column]) >> row) & 1:
                # Value (block i, column) feeds message bit i + row.
                message[:, row:] ^= blocks[:, :n_blocks - row, column]
    return message


def stc_embed(cover_bits: np.ndarray, costs: np.ndarray, message: np.ndarray,
              width: int, height: int = CONSTRAINT_HEIGHT) -> np.ndarray:
    """Cheapest ``stego_bits`` with ``stc_extract(stego_bits) == message``.

    ``cover_bits`` and ``costs`` are (chunks, n_blocks * width); ``message``
    is (chunks, n_blocks). All chunks run through the Viterbi algorithm
    together, one cover position per step.
    """
    chunks, length = cover_bits.shape
    n_blocks = message.shape[1]
    states = 1 << height
    cols = code_columns(width, height)
    state_ids = np.arange(states)
    rows = np.arange(chunks)

    path_cost = np.full((chunks, states), np.inf, dtype=np.float32)
    path_cost[:, 0] = 0.0
    took_one = np.empty((length, chunks, states), dtype=bool)

    t = 0
    for block in range(n_blocks):
        for column in range(width):
            col = _column_at(cols, block, column, n_blocks, height)
            bit = cover_bits[:, t]
            cost = costs[:, t]
            keep_zero = path_cost + np.where(bit == 0, 0, cost)[:, None]
            keep_one = path_cost[:, state_ids ^ col] + np.where(bit == 1, 0, cost)[:, None]
            took_one[t] = keep_one < keep_zero
            path_cost = np.where(took_one[t], keep_one, keep_zero)
            t += 1
        # The lowest state bit is now this block's message bit: keep the
        # states that agree with it and move on to the next row.
        pairs = path_cost.reshape(chunks, states // 2, 2)
        kept = np.where(message[:, block, None] == 1, pairs[:, :, 1], pairs[:, :, 0])
        path_cost = np.full((chunks, states), np.inf, dtype=np.float32)
        path_cost[:, :states // 2] = kept

    state = np.argmin(path_cost, axis=1)
    stego = np.empty((chunks, length), dtype=np.uint8)
    for block in range(n_blocks - 1, -1, -1):
        state = 2 * state + message[:, block]
        for column in range(width - 1, -1, -1):
            t -= 1
            col = _column_at(cols, block, column, n_blocks, height)
            one = took_one[t, rows, state]
            stego[:, t] = one
            state = np.where(one, state ^ col, state)
    return stego


def _plan(body_bytes: int, cover_values: int) -> Tuple[int, int]:
    """(chunks, width) used for a body of this size, or (chunks, 0) if it does not fit."""
    chunks = max(1, -(-body_bytes * 8 // CHUNK_BITS))
    width = min(MAX_WIDTH, cover_values // (chunks * CHUNK_BITS))
    return chunks, (width if width >= MIN_WIDTH else 0)


# ----------------------------------------------------------------------
# Embedder
# ----------------------------------------------------------------------

class AdaptiveStegEmbedder:
    """Content-adaptive ±1 embedding (HILL costs, syndrome-trellis codes)."""

    MAGIC_NUMBER = MAGIC_NUMBER

    def __init__(self):
        self.last_capacity = 0
        self.last_used = 0

    @staticmethod
    def _cover_values(image: Image.Image) -> int:
        return image.width * image.height * len(image.mode) - SALT_VALUES - HEADER_VALUES

    def calculate_capacity(self, image: Image.Image) -> int:
        """Largest ``stego_payload.encoded_size`` this image can carry.

        About half of plain LSB capacity: the code needs at least two cover
        values per message bit. It works best well below that.
        """
        if image.mode not in NATIVE_MODES:
            raise ValueError(f"Unsupported image mode: {image.mode}. Use greyscale, RGB or RGBA.")
        body = max(0, self._cover_values(image) // (MIN_WIDTH * CHUNK_BITS)) * CHUNK_BITS // 8
        capacity = max(0, body + sp.KEYED_SALT + sp.KEYED_HEADER - sp.HEADER_BYTES) if body else 0
        self.last_capacity = capacity
        return capacity

    @staticmethod
    def _nudge(values: np.ndarray, want_bits: np.ndarray, rng) -> np.ndarray:
        """Give ``values`` the lowest bits ``want_bits`` by adding or subtracting 1."""
        vals = values.astype(np.int16)
        step = rng.choice(np.array([-1, 1], dtype=np.int16), size=vals.size)
        step[vals == 0] = 1
        step[vals == 255] = -1
        return np.where((vals & 1) != want_bits, vals + step, vals).astype(np.uint8)

    def embed_data(
        self,
        image_path: str,
        data: sp.PayloadLike,
        output_path: str,
        password: Optional[str] = None,
    ) -> Tuple[bool, str, dict]:
        """Hide ``data`` and write a PNG. Returns ``(success, message, stats)``."""
        try:
            if not password:
                return False, ("Adaptive mode needs a password: the pixel order that makes it "
                               "hard to find is derived from it"), {}
            with Image.open(image_path) as src:
                img = src if src.mode in NATIVE_MODES else src.convert('RGB')
                img.load()

            payload = sp.as_payload(data)
            capacity = self.calculate_capacity(img)
            needed = sp.encoded_size(payload, password)
            if needed > capacity:
                return False, (f"Data too large! Maximum: {capacity} bytes, Provided: {needed} bytes "
                               "(adaptive mode holds about half of what plain LSB does)"), {}

            framed = sp.build(self.MAGIC_NUMBER, payload, password)
            header, body = framed.tail[:sp.KEYED_HEADER], framed.tail[sp.KEYED_HEADER:]
            pixels = np.array(img, dtype=np.uint8)
            costs = hill_costs(pixels).reshape(-1)[SALT_VALUES:]
            flat = pixels.reshape(-1)
            rest = flat[SALT_VALUES:]
            rng = np.random.default_rng()

            def bits_of(blob):
                return np.unpackbits(np.frombuffer(blob, dtype=np.uint8))

            order = np.random.default_rng(framed.seed).permutation(rest.size)
            chunks, width = _plan(len(body), rest.size - HEADER_VALUES)
            if not width:
                return False, f"Data too large! Maximum: {capacity} bytes, Provided: {needed} bytes", {}

            before = flat.copy()
            flat[:SALT_VALUES] = self._nudge(flat[:SALT_VALUES], bits_of(framed.head), rng)
            head_at = order[:HEADER_VALUES]
            rest[head_at] = self._nudge(rest[head_at], bits_of(header), rng)

            # Message, padded with random bits to whole chunks.
            message = bits_of(body)
            pad = chunks * CHUNK_BITS - message.size
            message = np.concatenate([message, rng.integers(0, 2, pad, dtype=np.uint8)])
            message = message.reshape(chunks, CHUNK_BITS)

            length = CHUNK_BITS * width
            body_at = order[HEADER_VALUES:HEADER_VALUES + chunks * length].reshape(chunks, length)
            del order
            batch = max(1, _BACKPOINTER_BUDGET // (length << CONSTRAINT_HEIGHT))
            for start in range(0, chunks, batch):
                at = body_at[start:start + batch]
                values = rest[at]
                stego_bits = stc_embed(values & 1, costs[at], message[start:start + batch], width)
                rest[at] = self._nudge(values.reshape(-1), stego_bits.reshape(-1), rng).reshape(at.shape)

            Image.fromarray(pixels, img.mode).save(output_path, 'PNG')

            changed = int(np.count_nonzero(flat != before))
            self.last_used = framed.size
            stats = {
                'data_size': framed.size,
                'capacity': capacity,
                'utilization': f"{(framed.size / capacity * 100):.1f}%" if capacity else "0.0%",
                'encrypted': True,
                'encryption': 'AES-256-GCM (Argon2id)',
                'kind': 'file' if payload.is_file else 'text',
                'values_changed': changed,
                'bits_per_change': round(len(framed.stream) * 8 / changed, 2) if changed else 0.0,
                'cover_per_bit': width,
                'image_size': f"{img.width}x{img.height}",
            }
            return True, f"Successfully embedded {framed.size} bytes", stats

        except Exception as e:
            return False, f"Error embedding data: {str(e)}", {}

    def extract_payload(
        self,
        image_path: str,
        password: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[sp.Payload]]:
        """Extract the hidden text or file. Returns ``(success, message, payload)``."""
        try:
            if not password:
                return False, "Adaptive mode needs the password the data was hidden with", None
            with Image.open(image_path) as img:
                flat = np.array(img, dtype=np.uint8).reshape(-1)
            rest = flat[SALT_VALUES:]
            if rest.size < HEADER_VALUES + MIN_WIDTH * CHUNK_BITS:
                return False, "No hidden data found (image too small)", None

            salt = np.packbits(flat[:SALT_VALUES] & 1).tobytes()
            key, seed = sp.keyed_derive(password, salt)
            order = np.random.default_rng(seed).permutation(rest.size)
            try:
                length = sp.keyed_open_header(
                    self.MAGIC_NUMBER, key, np.packbits(rest[order[:HEADER_VALUES]] & 1).tobytes())
            except sp.PayloadError:
                return False, sp.not_found_message(password), None

            chunks, width = _plan(length, rest.size - HEADER_VALUES)
            if not width or length * 8 > chunks * CHUNK_BITS:
                return False, "Hidden data is damaged (length exceeds the image)", None
            span = CHUNK_BITS * width
            body_at = order[HEADER_VALUES:HEADER_VALUES + chunks * span].reshape(chunks, span)
            bits = stc_extract(rest[body_at] & 1, width).reshape(-1)[:length * 8]
            try:
                payload = sp.unpack(sp.keyed_open_body(self.MAGIC_NUMBER, key, np.packbits(bits).tobytes()))
            except sp.PayloadError as e:
                return False, str(e), None
            return True, sp.success_message(payload), payload

        except Exception as e:
            return False, f"Error extracting data: {str(e)}", None

    def extract_data(self, image_path: str, password: Optional[str] = None) -> Tuple[bool, str, Optional[str]]:
        """Like ``extract_payload`` but returns the content as text."""
        ok, msg, payload = self.extract_payload(image_path, password)
        return ok, msg, (sp.text_of(payload) if ok else None)
