"""
DCT-domain steganography for 2PAC.

Hides bits in mid-frequency DCT coefficients of the image's *luminance*
using quantization index modulation (QIM):

* The image is split into 8x8 blocks (the same grid JPEG uses) and each
  block's luminance gets an orthonormal 2-D DCT, which is JPEG's own DCT.
* Three mid-frequency coefficients per block each carry one bit. A
  coefficient is moved to the nearest point of the lattice for its bit:
  even multiples of STEP/2 mean 0, odd multiples mean 1.
* The change is applied equally to R, G and B. That alters luminance only
  (0.299 + 0.587 + 0.114 = 1), so the colour planes JPEG subsamples are
  untouched.
* After rounding to 8-bit pixels every bit is re-read and failing blocks
  are corrected, so extraction is exact.

Because the payload lives in JPEG's coefficient grid with a wide margin,
it survives moderate JPEG re-compression, which pixel-LSB data never does.
The trade-off is capacity: 3 bits per 8x8 block (~1.5 KB for 1 MP).

The legacy (pre-2026) DCT format never round-tripped, so no backward
compatibility is attempted.
"""

from typing import Optional, Tuple

import numpy as np
from PIL import Image
from scipy.fft import dctn, idctn

import stego_payload as sp

MAGIC_NUMBER = b'DPAC'
HEADER_SIZE = 12
POSITIONS = ((1, 2), (2, 1), (2, 2))
STEP = 24.0            # QIM step in orthonormal-DCT units
MAX_PASSES = 16

_LUMA = np.array([0.299, 0.587, 0.114])
_HALF = STEP / 2.0


# Kept for tests / callers that used the old helpers.
def _dct2d(block):
    return dctn(block, norm='ortho')


def _idct2d(block):
    return idctn(block, norm='ortho')


def _blocks(plane: np.ndarray, by: int, bx: int) -> np.ndarray:
    """(H, W) -> (by, bx, 8, 8) view of the full 8x8 blocks."""
    return plane[:by * 8, :bx * 8].reshape(by, 8, bx, 8).swapaxes(1, 2)


def _unblock(blocks: np.ndarray) -> np.ndarray:
    by, bx = blocks.shape[:2]
    return blocks.swapaxes(1, 2).reshape(by * 8, bx * 8)


def _read_coeffs(rgb: np.ndarray, by: int, bx: int) -> np.ndarray:
    """Return (by*bx, len(POSITIONS)) luminance DCT coefficients."""
    luma = rgb[..., :3].astype(np.float64) @ _LUMA
    coeffs = dctn(_blocks(luma, by, bx), axes=(-2, -1), norm='ortho')
    rows = [r for r, _ in POSITIONS]
    cols = [c for _, c in POSITIONS]
    return coeffs[:, :, rows, cols].reshape(by * bx, len(POSITIONS))


def _bits_from_coeffs(coeffs: np.ndarray) -> np.ndarray:
    return (np.round(coeffs / _HALF).astype(np.int64) & 1).astype(np.uint8)


