#!/usr/bin/env python3
"""
Train the learned detectors shipped in learned_detector/.

Greyscale model (model_grey.npz), for every photo in the training half of
BOSSbase:

1. the cover is the photo as it is, or (half the time) after a JPEG save at a
   random quality from 70 to 95, because many photos people hide data in
   were JPEGs once, and a detector that has only seen pristine photos
   mistakes JPEG traces for hidden data;
2. 2PAC hides random data in it with LSB matching (in order from the top, or
   scattered) or adaptive embedding, at a random 0.05 to 0.5 bits per pixel;
3. the features of the cover and of the result are recorded as a pair.

The test half is never used here; benchmarks/run_benchmark.py measures the
model on it.

Colour model (model_colour.npz): the same, on 512 x 512 crops (up to six per
photo) of a folder of colour photographs, DIV2K's 800 training photos for the
shipped weights. Every crop of one photo stays on the same side of each
split, so the limits are set on photos the model has never seen.

    python benchmarks/train_learned_detector.py --boss /path/to/BOSSbase_1.01
    python benchmarks/train_learned_detector.py --photos /path/to/DIV2K_train_HR
"""
import glob
import argparse
import os
import shutil
import sys
import time
from multiprocessing import Pool

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402
import learned_detector as ld  # noqa: E402

TRAIN_METHODS = ('LSB matching', 'LSB matching, scattered', 'Adaptive')


CROP = 512
CROPS_PER_PHOTO = 6


def _crops(path):
    """Up to CROPS_PER_PHOTO non-overlapping CROP x CROP pieces of a colour photo."""
    from PIL import Image
    with Image.open(path) as img:
        pixels = np.asarray(img.convert('RGB'))
    h, w = pixels.shape[:2]
    rows, cols = h // CROP, w // CROP
    top, left = (h - rows * CROP) // 2, (w - cols * CROP) // 2
    pieces = [pixels[top + r * CROP:top + (r + 1) * CROP, left + c * CROP:left + (c + 1) * CROP]
              for r in range(rows) for c in range(cols)]
    return pieces[:CROPS_PER_PHOTO]


