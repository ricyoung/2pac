#!/usr/bin/env python3
"""
LSB Steganography Embedder for 2PAC
Hides and extracts data in images using the Least Significant Bit technique.

Two embedding styles are offered:

* **LSB replacement** (default) – overwrite the low bit(s). Simple, but it
  leaves a well-known statistical fingerprint (pairs of values 2k/2k+1
  equalise) that RS, SPA, WS and the chi-square attack all pick up.
* **LSB matching** (``matching=True``, 1 bit/channel only) – when a pixel's
  LSB is wrong, randomly add or subtract 1 instead of flipping the bit.
  Extraction is identical, but the pairs-of-values fingerprint disappears,
  which defeats those structural detectors.
"""

from typing import Optional, Tuple

import numpy as np
from PIL import Image

import stego_payload as sp

# Modes hidden in as they are; anything else (palette, 16-bit, CMYK) becomes RGB.
NATIVE_MODES = ('L', 'RGB', 'RGBA')


class StegEmbedder:
    """LSB (Least Significant Bit) steganography."""

    HEADER_SIZE = 12  # length (4) + checksum (8); plus 4 magic + 1 flag = 17 bytes total
    MAGIC_NUMBER = b'2PAC'

    def __init__(self):
        self.last_capacity = 0
        self.last_used = 0

    # ------------------------------------------------------------------
    # Capacity
    # ------------------------------------------------------------------

    def calculate_capacity(self, image: Image.Image, bits_per_channel: int = 1) -> int:
        """Maximum number of payload body bytes the image can hold.

        ``stego_payload.encoded_size`` gives what a payload needs; a password
        adds a few dozen bytes of encryption overhead.
        """
        if image.mode not in NATIVE_MODES:
            raise ValueError(f"Unsupported image mode: {image.mode}. Use greyscale, RGB or RGBA.")
        width, height = image.size
        total_bits = width * height * len(image.mode) * bits_per_channel
        capacity = max(0, (total_bits - sp.HEADER_BITS) // 8)
        self.last_capacity = capacity
        return capacity

    # ------------------------------------------------------------------
    # Helpers kept for API compatibility
    # ------------------------------------------------------------------

    def _string_to_bits(self, data: str) -> str:
        return ''.join(format(byte, '08b') for byte in data.encode('utf-8'))

    def _bits_to_string(self, bits: str) -> str:
        usable = len(bits) - len(bits) % 8
        return bytes(int(bits[i:i + 8], 2) for i in range(0, usable, 8)).decode('utf-8', errors='replace')

    def _encrypt_data(self, data: str, password: str) -> bytes:
        """Legacy AES-256-GCM envelope (48 bytes of overhead); see stego_payload."""
        return sp.encrypt(data.encode('utf-8'), password)

    def _decrypt_data(self, encrypted_data: bytes, password: str) -> str:
        return sp.decrypt(encrypted_data, password).decode('utf-8', errors='replace')

    @staticmethod
    def _permutation(seed: int, n: int) -> np.ndarray:
        return np.random.default_rng(seed).permutation(n)

    def _pixel_order(self, n: int, password: Optional[str], scatter: bool, legacy: bool = True):
        """Order for the open format: None (sequential), or the legacy scatter order.

        Sequential order is a plain slice (see ``_first``): building an index
        array for every pixel cost gigabytes on large images, which a small,
        highly compressible upload could trigger. The legacy scatter order
        depends only on the password (or, with none, on nothing). Keyed
        payloads do not use it; their order comes from a per-image salt.
        """
        if not scatter:
            return None
        return self._permutation(sp.legacy_scatter_seed(password), n)

    @staticmethod
    def _salt_values(k: int) -> int:
        """Channel values the 16-byte salt of a keyed payload occupies."""
        return -(-sp.KEYED_SALT * 8 // k)

    # ------------------------------------------------------------------
    # Bit I/O (vectorised)
    # ------------------------------------------------------------------

    @staticmethod
    def _first(order, n_pix: int):
        """Index for the first ``n_pix`` positions in embedding order."""
        return slice(0, n_pix) if order is None else order[:n_pix]

    @staticmethod
    def _write_bits(flat: np.ndarray, order: np.ndarray, bits: np.ndarray,
                    k: int, matching: bool) -> None:
        n_bits = bits.size
        n_pix = -(-n_bits // k)
        pad = n_pix * k - n_bits
        stream = np.concatenate([bits, np.zeros(pad, dtype=np.uint8)]).reshape(n_pix, k)
        value = (stream.astype(np.int16) << np.arange(k, dtype=np.int16)).sum(axis=1)

        idx = StegEmbedder._first(order, n_pix)
        vals = flat[idx].astype(np.int16)

        if matching:
            # LSB matching (±1). Only valid for k == 1.
            need = (vals & 1) != value
            step = np.random.default_rng().choice(np.array([-1, 1], dtype=np.int16), size=vals.size)
            step[vals == 0] = 1
            step[vals == 255] = -1
            vals = np.where(need, vals + step, vals)
        else:
            mask = np.full(n_pix, (1 << k) - 1, dtype=np.int16)
            if pad:
                mask[-1] = (1 << (k - pad)) - 1
            vals = (vals & ~mask) | (value & mask)

        flat[idx] = vals.astype(np.uint8)

    @staticmethod
    def _read_bits(flat: np.ndarray, order: np.ndarray, n_bits: int, k: int) -> np.ndarray:
        n_pix = -(-n_bits // k)
        vals = flat[StegEmbedder._first(order, n_pix)].astype(np.uint8)
        bits = (vals[:, None] >> np.arange(k, dtype=np.uint8)) & 1
        return bits.reshape(-1)[:n_bits].astype(np.uint8)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def embed_data(
        self,
        image_path: str,
        data: sp.PayloadLike,
        output_path: str,
        password: Optional[str] = None,
        bits_per_channel: int = 1,
        scatter: bool = False,
        matching: bool = False,
    ) -> Tuple[bool, str, dict]:
        """Hide ``data`` in the image and write a PNG to ``output_path``.

        Args:
            data: text, or a ``stego_payload.Payload`` (e.g. ``Payload.from_file``)
            password: encrypt with AES-256-GCM. The payload then carries no
                marker and its length is encrypted, so it cannot be recognised
                without the password. The password also seeds the scatter order.
            bits_per_channel: 1-4 low bits per channel
            scatter: spread bits over a pseudo-random pixel order. Secret only
                with a password; without one the order is public.
            matching: use LSB matching (±1) instead of replacement; 1 bit only

        Returns ``(success, message, stats)``.
        """
        try:
            k = bits_per_channel
            if not 1 <= k <= 4:
                return False, "bits_per_channel must be between 1 and 4", {}
            if matching and k != 1:
                return False, "LSB matching is only supported with 1 bit per channel", {}

            with Image.open(image_path) as src:
                img = src if src.mode in NATIVE_MODES else src.convert('RGB')
                img.load()

            payload = sp.as_payload(data)
            capacity = self.calculate_capacity(img, k)
            if capacity <= 0:
                return False, ("Image too small: it cannot even hold the "
                               f"{sp.HEADER_BYTES}-byte header"), {}
            needed = sp.encoded_size(payload, password)
            if needed > capacity:
                extra = " (includes the encryption overhead)" if password else ""
                return False, f"Data too large! Maximum: {capacity} bytes, Provided: {needed} bytes{extra}", {}

            framed = sp.build(self.MAGIC_NUMBER, payload, password)
            img_array = np.array(img, dtype=np.uint8)
            flat = img_array.reshape(-1)

            def bits_of(blob):
                return np.unpackbits(np.frombuffer(blob, dtype=np.uint8))

            if framed.seed is None:
                order = self._pixel_order(flat.size, None, scatter)
                self._write_bits(flat, order, bits_of(framed.head), k, matching)
            else:
                # Keyed: the salt goes first in plain order; the rest follows
                # it, scattered (if asked) by a seed unique to this image.
                s0 = self._salt_values(k)
                rest = flat[s0:]
                if -(-len(framed.tail) * 8 // k) > rest.size:
                    return False, f"Data too large! Maximum: {capacity} bytes, Provided: {needed} bytes", {}
                self._write_bits(flat[:s0], None, bits_of(framed.head), k, matching)
                order = self._permutation(framed.seed, rest.size) if scatter else None
                self._write_bits(rest, order, bits_of(framed.tail), k, matching)

            Image.fromarray(img_array, img.mode).save(output_path, 'PNG')

            self.last_used = framed.size
            stats = {
                'data_size': framed.size,
                'capacity': capacity,
                'utilization': f"{(framed.size / capacity * 100):.1f}%" if capacity else "0.0%",
                'encrypted': framed.encrypted,
                'encryption': 'AES-256-GCM (Argon2id)' if framed.encrypted else 'none',
                'kind': 'file' if payload.is_file else 'text',
                'bits_per_channel': k,
                'scatter': scatter,
                'matching': matching,
                'image_size': f"{img.width}x{img.height}",
            }
            return True, f"Successfully embedded {framed.size} bytes", stats

        except Exception as e:
            return False, f"Error embedding data: {str(e)}", {}

    def extract_payload(
        self,
        image_path: str,
        password: Optional[str] = None,
        bits_per_channel: int = 1,
        scatter: bool = False,
    ) -> Tuple[bool, str, Optional[sp.Payload]]:
        """Extract the hidden text or file. Returns ``(success, message, payload)``."""
        try:
            with Image.open(image_path) as img:
                flat = np.array(img, dtype=np.uint8).reshape(-1)

            k = bits_per_channel
            if not 1 <= k <= 4:
                return False, "bits_per_channel must be between 1 and 4", None

            def read_bytes(values, order, n_bytes):
                return np.packbits(self._read_bits(values, order, n_bytes * 8, k)).tobytes()

            # 1. Keyed format (needs the password; has no marker).
            s0 = self._salt_values(k)
            rest = flat[s0:]
            if password and rest.size * k >= sp.KEYED_HEADER * 8:
                salt = read_bytes(flat[:s0], None, sp.KEYED_SALT)
                key, seed = sp.keyed_derive(password, salt)
                order = self._permutation(seed, rest.size) if scatter else None
                try:
                    length = sp.keyed_open_header(
                        self.MAGIC_NUMBER, key, read_bytes(rest, order, sp.KEYED_HEADER))
                except sp.PayloadError:
                    pass
                else:
                    total = sp.KEYED_HEADER + length
                    if total * 8 > rest.size * k:
                        return False, "Hidden data is damaged (length exceeds the image)", None
                    body = read_bytes(rest, order, total)[sp.KEYED_HEADER:]
                    try:
                        payload = sp.unpack(sp.keyed_open_body(self.MAGIC_NUMBER, key, body))
                    except sp.PayloadError as e:
                        return False, str(e), None
                    return True, sp.success_message(payload), payload
                del order

            # 2. Open format, and images from older versions.
            if flat.size * k < sp.HEADER_BITS:
                return False, "No hidden data found (image too small)", None
            order = self._pixel_order(flat.size, password, scatter)
            try:
                flag, length, checksum = sp.parse_header(
                    read_bytes(flat, order, sp.HEADER_BYTES), self.MAGIC_NUMBER)
            except sp.PayloadError:
                return False, sp.not_found_message(password), None
            total = sp.HEADER_BYTES + length
            if total * 8 > flat.size * k:
                return False, "No hidden data found (invalid length in header)", None
            body = read_bytes(flat, order, total)[sp.HEADER_BYTES:]
            try:
                payload = sp.decode_open(flag, body, checksum, password)
            except sp.PayloadError as e:
                return False, str(e), None
            return True, sp.success_message(payload, flag), payload

        except Exception as e:
            return False, f"Error extracting data: {str(e)}", None

    def wipe_open_payload(
        self,
        image_path: str,
        output_path: str,
        password: Optional[str] = None,
        bits_per_channel: int = 1,
        scatter: bool = False,
    ) -> bool:
        """Overwrite an open-format (or legacy) payload with random bits.

        Used when upgrading an old image: without this, the old payload, or
        part of it, would stay readable next to the new one. Returns False
        if no such payload is found. ``password`` only selects the legacy
        scatter order.
        """
        with Image.open(image_path) as src:
            img = src if src.mode in NATIVE_MODES else src.convert('RGB')
            img_array = np.array(img, dtype=np.uint8)
        flat = img_array.reshape(-1)
        k = bits_per_channel
        if flat.size * k < sp.HEADER_BITS:
            return False
        order = self._pixel_order(flat.size, password, scatter)
        header = np.packbits(self._read_bits(flat, order, sp.HEADER_BITS, k)).tobytes()
        try:
            _, length, _ = sp.parse_header(header, self.MAGIC_NUMBER)
        except sp.PayloadError:
            return False
        n_bits = min((sp.HEADER_BYTES + length) * 8, flat.size * k)
        noise = np.random.default_rng().integers(0, 2, n_bits, dtype=np.uint8)
        self._write_bits(flat, order, noise, k, matching=False)
        Image.fromarray(img_array, img.mode).save(output_path, 'PNG')
        return True

    def extract_data(
        self,
        image_path: str,
        password: Optional[str] = None,
        bits_per_channel: int = 1,
        scatter: bool = False,
    ) -> Tuple[bool, str, str]:
        """Extract hidden text. Returns ``(success, message, text)``.

        A hidden *file* is reported in the message with empty text; use
        :meth:`extract_payload` to get its bytes.
        """
        ok, msg, payload = self.extract_payload(image_path, password, bits_per_channel, scatter)
        return ok, msg, sp.text_of(payload)


def main():
    """Minimal CLI for testing (see 2pac.py for the full CLI)."""
    import argparse

    parser = argparse.ArgumentParser(description='LSB Steganography Tool')
    parser.add_argument('mode', choices=['embed', 'extract'])
    parser.add_argument('image')
    parser.add_argument('--data')
    parser.add_argument('--output')
    parser.add_argument('--password')
    parser.add_argument('--bits', type=int, default=1)
    args = parser.parse_args()

    embedder = StegEmbedder()
    if args.mode == 'embed':
        if not args.data or not args.output:
            print("Error: --data and --output required for embed mode")
            return
        ok, message, stats = embedder.embed_data(args.image, args.data, args.output, args.password, args.bits)
        print(message)
        if ok:
            print(f"Stats: {stats}")
    else:
        ok, message, data = embedder.extract_data(args.image, args.password, args.bits)
        print(message)
        if ok:
            print(f"Extracted data:\n{data}")


if __name__ == '__main__':
    main()