class DctStegEmbedder:
    """QIM steganography in luminance DCT coefficients."""

    def __init__(self, quality: int = 85):
        # ``quality`` is kept for API compatibility; the embedding margin
        # (STEP) is fixed so extraction needs no parameters.
        self.quality = quality
        self.last_capacity = 0
        self.last_used = 0

    def _usable_positions(self):
        return list(POSITIONS)

    def calculate_capacity(self, image: Image.Image) -> int:
        width, height = image.size
        total_bits = (width // 8) * (height // 8) * len(POSITIONS)
        capacity = max(0, (total_bits - sp.HEADER_BITS) // 8)
        self.last_capacity = capacity
        return capacity

    def _encrypt_data(self, data: str, password: str) -> bytes:
        return sp.encrypt(data.encode('utf-8'), password)

    def _decrypt_data(self, encrypted_data: bytes, password: str) -> str:
        return sp.decrypt(encrypted_data, password).decode('utf-8', errors='replace')

    # ------------------------------------------------------------------

    def embed_data(
        self,
        image_path: str,
        data: sp.PayloadLike,
        output_path: str,
        password: Optional[str] = None,
    ) -> Tuple[bool, str, dict]:
        """Hide text or a ``stego_payload.Payload`` in luminance DCT coefficients."""
        try:
            data = sp.as_payload(data)
            with Image.open(image_path) as src:
                img = src.convert('RGBA' if src.mode in ('RGBA', 'LA', 'PA') else 'RGB')

            width, height = img.size
            by, bx = height // 8, width // 8
            if by < 1 or bx < 1:
                return False, "Image too small (minimum 8x8 pixels)", {}

            capacity = self.calculate_capacity(img)
            if capacity <= 0:
                return False, ("Image too small: it cannot even hold the "
                               f"{sp.HEADER_BYTES}-byte header"), {}
            needed = sp.encoded_size(data, password)
            if needed > capacity:
                return False, (
                    f"Data too large! Maximum: {capacity} bytes, Provided: {needed} bytes"
                ), {}

            framed = sp.build(MAGIC_NUMBER, data, password)
            body_len, encrypted = framed.size, framed.encrypted
            bits = np.unpackbits(np.frombuffer(framed.stream, dtype=np.uint8))
            n_slots = by * bx * len(POSITIONS)
            target = np.zeros(n_slots, dtype=np.uint8)
            target[:bits.size] = bits
            active = np.zeros(n_slots, dtype=bool)
            active[:bits.size] = True
            target = target.reshape(by * bx, len(POSITIONS))
            active = active.reshape(by * bx, len(POSITIONS))

            rgb = np.array(img, dtype=np.float64)
            out = rgb.copy()
            basis = self._basis()
            failing = active.any(axis=1)

            for attempt in range(MAX_PASSES):
                coeffs = _read_coeffs(np.round(out), by, bx)
                scaled = coeffs / _HALF
                nearest = np.round(scaled)
                margin = np.abs(scaled - nearest)          # 0 = on the lattice
                wrong = ((nearest.astype(np.int64) & 1) != target) | (margin > 0.25)
                failing = (wrong & active).any(axis=1)
                if not failing.any():
                    break

                if attempt >= 2:
                    # A block that still fails is clipping at 0/255: pull it
                    # toward mid-grey so the change has room, then re-measure.
                    blocks_rgb = out[:by * 8, :bx * 8, :3].reshape(by, 8, bx, 8, 3).swapaxes(1, 2)
                    fb = failing.reshape(by, bx)
                    blocks_rgb[fb] = 128 + (blocks_rgb[fb] - 128) * 0.85
                    out[:by * 8, :bx * 8, :3] = blocks_rgb.swapaxes(1, 2).reshape(by * 8, bx * 8, 3)
                    coeffs = _read_coeffs(out, by, bx)
                    scaled = coeffs / _HALF
                    nearest = np.round(scaled)

                # Nearest lattice point with the right parity.
                k = nearest.copy()
                bad_parity = (k.astype(np.int64) & 1) != target
                k[bad_parity] += np.where(scaled[bad_parity] >= k[bad_parity], 1, -1)
                delta = np.where(active, k * _HALF - coeffs, 0.0)
                delta[~failing] = 0.0

                spatial = np.einsum('np,pij->nij', delta, basis).reshape(by, bx, 8, 8)
                out[:by * 8, :bx * 8, :3] += _unblock(spatial)[..., None]
                np.clip(out, 0, 255, out=out)

            final = np.round(out).astype(np.uint8)
            check = _bits_from_coeffs(_read_coeffs(final, by, bx))
            if np.any((check != target) & active):
                return False, "Could not embed reliably in this image (too many saturated blocks)", {}

            Image.fromarray(final, img.mode).save(output_path, 'PNG')

            diff = final[..., :3].astype(np.float64) - rgb[..., :3]
            mse = float(np.mean(diff ** 2))
            psnr = float('inf') if mse == 0 else 10 * np.log10(255.0 ** 2 / mse)

            self.last_used = body_len
            blocks_used = int(np.ceil(bits.size / len(POSITIONS)))
            stats = {
                'data_size': body_len,
                'capacity': capacity,
                'utilization': f"{(body_len / capacity * 100):.1f}%" if capacity else "N/A",
                'encrypted': encrypted,
                'blocks_used': blocks_used,
                'total_blocks': by * bx,
                'psnr_db': round(psnr, 1),
                'image_size': f"{width}x{height}",
            }
            return True, f"Successfully embedded {body_len} bytes in DCT coefficients", stats

        except Exception as e:
            return False, f"Error embedding data: {str(e)}", {}

    def extract_payload(
        self,
        image_path: str,
        password: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[sp.Payload]]:
        """Extract the hidden text or file. Returns ``(success, message, payload)``."""
        try:
            with Image.open(image_path) as img:
                rgb = np.asarray(img.convert('RGB'))

            by, bx = rgb.shape[0] // 8, rgb.shape[1] // 8
            n_slots = by * bx * len(POSITIONS)

            def read(n_bytes):
                # Transform only the block rows that hold these bits. Doing
                # the whole image first cost ~10 GB on a 169 MP image, even
                # when it held no payload at all.
                n_bits = n_bytes * 8
                rows = min(by, -(-n_bits // (bx * len(POSITIONS))))
                bits = _bits_from_coeffs(_read_coeffs(rgb[:rows * 8], rows, bx)).reshape(-1)
                return np.packbits(bits[:n_bits]).tobytes()

            if by < 1 or bx < 1 or n_slots < sp.HEADER_BITS:
                return False, "No hidden data found (image too small)", None
            try:
                payload, flag = sp.read_stream(read, n_slots // 8, MAGIC_NUMBER, password)
            except sp.PayloadError as e:
                return False, str(e), None
            return True, sp.success_message(payload, flag), payload

        except Exception as e:
            return False, f"Error extracting data: {str(e)}", None

    def extract_data(
        self,
        image_path: str,
        password: Optional[str] = None,
    ) -> Tuple[bool, str, str]:
        """Extract hidden text; see :meth:`extract_payload` for files."""
        ok, msg, payload = self.extract_payload(image_path, password)
        return ok, msg, sp.text_of(payload)

    @staticmethod
    def _basis() -> np.ndarray:
        """(len(POSITIONS), 8, 8) spatial patterns of each unit coefficient."""
        out = np.zeros((len(POSITIONS), 8, 8))
        for i, (r, c) in enumerate(POSITIONS):
            unit = np.zeros((8, 8))
            unit[r, c] = 1.0
            out[i] = idctn(unit, norm='ortho')
        return out
