#!/usr/bin/env python3
"""
Content-adaptive steganography inside JPEG files.

Most photos are shared as JPEGs, and a JPEG stores 8x8 blocks of DCT
coefficients, not pixels. Hiding in the pixels and saving as JPEG destroys
the data; hiding in the coefficients themselves does not, as long as the
file is not re-compressed. This mode does that, with the same two parts as
2PAC's adaptive mode for PNG files:

1. **A cost for changing each coefficient.** J-UNIWARD (Holub, Fridrich and
   Denemark, "Universal Distortion Function for Steganography in an
   Arbitrary Domain", 2014). A change of one coefficient by 1 changes a
   whole 8x8 block of pixels; three directional Daubechies-8 wavelet filters
   measure how much that change disturbs the picture's own fine detail,
   relative to how much detail is already there. Changes in busy texture
   are cheap, changes in smooth sky or skin are expensive.
2. **A code that picks which coefficients to change.** The same
   syndrome-trellis code as ``adaptive_steg`` (Filler, Judas and Fridrich,
   2011): the cheapest set of ±1 changes whose coefficient parities spell
   out the message.

Only the brightness (Y) coefficients are used. Colour coefficients are left
alone, quantisation tables are kept, and the output is a JPEG with the same
quality as the input. A non-JPEG input is first saved as a JPEG (quality 90
by default), so the hidden data lives in that JPEG, not in the original.

A password is required, as for the PNG adaptive mode. Layout, all in the
parity of the Y coefficients taken block by block:

    salt (16 bytes)      first 128 coefficients, in plain order
    header (20 bytes)    next 160 coefficients in the keyed order
    body                 syndrome-trellis coded over the following ones

The data survives copying and uploading the file as it is. It does not
survive anything that decodes and re-encodes the JPEG: editing, resizing,
or a site that recompresses uploads.
"""
import os
import tempfile
from typing import Optional, Tuple

import numpy as np
from PIL import Image
from numpy.lib.stride_tricks import sliding_window_view
from scipy.fft import idctn
from scipy.signal import convolve2d, oaconvolve

import stego_payload as sp
from adaptive_steg import CHUNK_BITS, CONSTRAINT_HEIGHT, MIN_WIDTH, _plan, stc_embed, stc_extract

try:
    import jpeglib
except ImportError:          # optional: pip install jpeglib
    jpeglib = None

MAGIC_NUMBER = b'JPAC'       # bound into the encryption, never written to the file
SALT_VALUES = sp.KEYED_SALT * 8
HEADER_VALUES = sp.KEYED_HEADER * 8
DEFAULT_QUALITY = 90         # for inputs that are not JPEGs yet
LIMIT = 1023                 # largest coefficient magnitude a baseline JPEG stores
SIGMA = 2.0 ** -6            # J-UNIWARD's stabilising constant
WET_COST = 1e8               # cost ceiling, relative to the cheapest change
_BLOCK_ROWS = 32             # block rows costed at once (bounds memory)

# Daubechies-8 decomposition high-pass filter, as in the J-UNIWARD reference
# implementation (PyWavelets: Wavelet('db8').dec_hi). The low-pass filter is
# its quadrature mirror.
_HPDF = np.array([-0.0544158422, 0.3128715909, -0.6756307363, 0.5853546837, 0.0158291053,
                  -0.2840155430, -0.0004724846, 0.1287474266, 0.0173693010, -0.0440882539,
                  -0.0139810279, 0.0087460940, 0.0048703530, -0.0003917404, -0.0006754494,
                  -0.0001174768])
_LPDF = ((-1.0) ** np.arange(_HPDF.size)) * _HPDF[::-1]
# (vertical filter, horizontal filter) of the LH, HL and HH directional filters.
_FILTERS = ((_LPDF, _HPDF), (_HPDF, _LPDF), (_HPDF, _HPDF))
_PAD = _HPDF.size - 1        # 15: a 'full' filter response reaches this far
_SPAN = 8 + _PAD             # 23: the rows and columns one block change affects


def available() -> bool:
    return jpeglib is not None


def _require():
    if jpeglib is None:
        raise RuntimeError("JPEG adaptive mode needs the jpeglib package: pip install jpeglib")


def _spatial(coeffs: np.ndarray, quant: np.ndarray) -> np.ndarray:
    """Decompress Y coefficients (by, bx, 8, 8) to unrounded pixels (8by, 8bx)."""
    blocks = idctn(coeffs.astype(np.float64) * quant, axes=(2, 3), norm='ortho') + 128.0
    by, bx = coeffs.shape[:2]
    return blocks.transpose(0, 2, 1, 3).reshape(by * 8, bx * 8)


