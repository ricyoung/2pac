#!/usr/bin/env python3
"""
Reversible Data Hiding (RDH) Embedder for 2PAC

Hides and extracts data in images using histogram shifting on the green
channel.  Unlike LSB steganography, RDH is *lossless*: after the hidden
data is extracted the original image can be perfectly restored.

Algorithm (histogram shifting):
  1. Build the histogram of the green channel.
  2. Find the *peak* (most frequent pixel value) and *zero* (least
     frequent pixel value).
  3. Shift every histogram bin between peak and zero by ±1 to create a
     one-pixel gap next to the peak.
  4. Embed data bits at peak-value pixels: bit 1 → shift the pixel into
     the gap; bit 0 → leave it unchanged.
  5. Extraction reads the peak / gap pixels, then reverses the histogram
     shift to recover the original image exactly.

Peak and zero values are stored in PNG text metadata so the extractor
can locate the embedded bits without access to the original image.
"""

import hashlib
from typing import Optional, Tuple

import numpy as np
from PIL import Image
from PIL.PngImagePlugin import PngInfo

import stego_payload as sp


class RdhEmbedder:
    """Reversible Data Hiding via histogram shifting (green channel)."""

    MAGIC_NUMBER = b'RPAC'
    # Header layout in the bit-stream:
    #   MAGIC (4 B) | encrypted_flag (1 B) | data_length (4 B LE) | checksum (8 B)
    HEADER_SIZE = 12  # data_length (4) + checksum (8)
    _HEADER_BYTES = 4 + 1 + 4 + 8  # magic + flag + length + checksum = 17
    _HEADER_BITS = _HEADER_BYTES * 8  # 136

    def __init__(self):
        self.last_capacity: int = 0
        self.last_used: int = 0

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def calculate_capacity(self, image: Image.Image) -> int:
        """Return the maximum payload size in bytes for *image*.

        Capacity equals the number of peak-value pixels in the green
        channel minus the header overhead, divided by 8.
        """
        if image.mode not in ('RGB', 'RGBA'):
            image = image.convert('RGB')

        green = np.array(image, dtype=np.uint8)[:, :, 1]
        hist = np.bincount(green.ravel(), minlength=256)
        peak_count = int(hist.max())

        capacity = max(0, (peak_count - self._HEADER_BITS) // 8)
        self.last_capacity = capacity
        return capacity

    def embed_data(
        self,
        image_path: str,
        data: sp.PayloadLike,
        output_path: str,
        password: Optional[str] = None,
    ) -> Tuple[bool, str, dict]:
        """Embed *data* (text or a ``stego_payload.Payload``) using RDH.

        RDH is reversible, not covert: the PNG carries ``rdh_peak`` /
        ``rdh_zero`` text chunks that extraction needs, and those mark the
        file as an RDH image even when the payload itself is encrypted.

        Returns ``(success, message, stats_dict)``.
        """
        try:
            img = Image.open(image_path)
            if img.mode not in ('RGB', 'RGBA'):
                img = img.convert('RGB')

            img_array = np.array(img, dtype=np.uint8)
            green = img_array[:, :, 1].copy()

            # --- locate peak / zero ------------------------------------
            peak, zero = self._find_peak_zero(green)
            if peak == zero:
                return False, "Image has no histogram variance; cannot embed", {}

            peak_count = int(np.sum(green == peak))
            capacity = max(0, (peak_count - self._HEADER_BITS) // 8)

            # --- prepare payload ---------------------------------------
            data = sp.as_payload(data)
            needed = sp.encoded_size(data, password)
            if needed > capacity:
                return (
                    False,
                    f"Data too large! Maximum: {capacity} bytes, "
                    f"Provided: {needed} bytes",
                    {},
                )
            framed = sp.build(self.MAGIC_NUMBER, data, password)
            data_length, is_encrypted = framed.size, framed.encrypted
            bit_string = np.unpackbits(np.frombuffer(framed.stream, dtype=np.uint8))

            # --- histogram shift + embedding ---------------------------
            self._shift_histogram(green, peak, zero)
            self._embed_bits(green, peak, zero, bit_string)

            # --- save --------------------------------------------------
            img_array[:, :, 1] = green
            out_img = Image.fromarray(img_array, img.mode)

            meta = PngInfo()
            meta.add_text('rdh_peak', str(peak))
            meta.add_text('rdh_zero', str(zero))
            out_img.save(output_path, 'PNG', pnginfo=meta)

            self.last_used = data_length
            stats = {
                'data_size': data_length,
                'capacity': capacity,
                'utilization': f"{data_length / capacity * 100:.1f}%"
                if capacity
                else "0.0%",
                'encrypted': is_encrypted,
                'peak': peak,
                'zero': zero,
                'image_size': f"{img.width}x{img.height}",
            }
            return True, f"Successfully embedded {data_length} bytes", stats

        except Exception as exc:
            return False, f"Error embedding data: {exc}", {}

    def extract_payload(
        self,
        image_path: str,
        password: Optional[str] = None,
        restore_path: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[sp.Payload]]:
        """Extract the hidden text or file from an RDH stego image.

        If *restore_path* is given the perfectly restored image is also
        written there (the key reversibility guarantee of RDH). Restoring
        needs only the image, not the password.

        Returns ``(success, message, payload)``.
        """
        try:
            img = Image.open(image_path)

            # Read side-information from PNG metadata (untrusted: validate)
            try:
                peak = int(img.text['rdh_peak'])
                zero = int(img.text['rdh_zero'])
            except (AttributeError, KeyError, TypeError, ValueError):
                return False, "No RDH data found (missing metadata)", None
            if not (0 <= peak <= 255 and 0 <= zero <= 255) or peak == zero:
                return False, "No RDH data found (invalid metadata)", None

            img_array = np.array(img, dtype=np.uint8)
            if img_array.ndim != 3 or img_array.shape[2] < 3:
                return False, "No RDH data found (not an RGB image)", None
            green = img_array[:, :, 1].copy()

            gap = peak + 1 if zero > peak else peak - 1
            slots = int(np.count_nonzero((green == peak) | (green == gap)))

            def read(n_bytes):
                bits = self._extract_bits(green, peak, zero, n_bytes * 8)
                return np.packbits(bits).tobytes()

            try:
                payload, flag = sp.read_stream(read, slots // 8, self.MAGIC_NUMBER, password)
                result = (True, sp.success_message(payload, flag), payload)
            except sp.PayloadError as exc:
                result = (False, str(exc), None)

            # --- reverse histogram shift (restore image) ----------------
            # The shift is undone from peak/zero alone, so this works even
            # when the payload cannot be read (e.g. no password).
            if restore_path:
                self._reverse_shift(green, peak, zero)
                img_array[:, :, 1] = green
                Image.fromarray(img_array, img.mode).save(restore_path, 'PNG')

            return result

        except Exception as exc:
            return False, f"Error extracting data: {exc}", None

    def extract_data(
        self,
        image_path: str,
        password: Optional[str] = None,
        restore_path: Optional[str] = None,
    ) -> Tuple[bool, str, str]:
        """Extract hidden text; see :meth:`extract_payload` for files."""
        ok, msg, payload = self.extract_payload(image_path, password, restore_path)
        return ok, msg, sp.text_of(payload)

    # ------------------------------------------------------------------
    # Histogram helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _find_peak_zero(green: np.ndarray) -> Tuple[int, int]:
        """Return ``(peak, zero)`` pixel values for histogram shifting.

        *peak* is the most frequent value.  *zero* is a value with
        **exactly 0 pixels** on whichever side of the peak allows a
        valid shift (i.e. won't push pixel values outside 0-255).
        A true zero-count bin is required for perfect reversibility.
        If no such bin exists, returns ``(peak, peak)`` → capacity 0.
        """
        hist = np.bincount(green.ravel(), minlength=256)
        peak = int(np.argmax(hist))

        # Candidate on the right: zero > peak, need zero <= 254
        right_zero: Optional[int] = None
        if peak < 254:
            candidates = np.where(hist[peak + 1 : 255] == 0)[0]
            if len(candidates) > 0:
                right_zero = peak + 1 + int(candidates[0])

        # Candidate on the left: zero < peak, need zero >= 1
        left_zero: Optional[int] = None
        if peak > 1:
            candidates = np.where(hist[1:peak] == 0)[0]
            if len(candidates) > 0:
                # Pick the one closest to peak for minimal shift distance
                left_zero = 1 + int(candidates[-1])

        if right_zero is not None and left_zero is not None:
            # Prefer the closer zero point (less histogram distortion)
            if (right_zero - peak) <= (peak - left_zero):
                return peak, right_zero
            return peak, left_zero
        if right_zero is not None:
            return peak, right_zero
        if left_zero is not None:
            return peak, left_zero

        # No zero-count bin found → cannot guarantee reversibility
        return peak, peak

    @staticmethod
    def _shift_histogram(green: np.ndarray, peak: int, zero: int) -> None:
        """Shift histogram bins between *peak* and *zero* to create a gap.

        Mutates *green* in place.
        """
        if zero > peak:
            # Shift bins (peak, zero) up by 1 → gap at peak+1
            green[(green > peak) & (green < zero)] += 1
        else:
            # Shift bins (zero, peak) down by 1 → gap at peak-1
            green[(green > zero) & (green < peak)] -= 1

    @staticmethod
    def _embed_bits(
        green: np.ndarray, peak: int, zero: int, bits: np.ndarray
    ) -> None:
        """Embed *bits* (uint8 0/1 array) into peak-value pixels (in place).

        bit 1 → shift pixel into the gap (peak±1); bit 0 → leave as-is.
        Pixels are scanned in row-major (C) order.
        """
        gap = peak + 1 if zero > peak else peak - 1
        flat = green.reshape(-1)
        idx = np.flatnonzero(flat == peak)[: len(bits)]
        flat[idx[np.asarray(bits[: len(idx)], dtype=bool)]] = gap

    @staticmethod
    def _extract_bits(
        green: np.ndarray, peak: int, zero: int, count: int
    ) -> np.ndarray:
        """Read up to *count* bits from peak / gap pixels (row-major)."""
        gap = peak + 1 if zero > peak else peak - 1
        flat = green.reshape(-1)
        idx = np.flatnonzero((flat == peak) | (flat == gap))[:count]
        return (flat[idx] == gap).astype(np.uint8)

    @staticmethod
    def _reverse_shift(green: np.ndarray, peak: int, zero: int) -> None:
        """Undo the histogram shift **and** the embedding, restoring the
        original pixel values.  Mutates *green* in place.

        Order matters:
        1. Move gap pixels back to peak (undo embedding).
        2. Shift the displaced bins back (undo histogram shift).

        The loop ranges deliberately exclude the far boundary (zero ± 1)
        because the zero-count bin contributed no pixels during the
        forward shift, so the neighbouring bin is untouched.
        """
        if zero > peak:
            # gap = peak+1; displaced bins are peak+2 .. zero
            green[green == peak + 1] = peak
            green[(green > peak + 1) & (green <= zero)] -= 1
        else:
            # gap = peak-1; displaced bins are zero .. peak-2
            green[green == peak - 1] = peak
            green[(green < peak - 1) & (green >= zero)] += 1

    # ------------------------------------------------------------------
    # Encryption (shared AES-GCM scheme, see stego_payload)
    # ------------------------------------------------------------------

    @staticmethod
    def _encrypt_data(data: str, password: str) -> bytes:
        """AES-256-GCM with an Argon2id key (see stego_payload)."""
        return sp.encrypt(data.encode('utf-8'), password)

    @staticmethod
    def _decrypt_data(encrypted_data: bytes, password: str) -> str:
        return sp.decrypt(encrypted_data, password).decode('utf-8', errors='replace')

    # ------------------------------------------------------------------
    # Bit / byte helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _bits_to_bytes(bit_string: str) -> bytearray:
        out = bytearray()
        for i in range(0, len(bit_string), 8):
            chunk = bit_string[i : i + 8]
            if len(chunk) == 8:
                out.append(int(chunk, 2))
        return out