def _crop_count(path):
    from PIL import Image
    with Image.open(path) as img:
        w, h = img.size
    return min(CROPS_PER_PHOTO, (h // CROP) * (w // CROP))


def _load(source, item):
    """The cover pixels for one job: a BOSSbase photo, or one crop of a colour photo."""
    if isinstance(item, tuple):
        path, crop = item
        return _crops(path)[crop]
    return common.load(source, item)


def _pair(args):
    source, item, group, seed = args
    rng = np.random.default_rng(seed)
    work = common.workdir()
    try:
        pixels = _load(source, item)
        jpeg = int(rng.integers(70, 96)) if rng.random() < 0.5 else 0
        if jpeg:
            pixels = common.jpeg_round_trip(pixels, jpeg)
        method = TRAIN_METHODS[int(rng.integers(len(TRAIN_METHODS)))]
        bpp = float(rng.uniform(0.05, 0.45 if method == 'Adaptive' else 0.5))
        stego = common.embed(pixels, method, bpp, rng, work)
        if stego is None:
            return None
        return (group, jpeg, method, bpp, ld.features(pixels), ld.features(stego))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def extract(jobs, cache, workers):
    """Features of every (source, item, group, seed) job, cached in ``cache``."""
    if os.path.exists(cache):
        z = np.load(cache)
        print(f"Using cached features: {cache}")
        return {k: z[k] for k in z.files}
    rows, start = [], time.time()
    with Pool(workers) as pool:
        for n, row in enumerate(pool.imap_unordered(_pair, jobs, chunksize=4), 1):
            if row is not None:
                rows.append(row)
            if n % 250 == 0:
                print(f"  {n}/{len(jobs)} images, {time.time() - start:.0f} s")
    rows.sort(key=lambda r: r[0])
    data = {
        'ids': np.array([r[0] for r in rows]),
        'jpeg': np.array([r[1] for r in rows]),
        'method': np.array([r[2] for r in rows]),
        'bpp': np.array([r[3] for r in rows]),
        'cover': np.stack([r[4] for r in rows]),
        'stego': np.stack([r[5] for r in rows]),
    }
    np.savez_compressed(cache, **data)
    return data


# Share of clean photos each sensitivity may flag, on photos the model never saw.
FALSE_ALARMS = {'low': 0.005, 'medium': 0.01, 'high': 0.05}


def error(model, cover, stego):
    """Mean of the false-alarm and missed-detection rates with the score line at 0."""
    return 0.5 * ((model.scores(cover) > 0).mean() + (model.scores(stego) <= 0).mean())


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--boss', help='BOSSbase_1.01 folder (or set BOSSBASE_DIR)')
    parser.add_argument('--photos', help='folder of colour photos: train the colour model')
    parser.add_argument('--cache', default='train_features.npz', help='feature cache file')
    parser.add_argument('--out', help='where to save the model (default: the shipped file)')
    parser.add_argument('--workers', type=int, default=os.cpu_count())
    parser.add_argument('--members', type=int, default=51)
    args = parser.parse_args()

    if args.photos:
        kind = 'colour'
        paths = sorted(glob.glob(os.path.join(args.photos, '*.png')))
        if not paths:
            sys.exit(f"No .png photos in {args.photos}")
        jobs = [(None, (path, k), n, 100_000 + n * CROPS_PER_PHOTO + k)
                for n, path in enumerate(paths) for k in range(_crop_count(path))]
        source = f"{len(paths)} colour photos from {os.path.basename(os.path.normpath(args.photos))}"
    else:
        kind = 'grey'
        boss = common.boss_dir(args.boss)
        train_ids, _ = common.split()
        jobs = [(boss, int(i), int(i), 1000 + int(i)) for i in train_ids]
        source = 'BOSSbase 1.01, training half'
    data = extract(jobs, args.cache, args.workers)
    cover, stego, groups = data['cover'], data['stego'], data['ids']
    print(f"{len(cover)} cover/stego pairs from {len(np.unique(groups))} photos, "
          f"{cover.shape[1]} features")

    # A tenth of the training photos never train the model: they set the score
    # limits, so the false-alarm rates are measured on unseen photos. Splits
    # are by photo, so crops of one photo never sit on both sides.
    rng = np.random.default_rng(7)
    photos = np.unique(groups)
    calib = np.isin(groups, photos[rng.random(len(photos)) < 0.1])
    fit_c, fit_s = cover[~calib], stego[~calib]

    # Subspace size: chosen on a further held-out tenth of the remaining photos.
    left = np.unique(groups[~calib])
    held = np.isin(groups[~calib], left[rng.random(len(left)) < 0.1])
    best = None
    for subspace in (400, 800, 1600, 3200):
        m = ld.Ensemble.train(fit_c[~held], fit_s[~held], members=args.members,
                              subspace=subspace, seed=1)
        err = error(m, fit_c[held], fit_s[held])
        print(f"  subspace {subspace}: held-out error {err:.3f}")
        if best is None or err < best[0]:
            best = (err, subspace)

    model = ld.Ensemble.train(fit_c, fit_s, members=args.members, subspace=best[1], seed=1)
    clean = model.scores(cover[calib])
    hidden = model.scores(stego[calib])
    limits = {name: float(np.quantile(clean, 1 - rate)) for name, rate in FALSE_ALARMS.items()}
    for name, rate in FALSE_ALARMS.items():
        print(f"  {name}: limit {limits[name]:.3f}, flags {(clean > limits[name]).mean():.1%} of "
              f"clean and {(hidden > limits[name]).mean():.1%} of stego calibration photos "
              f"(target {rate:.1%} clean)")
    model.info.update({
        'kind': kind, 'trained_on': source,
        'pairs': int((~calib).sum()), 'calibration_images': int(calib.sum()),
        'held_out_error': round(float(best[0]), 4),
        'methods': list(TRAIN_METHODS), 'bpp': '0.05-0.5', 'jpeg_share': 0.5,
        'limits': {k: round(v, 4) for k, v in limits.items()},
        'false_alarms': FALSE_ALARMS,
    })
    out = args.out or ld.MODEL_PATHS[kind]
    model.save(out)
    print(f"Saved {out} (subspace {best[1]}, {os.path.getsize(out) / 1024:.0f} KB)")


if __name__ == '__main__':
    main()