def _impacts(quant: np.ndarray) -> list:
    """|wavelet response| of a +1 change to each of the 64 coefficients, per filter:
    three arrays of shape (64, 23 * 23)."""
    out = []
    for vertical, horizontal in _FILTERS:
        kernel = np.outer(vertical, horizontal)
        rows = []
        for u in range(8):
            for v in range(8):
                unit = np.zeros((8, 8))
                unit[u, v] = 1.0
                pattern = idctn(unit, norm='ortho') * quant[u, v]
                rows.append(np.abs(convolve2d(pattern, kernel, mode='full')).reshape(-1))
        out.append(np.array(rows))
    return out


def juniward_costs(coeffs: np.ndarray, quant: np.ndarray) -> np.ndarray:
    """Cost of changing each Y coefficient by ±1; same shape as ``coeffs`` (by, bx, 8, 8)."""
    pixels = _spatial(coeffs, quant)
    padded = np.pad(pixels, _PAD, mode='symmetric')
    by, bx = coeffs.shape[:2]
    costs = np.zeros((by, bx, 64))
    for (vertical, horizontal), impact in zip(_FILTERS, _impacts(quant)):
        # Full-size response of the cover, aligned with the 23x23 impacts.
        response = oaconvolve(oaconvolve(padded, vertical[:, None], mode='valid'),
                              horizontal[None, :], mode='valid')
        inverse = 1.0 / (SIGMA + np.abs(response))
        windows = sliding_window_view(inverse, (_SPAN, _SPAN))[::8, ::8]
        for top in range(0, by, _BLOCK_ROWS):
            part = windows[top:top + _BLOCK_ROWS].reshape(-1, _SPAN * _SPAN)
            costs[top:top + _BLOCK_ROWS] += (part @ impact.T).reshape(-1, bx, 64)
    costs = costs.reshape(by, bx, 8, 8)
    floor = max(float(costs.min()), 1e-12)
    return np.minimum(costs / floor, WET_COST).astype(np.float32)


def is_jpeg(path: str) -> bool:
    try:
        with Image.open(path) as img:
            return img.format == 'JPEG'
    except Exception:
        return False


