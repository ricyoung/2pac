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

        With a password, the AES-GCM envelope uses ``stego_payload.AEAD_OVERHEAD``
        of those bytes.
        """
        if image.mode not in ('RGB', 'RGBA'):
            raise ValueError(f"Unsupported image mode: {image.mode}. Use RGB or RGBA.")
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
        """AES-256-GCM (Argon2id key). Output includes a 48-byte envelope."""
        return sp.encrypt(data.encode('utf-8'), password)

    def _decrypt_data(self, encrypted_data: bytes, password: str) -> str:
        return sp.decrypt(encrypted_data, password).decode('utf-8', errors='replace')

    def _pixel_order(self, n: int, password: Optional[str], scatter: bool, legacy: bool = False):
        """None for sequential order, or a password-seeded permutation when scattering.

        Sequential order is a plain slice (see ``_first``): building an index
        array for every pixel cost gigabytes on large images, which a small,
        highly compressible upload could trigger.
        """
        if not scatter:
            return None
        seed = sp.legacy_scatter_seed(password) if legacy else sp.scatter_seed(password)
        return np.random.default_rng(seed).permutation(n)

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
        data: str,
        output_path: str,
        password: Optional[str] = None,
        bits_per_channel: int = 1,
        scatter: bool = False,
        matching: bool = False,
    ) -> Tuple[bool, str, dict]:
        """Hide ``data`` in the image and write a PNG to ``output_path``.

        Args:
            password: encrypt with AES-256-GCM (and seed the scatter order)
            bits_per_channel: 1-4 low bits per channel
            scatter: spread bits over a password-seeded pixel permutation
            matching: use LSB matching (±1) instead of replacement; 1 bit only

        Returns ``(success, message, stats)``.
        """
        try:
            if not 1 <= bits_per_channel <= 4:
                return False, "bits_per_channel must be between 1 and 4", {}
            if matching and bits_per_channel != 1:
                return False, "LSB matching is only supported with 1 bit per channel", {}

            with Image.open(image_path) as src:
                img = src if src.mode in ('RGB', 'RGBA') else src.convert('RGB')
                img.load()

            capacity = self.calculate_capacity(img, bits_per_channel)
            if capacity <= 0:
                return False, ("Image too small: it cannot even hold the "
                               f"{sp.HEADER_BYTES}-byte header"), {}
            needed = sp.encoded_size(data, password)
            if needed > capacity:
                extra = f" (includes {sp.AEAD_OVERHEAD}-byte encryption envelope)" if password else ""
                return False, f"Data too large! Maximum: {capacity} bytes, Provided: {needed} bytes{extra}", {}

            framed, body_len, encrypted = sp.build_payload(self.MAGIC_NUMBER, data, password)
            bits = np.unpackbits(np.frombuffer(framed, dtype=np.uint8))

            img_array = np.array(img, dtype=np.uint8)
            flat = img_array.reshape(-1)
            order = self._pixel_order(flat.size, password, scatter)
            self._write_bits(flat, order, bits, bits_per_channel, matching)

            Image.fromarray(img_array, img.mode).save(output_path, 'PNG')

            self.last_used = body_len
            stats = {
                'data_size': body_len,
                'capacity': capacity,
                'utilization': f"{(body_len / capacity * 100):.1f}%" if capacity else "0.0%",
                'encrypted': encrypted,
                'encryption': 'AES-256-GCM (Argon2id)' if encrypted else 'none',
                'bits_per_channel': bits_per_channel,
                'scatter': scatter,
                'matching': matching,
                'image_size': f"{img.width}x{img.height}",
            }
            return True, f"Successfully embedded {body_len} bytes", stats

        except Exception as e:
            return False, f"Error embedding data: {str(e)}", {}

    def extract_data(
        self,
        image_path: str,
        password: Optional[str] = None,
        bits_per_channel: int = 1,
        scatter: bool = False,
    ) -> Tuple[bool, str, str]:
        """Extract hidden text. Returns ``(success, message, data)``."""
        try:
            with Image.open(image_path) as img:
                flat = np.array(img, dtype=np.uint8).reshape(-1)

            k = bits_per_channel
            if not 1 <= k <= 4:
                return False, "bits_per_channel must be between 1 and 4", ""
            if flat.size * k < sp.HEADER_BITS:
                return False, "No hidden data found (image too small)", ""

            # Scattered images may use the current (Argon2id) seed or the
            # legacy SHA-256 seed; try both.
            if scatter and password:
                orders = [lambda: self._pixel_order(flat.size, password, True),
                          lambda: self._pixel_order(flat.size, password, True, legacy=True)]
            else:
                orders = [lambda: self._pixel_order(flat.size, password, scatter)]

            last_error = "No hidden data found (invalid magic number)"
            for make_order in orders:
                order = make_order()
                header = np.packbits(self._read_bits(flat, order, sp.HEADER_BITS, k)).tobytes()
                try:
                    flag, length, checksum = sp.parse_header(header, self.MAGIC_NUMBER)
                except sp.PayloadError as e:
                    last_error = str(e)
                    continue

                total_bits = (sp.HEADER_BYTES + length) * 8
                if total_bits > flat.size * k:
                    return False, "No hidden data found (invalid length in header)", ""

                payload = np.packbits(self._read_bits(flat, order, total_bits, k)).tobytes()
                body = payload[sp.HEADER_BYTES:]
                try:
                    text = sp.decode_body(flag, body, checksum, password)
                except sp.PayloadError as e:
                    return False, str(e), ""
                return True, sp.success_message(flag, length), text

            if scatter:
                last_error += " — check the password and scatter setting"
            return False, last_error, ""

        except Exception as e:
            return False, f"Error extracting data: {str(e)}", ""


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
