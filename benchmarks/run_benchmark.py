#!/usr/bin/env python3
"""
Measure 2PAC's hiding methods against RAT Finder on BOSSbase.

Every photo comes from the test half of BOSSbase, which the learned detector
never saw. For each photo:

* the clean photo is analysed as it is, and after a JPEG save at quality 85
  and decoding (the most common history of a real photo), to measure false
  alarms;
* 2PAC hides random data in it with each method at several sizes, measured
  in hidden bits per pixel (bpp), and each result is analysed;
* for the JPEG adaptive mode, the photo is first saved as a JPEG at quality
  75 (the usual setting in JPEG steganography research), that JPEG is the
  clean file, and the data is hidden in it.

Each file goes through ``rat_finder.analyze_image`` at medium sensitivity with
the learned detector on, as ``ratfinder detect --learned`` would. The report gives, per method and
size, the share of files flagged by:

* the statistical and signature tests (everything except the learned detector),
* the learned detector alone,
* RAT Finder's overall verdict,

and the learned detector's error rate P_E (the lowest average of false-alarm
and miss rates over all thresholds; 0.5 is guessing, 0 is perfect).

    python benchmarks/run_benchmark.py --boss /path/to/BOSSbase_1.01 --count 1000
"""
import argparse
import csv
import json
import os
import shutil
import sys
import time
from collections import defaultdict
from multiprocessing import Pool

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402
import rat_finder  # noqa: E402
import stego_payload as sp  # noqa: E402
from jpeg_adaptive_steg import JpegAdaptiveStegEmbedder  # noqa: E402

PAYLOADS = (0.05, 0.1, 0.2, 0.4)
PIXEL_METHODS = ('LSB', 'LSB, scattered', 'LSB matching', 'LSB matching, scattered', 'Adaptive')
DCT_PAYLOADS = (0.02,)              # DCT holds about 0.04 bpp at most
JPEG_PAYLOADS = (0.02, 0.05, 0.1)   # bits per pixel in a quality-75 JPEG
JPEG_QUALITY = 75
_jpeg = JpegAdaptiveStegEmbedder()


def _analyse(path):
    flagged, score, details = rat_finder.analyze_image(path, sensitivity='medium', learned=True)
    classic = [k for k in rat_finder.STRONG_SIGNALS if k != 'learned_analysis'
               and isinstance(details.get(k), dict) and details[k].get('suspicious')]
    learned = details.get('learned_analysis', {})
    return {
        'verdict': bool(flagged),
        'classic': bool(classic),
        'classic_tests': ';'.join(classic),
        'learned': bool(learned.get('suspicious')),
        'learned_score': (learned.get('details') or {}).get('score'),
    }


def _one_photo(args):
    boss, image_id = args
    rng = np.random.default_rng(50_000 + image_id)
    work = common.workdir()
    rows = []
    try:
        pixels = common.load(boss, image_id)

        def record(kind, method, bpp, path):
            row = {'id': image_id, 'kind': kind, 'method': method, 'bpp': bpp}
            row.update(_analyse(path))
            rows.append(row)

        clean = os.path.join(work, 'clean.png')
        Image.fromarray(pixels).save(clean)
        record('clean', 'photo as it is', 0, clean)
        jpeg_history = os.path.join(work, 'clean_jpeg.png')
        Image.fromarray(common.jpeg_round_trip(pixels, 85)).save(jpeg_history)
        record('clean', 'photo that was a JPEG', 0, jpeg_history)

        for method in PIXEL_METHODS + ('DCT',):
            for bpp in (DCT_PAYLOADS if method == 'DCT' else PAYLOADS):
                stego = common.embed(pixels, method, bpp, rng, work)
                if stego is None:
                    continue
                path = os.path.join(work, 'stego.png')
                Image.fromarray(stego).save(path)
                record('stego', method, bpp, path)

        cover_jpeg = os.path.join(work, 'cover.jpg')
        Image.fromarray(pixels).save(cover_jpeg, 'JPEG', quality=JPEG_QUALITY)
        record('clean', f'JPEG, quality {JPEG_QUALITY}', 0, cover_jpeg)
        for bpp in JPEG_PAYLOADS:
            size = common.payload_bytes(pixels, bpp)
            data = sp.Payload(sp.KIND_FILE, rng.integers(0, 256, size, dtype=np.uint8).tobytes(), 'r')
            out = os.path.join(work, 'stego.jpg')
            ok, _, _ = _jpeg.embed_data(cover_jpeg, data, out, password=common.PASSWORD)
            if ok:
                record('stego', 'Adaptive in JPEG', bpp, out)
        return rows
    finally:
        shutil.rmtree(work, ignore_errors=True)


