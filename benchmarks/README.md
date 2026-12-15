# Benchmarks

How often RAT Finder catches data hidden by each 2PAC method, and how often it raises a false
alarm on clean photos. Everything here can be re-run with the scripts in this folder.

## The photos

**BOSSbase 1.01** (Bas, Filler and Pevný, *Break Our Steganographic System*, 2011): 10,000
greyscale 512 × 512 photographs, the standard test set for spatial-domain steganalysis. It is
not redistributed here; download `BOSSbase_1.01.zip` from
<https://dde.binghamton.edu/download/ImageDB/>, unzip it and point `BOSSBASE_DIR` (or `--boss`)
at the folder of `.pgm` files. A fixed seed splits it into a training half, used only to
train the greyscale learned detector, and a test half, used only by the benchmark.

**DIV2K** (Agustsson and Timofte, NTIRE 2017): 2K-resolution colour photographs. The colour
learned detector was trained on 512 × 512 crops (up to six per photo) of the first 400 of its
800 training photos. The DIV2K terms say the set is for academic research.

**Kodak** (24 lossless 768 × 512 scans of film photographs): used only to test the colour
model on photos from a source it never saw.

## The benchmark

```bash
python benchmarks/run_benchmark.py --boss /path/to/BOSSbase_1.01 --count 1000 --out results
```

For each of 1,000 photos drawn from the BOSSbase test half:

- the clean photo is analysed as it is, and after a JPEG save at quality 85 and decoding
  (the most common history of a real photo), to count false alarms;
- 2PAC hides random data, encrypted with a password so no marker gives it away, with each
  method at several payloads, measured in hidden bits per pixel (bpp);
- for Adaptive JPEG, the photo is saved as a JPEG at quality 75, which is the clean file, and
  the data is hidden in it.

Every file goes through `rat_finder.analyze_image` at medium sensitivity with the learned
detector on, as `ratfinder detect --learned` would. *Statistical and signature tests* means a
deciding test fired; *RAT Finder verdict* is the same thing, because the learned detector never
decides; *P_E* is the learned detector's error at its best threshold (the lowest average of
the false-alarm and miss rates; 0.5 is guessing, 0 is perfect).

## Results

1,000 photos from the BOSSbase test half, 80 minutes on 4 CPU cores. The full table is in
[results/summary.md](results/summary.md) and [results/summary.json](results/summary.json).

**False alarms on clean photos:**

| Clean photo | Statistical and signature tests (= RAT Finder verdict) | Learned detector |
|---|---|---|
| Photo as it is (PNG) | 1.0% | 3.0% |
| Photo that was a JPEG once (quality 85, saved as PNG) | 0.3% | 0.0% |
| JPEG file, quality 75 | 0.1% | 0.0% |

**Detection of hidden data** (share of files flagged):

| Method | Bits per pixel | Statistical and signature tests (= RAT Finder verdict) | Learned detector | Learned detector P_E |
|---|---|---|---|---|
| LSB | 0.05 | 64.7% | 5.9% | 0.34 |
| LSB | 0.1 | 94.6% | 18.5% | 0.25 |
| LSB | 0.2 | 99.1% | 56.1% | 0.16 |
| LSB | 0.4 | 100.0% | 82.6% | 0.09 |
| LSB, scattered | 0.05 | 63.1% | 9.2% | 0.30 |
| LSB, scattered | 0.1 | 98.7% | 29.5% | 0.20 |
| LSB, scattered | 0.2 | 99.8% | 65.1% | 0.11 |
| LSB, scattered | 0.4 | 100.0% | 88.0% | 0.06 |
| LSB matching | 0.05 | 3.0% | 6.6% | 0.34 |
| LSB matching | 0.1 | 5.1% | 17.3% | 0.25 |
| LSB matching | 0.2 | 5.8% | 54.1% | 0.15 |
| LSB matching | 0.4 | 6.5% | 85.0% | 0.08 |
| LSB matching, scattered | 0.05 | 2.0% | 9.0% | 0.30 |
| LSB matching, scattered | 0.1 | 3.1% | 30.1% | 0.20 |
| LSB matching, scattered | 0.2 | 5.0% | 63.0% | 0.12 |
| LSB matching, scattered | 0.4 | 5.9% | 89.2% | 0.06 |
| Adaptive | 0.05 | 1.0% | 2.9% | 0.47 |
| Adaptive | 0.1 | 1.1% | 3.4% | 0.43 |
| Adaptive | 0.2 | 1.1% | 8.0% | 0.36 |
| Adaptive | 0.4 | 1.0% | 38.4% | 0.21 |
| DCT | 0.02 | 98.5% | 6.9% | 0.43 |
| Adaptive JPEG (quality-75 JPEG) | 0.02 | 0.2% | 0.0% | not run on JPEG |
| Adaptive JPEG (quality-75 JPEG) | 0.05 | 0.1% | 0.0% | not run on JPEG |
| Adaptive JPEG (quality-75 JPEG) | 0.1 | 0.1% | 0.0% | not run on JPEG |

