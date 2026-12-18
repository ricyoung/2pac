#!/usr/bin/env python3
"""
Check the colour model on a folder of colour photos it was not trained on.

The shipped colour model was trained on Pexels photos; the shipped report uses
the 24 Kodak photos (lossless PNG scans of film) and 100 DIV2K photos (PNGs),
different sources, so the false-alarm rate here says how the limits hold up
away from the training photos. Each photo is scored as it is and after a JPEG
save at quality 85, then with data hidden by LSB matching and adaptive
embedding, in the photo as it is and in the photo after the JPEG save (the
usual case: a photo that was a JPEG, saved as PNG with data hidden in it).
Larger photos are cut to their centre 1000 x 1000 pixels.

    python benchmarks/colour_check.py /path/to/kodak
"""
import argparse
import glob
import os
import shutil
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402
import learned_detector as ld  # noqa: E402

CASES = (('LSB matching', 0.1), ('LSB matching', 0.3), ('Adaptive', 0.1), ('Adaptive', 0.3))
SIDE = 1000


def _load(path):
    with Image.open(path) as img:
        img = img.convert('RGB')
        w, h = img.size
        cw, ch = min(w, SIDE), min(h, SIDE)
        left, top = (w - cw) // 2, (h - ch) // 2
        return np.asarray(img.crop((left, top, left + cw, top + ch)))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('photos', help='folder of colour .png photos')
    args = parser.parse_args()
    paths = sorted(glob.glob(os.path.join(args.photos, '*.png')))
    if not paths:
        sys.exit(f"No .png photos in {args.photos}")
    limits = {k: ld.limit(k, 'colour') for k in ('low', 'medium', 'high')}
    rng = np.random.default_rng(3)
    scores = {}
    work = common.workdir()
    try:
        for path in paths:
            pixels = _load(path)
            was_jpeg = common.jpeg_round_trip(pixels, 85)
            scores.setdefault('Clean photo', []).append(ld.score(pixels))
            scores.setdefault('Clean photo that was a JPEG (quality 85)', []).append(
                ld.score(was_jpeg))
            for cover, label in ((pixels, ''), (was_jpeg, ', in a photo that was a JPEG')):
                for method, bpp in CASES:
                    stego = common.embed(cover, method, bpp, rng, work)
                    if stego is not None:
                        scores.setdefault(f'{method}, {bpp} bits per value{label}',
                                          []).append(ld.score(stego))
    finally:
        shutil.rmtree(work, ignore_errors=True)

    print(f"{len(paths)} photos from {os.path.basename(os.path.normpath(args.photos))}\n")
    print("| Photos | Count | Flagged, low | Flagged, medium | Flagged, high |")
    print("|---|---|---|---|---|")
    for name, values in scores.items():
        v = np.array(values)
        print(f"| {name} | {len(v)} | " + " | ".join(
            f"{(v > limits[k]).mean():.0%}" for k in ('low', 'medium', 'high')) + " |")


if __name__ == '__main__':
    main()
