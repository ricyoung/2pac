"""
Shared pieces of the BOSSbase scripts: where the photos are, which ones are
for training and which for testing, and how 2PAC hides data in them.

BOSSbase 1.01 (Bas, Filler and Pevný, "Break Our Steganographic System",
2011) is 10,000 greyscale 512 x 512 photographs, the standard test set for
spatial-domain steganalysis. It is not redistributed here: download
BOSSbase_1.01.zip from https://dde.binghamton.edu/download/ImageDB/ and
unzip it, then point BOSSBASE_DIR (or --boss) at the folder of .pgm files.
"""
import io
import os
import sys
import tempfile

import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import stego_payload as sp                       # noqa: E402
from adaptive_steg import AdaptiveStegEmbedder   # noqa: E402
from dct_steg import DctStegEmbedder             # noqa: E402
from steg_embedder import StegEmbedder           # noqa: E402

SPLIT_SEED = 2026
N_IMAGES = 10_000


def boss_dir(path=None):
    path = path or os.environ.get('BOSSBASE_DIR')
    if not path or not os.path.isfile(os.path.join(path, '1.pgm')):
        sys.exit("Point --boss or BOSSBASE_DIR at the unzipped BOSSbase_1.01 folder "
                 "(it holds 1.pgm ... 10000.pgm).")
    return path


def split():
    """(train ids, test ids): a fixed half and half of 1..10000."""
    ids = np.random.default_rng(SPLIT_SEED).permutation(np.arange(1, N_IMAGES + 1))
    return np.sort(ids[:N_IMAGES // 2]), np.sort(ids[N_IMAGES // 2:])


def load(boss, image_id):
    with Image.open(os.path.join(boss, f'{image_id}.pgm')) as img:
        return np.array(img.convert('L'))


def jpeg_round_trip(pixels, quality):
    """The photo as it looks after being saved as a JPEG and opened again."""
    buf = io.BytesIO()
    Image.fromarray(pixels).save(buf, 'JPEG', quality=int(quality))
    buf.seek(0)
    with Image.open(buf) as img:
        return np.array(img.convert('L' if pixels.ndim == 2 else 'RGB'))


# Methods, as they are called in the reports. Each takes (cover path, payload
# bytes, output path) and returns (ok, message).
_lsb, _adaptive, _dct = StegEmbedder(), AdaptiveStegEmbedder(), DctStegEmbedder()
PASSWORD = 'benchmark password'


def _random_file(size, rng):
    return sp.Payload(sp.KIND_FILE, rng.integers(0, 256, size, dtype=np.uint8).tobytes(), 'r.bin')


METHODS = {
    'LSB':                  lambda c, p, o: _lsb.embed_data(c, p, o, password=PASSWORD),
    'LSB, scattered':       lambda c, p, o: _lsb.embed_data(c, p, o, password=PASSWORD, scatter=True),
    'LSB matching':         lambda c, p, o: _lsb.embed_data(c, p, o, password=PASSWORD, matching=True),
    'LSB matching, scattered': lambda c, p, o: _lsb.embed_data(c, p, o, password=PASSWORD,
                                                               matching=True, scatter=True),
    'Adaptive':             lambda c, p, o: _adaptive.embed_data(c, p, o, password=PASSWORD),
    'DCT':                  lambda c, p, o: _dct.embed_data(c, p, o, password=PASSWORD),
}


def payload_bytes(pixels, bpp):
    """Bytes of random data that make ``bpp`` hidden bits per pixel, counting the
    encryption overhead, which is part of what gets hidden."""
    total = int(pixels.size * bpp / 8)
    return max(1, total - sp.KEYED_OVERHEAD - sp.HEADER_BYTES - 8)


def embed(pixels, method, bpp, rng, workdir):
    """Hide ``bpp`` bits per pixel of random data. Returns the stego pixels, or None if it
    does not fit."""
    cover = os.path.join(workdir, 'cover.png')
    out = os.path.join(workdir, 'stego.png')
    Image.fromarray(pixels).save(cover, compress_level=1)
    ok, _msg, _ = METHODS[method](cover, _random_file(payload_bytes(pixels, bpp), rng), out)
    if not ok:
        return None
    with Image.open(out) as img:
        return np.array(img.convert('L' if pixels.ndim == 2 else 'RGB'))


def workdir():
    return tempfile.mkdtemp(prefix='2pac_bench_')