What this says:

- **LSB replacement** is caught: two thirds of files at 0.05 bpp, nearly all from 0.1 bpp,
  scattered or not. The DCT lattice test catches **DCT** mode at its full payload.
- **LSB matching** gets past the statistical tests (3–6%, against 1% on clean photos) but not
  the learned detector at larger payloads: it flags 17% at 0.1 bpp, about half at 0.2 and
  85–89% at 0.4.
- **Adaptive** embedding is the hardest to see: up to 0.2 bpp the learned detector flags it
  little more often than it flags clean photos (3–8% against 3%), and 38% at 0.4 bpp. It
  makes about half as many changes as LSB matching for the same data and puts them where the
  photo is busy.
- **Adaptive JPEG** is not seen at all. The learned detector does not read JPEG files, and the
  statistical tests are blind to it.
- **The learned detector's false alarms** came out at 3.0% on these photos, not the 1% its
  medium limit was set for on 500 training-half photos. On photos with a JPEG history it
  flagged none. It never decides the verdict, so RAT Finder's false-alarm rate stays at 1.0%
  (0.3% for photos that were once JPEGs).

These numbers are for greyscale 512 × 512 photos and random encrypted data. Larger photos
hold more in absolute terms at the same bits per pixel, and detection at a given bits per
pixel varies with the photo's texture and history.

## The learned detector

`benchmarks/train_learned_detector.py` rebuilds the shipped models:

```bash
python benchmarks/train_learned_detector.py --boss /path/to/BOSSbase_1.01   # model_grey.npz
python benchmarks/train_learned_detector.py --photos /path/to/DIV2K_train_HR # model_colour.npz
```

Each photo is used once as a clean example and once with data hidden by 2PAC itself (LSB
matching in order or scattered, or adaptive embedding, at a random 0.05 to 0.5 bits per value);
half of the photos are first given a JPEG history (quality 70 to 95). A tenth of the photos
never train the model and set the score limit for each sensitivity; crops of one photo always
stay on the same side of a split. *Held-out error* is the average of the false-alarm and miss
rates, with the score's own zero as the line, on a further tenth held out while choosing the
model's size.

| Model | Trained on | Held-out error | Limits checked on | Clean flagged at low / medium / high | Hidden data flagged at low / medium / high |
|---|---|---|---|---|---|
| Greyscale | 4,497 BOSSbase photos | 13.8% | 503 BOSSbase photos | 0.6% / 1.2% / 5.2% | 59% / 60% / 74% |
| Colour | 2,145 crops of 362 DIV2K photos | 12.8% | 225 crops of 38 DIV2K photos | 0.9% / 1.3% / 5.3% | 59% / 66% / 80% |

The colour model needs the cross-channel counts: with only the per-channel features summed
over red, green and blue, its held-out error was 26.9% and it flagged 4% of hidden data at the
medium limit. The limits rest on a few hundred clean photos, so the low limit (0.5% false
alarms) is set by two or three of them.

### Away from the training photos

`benchmarks/colour_check.py` scores a folder of colour photos the colour model never saw:

```bash
python benchmarks/colour_check.py /path/to/kodak
```

| Kodak photos (24) | Flagged at low | Flagged at medium | Flagged at high |
|---|---|---|---|
| Clean | 100% | 100% | 100% |
| Clean, after a JPEG save at quality 85 | 0% | 0% | 0% |
| LSB matching, 0.1 bits per value | 100% | 100% | 100% |
| LSB matching, 0.3 bits per value | 100% | 100% | 100% |
| Adaptive, 0.1 bits per value | 100% | 100% | 100% |
| Adaptive, 0.3 bits per value | 100% | 100% | 100% |

Every clean Kodak scan is flagged. Film grain is independent in each colour channel, which is
what ±1 hiding looks like to a model trained on digital photos, whose channels share their noise
because each pixel's colours are interpolated from the same sensor. In the other direction, the
greyscale model flagged 45% of clean colour photos (Kodak and DIV2K) at the medium limit before
there was a colour model.

That is why the learned detector is opt-in and never decides a verdict on its own: it is
useful on photos like the ones it learned from and can be confidently wrong on others. It is
also not run on JPEG files, so nothing in RAT Finder sees JPEG-domain hiding (F5, J-UNIWARD,
2PAC's `--jpeg-adaptive`).