class JpegAdaptiveStegEmbedder:
    """Content-adaptive ±1 embedding in JPEG coefficients (J-UNIWARD costs, STCs)."""

    MAGIC_NUMBER = MAGIC_NUMBER

    def __init__(self):
        self.last_capacity = 0
        self.last_used = 0

    @staticmethod
    def _capacity_for(values: int) -> int:
        cover = values - SALT_VALUES - HEADER_VALUES
        body = max(0, cover // (MIN_WIDTH * CHUNK_BITS)) * CHUNK_BITS // 8
        return max(0, body + sp.KEYED_SALT + sp.KEYED_HEADER - sp.HEADER_BYTES) if body else 0

    def calculate_capacity(self, image) -> int:
        """Largest ``stego_payload.encoded_size`` the JPEG made from ``image`` can carry.

        ``image`` is a path or a PIL image. Like the PNG adaptive mode this is
        a ceiling: the data hides best well below it.
        """
        if isinstance(image, str) and is_jpeg(image):
            _require()
            values = jpeglib.read_dct(image).Y.size
        else:
            if isinstance(image, str):
                with Image.open(image) as img:
                    size = img.size
            else:
                size = image.size
            values = (-(-size[0] // 8) * 8) * (-(-size[1] // 8) * 8)
        self.last_capacity = self._capacity_for(values)
        return self.last_capacity

    @staticmethod
    def _as_jpeg(image_path: str, quality: int, workdir: str) -> str:
        """``image_path`` if it is a JPEG already, else a JPEG copy of it."""
        if is_jpeg(image_path):
            return image_path
        path = os.path.join(workdir, 'cover.jpg')
        with Image.open(image_path) as img:
            img.convert('L' if img.mode in ('L', 'LA', 'I', 'I;16') else 'RGB').save(
                path, 'JPEG', quality=int(quality))
        return path

    @staticmethod
    def _nudge(values: np.ndarray, want_bits: np.ndarray, rng) -> np.ndarray:
        """Give ``values`` the parities ``want_bits`` by adding or subtracting 1."""
        vals = values.astype(np.int32)
        step = rng.choice(np.array([-1, 1], dtype=np.int32), size=vals.size)
        step[vals >= LIMIT] = -1
        step[vals <= -LIMIT] = 1
        return np.where((vals & 1) != want_bits, vals + step, vals).astype(values.dtype)

    def embed_data(
        self,
        image_path: str,
        data: sp.PayloadLike,
        output_path: str,
        password: Optional[str] = None,
        quality: int = DEFAULT_QUALITY,
    ) -> Tuple[bool, str, dict]:
        """Hide ``data`` and write a JPEG to ``output_path``. Returns ``(success, message, stats)``."""
        try:
            _require()
            if not password:
                return False, ("JPEG adaptive mode needs a password: the coefficient order that "
                               "makes it hard to find is derived from it"), {}
            with tempfile.TemporaryDirectory(prefix='2pac_jpeg_') as work:
                source = self._as_jpeg(image_path, quality, work)
                jpeg = jpeglib.read_dct(source)
                converted = source != image_path

                payload = sp.as_payload(data)
                capacity = self._capacity_for(jpeg.Y.size)
                needed = sp.encoded_size(payload, password)
                if needed > capacity:
                    return False, (f"Data too large! Maximum: {capacity} bytes, Provided: {needed} "
                                   "bytes (JPEG adaptive mode holds about one bit per two "
                                   "brightness coefficients)"), {}

                framed = sp.build(self.MAGIC_NUMBER, payload, password)
                header, body = framed.tail[:sp.KEYED_HEADER], framed.tail[sp.KEYED_HEADER:]
                coeffs = np.array(jpeg.Y)
                quant = jpeg.qt[int(np.asarray(jpeg.quant_tbl_no).reshape(-1)[0])].astype(np.float64)
                costs = juniward_costs(coeffs, quant).reshape(-1)[SALT_VALUES:]
                flat = coeffs.reshape(-1)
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

                message = bits_of(body)
                pad = chunks * CHUNK_BITS - message.size
                message = np.concatenate([message, rng.integers(0, 2, pad, dtype=np.uint8)])
                message = message.reshape(chunks, CHUNK_BITS)

                length = CHUNK_BITS * width
                body_at = order[HEADER_VALUES:HEADER_VALUES + chunks * length].reshape(chunks, length)
                del order
                batch = max(1, 96_000_000 // (length << CONSTRAINT_HEIGHT))
                for start in range(0, chunks, batch):
                    at = body_at[start:start + batch]
                    values = rest[at]
                    stego_bits = stc_embed((values & 1).astype(np.uint8), costs[at],
                                           message[start:start + batch], width)
                    rest[at] = self._nudge(values.reshape(-1), stego_bits.reshape(-1),
                                           rng).reshape(at.shape)

                jpeg.Y = coeffs
                jpeg.write_dct(output_path)

            changed = int(np.count_nonzero(flat != before))
            self.last_used = framed.size
            stats = {
                'data_size': framed.size,
                'capacity': capacity,
                'utilization': f"{(framed.size / capacity * 100):.1f}%" if capacity else "0.0%",
                'encrypted': True,
                'encryption': 'AES-256-GCM (Argon2id)',
                'kind': 'file' if payload.is_file else 'text',
                'coefficients_changed': changed,
                'coefficients': int(flat.size),
                'bits_per_change': round(len(framed.stream) * 8 / changed, 2) if changed else 0.0,
                'converted_to_jpeg': converted,
                'quality': int(quality) if converted else None,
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
                return False, "JPEG adaptive mode needs the password the data was hidden with", None
            if not is_jpeg(image_path):
                return False, "No JPEG adaptive data found (not a JPEG file)", None
            _require()
            flat = np.array(jpeglib.read_dct(image_path).Y).reshape(-1)
            rest = flat[SALT_VALUES:]
            if rest.size < HEADER_VALUES + MIN_WIDTH * CHUNK_BITS:
                return False, "No hidden data found (image too small)", None

            salt = np.packbits((flat[:SALT_VALUES] & 1).astype(np.uint8)).tobytes()
            key, seed = sp.keyed_derive(password, salt)
            order = np.random.default_rng(seed).permutation(rest.size)
            try:
                length = sp.keyed_open_header(
                    self.MAGIC_NUMBER, key,
                    np.packbits((rest[order[:HEADER_VALUES]] & 1).astype(np.uint8)).tobytes())
            except sp.PayloadError:
                return False, sp.not_found_message(password), None

            chunks, width = _plan(length, rest.size - HEADER_VALUES)
            if not width or length * 8 > chunks * CHUNK_BITS:
                return False, "Hidden data is damaged (length exceeds the image)", None
            span = CHUNK_BITS * width
            body_at = order[HEADER_VALUES:HEADER_VALUES + chunks * span].reshape(chunks, span)
            bits = stc_extract((rest[body_at] & 1).astype(np.uint8), width).reshape(-1)[:length * 8]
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