def p_error(clean, stego):
    """Lowest 0.5 * (false alarms + misses) over all thresholds."""
    clean, stego = np.asarray(clean, float), np.asarray(stego, float)
    if not len(clean) or not len(stego):
        return None
    cuts = np.concatenate([[-np.inf], np.unique(np.concatenate([clean, stego]))])
    return float(min(0.5 * ((clean > c).mean() + (stego <= c).mean()) for c in cuts))


def summarise(rows):
    groups = defaultdict(list)
    for r in rows:
        groups[(r['kind'], r['method'], r['bpp'])].append(r)
    clean_scores = [r['learned_score'] for r in rows
                    if r['kind'] == 'clean' and r['method'] == 'photo as it is' and r['learned_score'] is not None]
    lines = []
    for (kind, method, bpp), rs in sorted(groups.items(), key=lambda g: (g[0][0] != 'clean', g[0][1], g[0][2])):
        rate = lambda key: sum(r[key] for r in rs) / len(rs)  # noqa: E731
        scores = [r['learned_score'] for r in rs if r['learned_score'] is not None]
        pe = p_error(clean_scores, scores) if kind == 'stego' and scores else None
        lines.append({'kind': kind, 'method': method, 'bpp': bpp, 'files': len(rs),
                      'classic': rate('classic'), 'learned': rate('learned'),
                      'verdict': rate('verdict'), 'learned_pe': pe})
    return lines


def markdown(summary, count, seconds):
    def pct(x):
        return '' if x is None else f"{100 * x:.1f}%"
    out = [f"Photos: {count} from the BOSSbase test half. Run time: {seconds / 60:.0f} minutes.", "",
           "**Clean photos (false alarms):**", "",
           "| Photo | Statistical and signature tests | Learned detector | RAT Finder verdict |",
           "|---|---|---|---|"]
    for s in summary:
        if s['kind'] == 'clean':
            out.append(f"| {s['method']} | {pct(s['classic'])} | {pct(s['learned'])} | {pct(s['verdict'])} |")
    out += ["", "**Photos with hidden data (detection rate):**", "",
            "| Method | Bits per pixel | Statistical and signature tests | Learned detector | "
            "RAT Finder verdict | Learned detector P_E |",
            "|---|---|---|---|---|---|"]
    for s in summary:
        if s['kind'] == 'stego':
            pe = '' if s['learned_pe'] is None else f"{s['learned_pe']:.3f}"
            out.append(f"| {s['method']} | {s['bpp']} | {pct(s['classic'])} | {pct(s['learned'])} | "
                       f"{pct(s['verdict'])} | {pe} |")
    return '\n'.join(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--boss', help='BOSSbase_1.01 folder (or set BOSSBASE_DIR)')
    parser.add_argument('--count', type=int, default=1000, help='test photos to use (default 1000)')
    parser.add_argument('--out', default='benchmark_results', help='folder for the CSV and report')
    parser.add_argument('--workers', type=int, default=os.cpu_count())
    args = parser.parse_args()

    boss = common.boss_dir(args.boss)
    _, test_ids = common.split()
    ids = np.random.default_rng(11).choice(test_ids, size=min(args.count, len(test_ids)), replace=False)
    os.makedirs(args.out, exist_ok=True)

    rows, start = [], time.time()
    with Pool(args.workers) as pool:
        for n, photo_rows in enumerate(pool.imap_unordered(_one_photo, [(boss, int(i)) for i in ids]), 1):
            rows.extend(photo_rows)
            if n % 50 == 0:
                print(f"  {n}/{len(ids)} photos, {time.time() - start:.0f} s", flush=True)
    seconds = time.time() - start

    with open(os.path.join(args.out, 'results.csv'), 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    summary = summarise(rows)
    with open(os.path.join(args.out, 'summary.json'), 'w') as f:
        json.dump({'photos': len(ids), 'seconds': seconds, 'summary': summary}, f, indent=1)
    report = markdown(summary, len(ids), seconds)
    with open(os.path.join(args.out, 'summary.md'), 'w') as f:
        f.write(report + '\n')
    print(report)


if __name__ == '__main__':
    main()
