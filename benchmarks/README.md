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

**Pexels**: 2,016 colour photographs from the `0_0-3.zip` part of the
[opendiffusionai/pexels-photos-janpf](https://huggingface.co/datasets/opendiffusionai/pexels-photos-janpf)
collection on Hugging Face, mostly 12 to 24 megapixel JPEGs. The Pexels licence allows free
use and modification, so the colour model trained on them can ship with 2PAC. They are not
redistributed here.

**Kodak** (24 lossless 768 × 512 scans of film photographs) and **DIV2K** (Agustsson and
Timofte, NTIRE 2017; 100 of its 2K-resolution training photos, which are PNGs): used only to
test the colour model on photos from sources it never saw. The DIV2K terms say the set is for
academic research, so it trains nothing that ships.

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

1,000 photos from the BOSSbase test half, 137 minutes on 4 CPU cores. The full table is in
[results/summary.md](results/summary.md) and [results/summary.json](results/summary.json).

**False alarms on clean photos:**

| Clean photo | Statistical and signature tests (= RAT Finder verdict) | Learned detector |
|---|---|---|
| Photo as it is (PNG) | 1.0% | 1.7% |
| Photo that was a JPEG once (quality 85, saved as PNG) | 0.3% | 0.0% |
| JPEG file, quality 75 | 0.1% | 0.0% |

**Detection of hidden data** (share of files flagged):

| Method | Bits per pixel | Statistical and signature tests (= RAT Finder verdict) | Learned detector | Learned detector P_E |
|---|---|---|---|---|
| LSB | 0.05 | 65.0% | 4.0% | 0.34 |
| LSB | 0.1 | 94.5% | 12.5% | 0.24 |
| LSB | 0.2 | 99.1% | 47.8% | 0.15 |
| LSB | 0.4 | 100.0% | 78.4% | 0.08 |
| LSB, scattered | 0.05 | 63.9% | 5.3% | 0.30 |
| LSB, scattered | 0.1 | 98.8% | 20.5% | 0.19 |
| LSB, scattered | 0.2 | 99.8% | 55.4% | 0.11 |
| LSB, scattered | 0.4 | 100.0% | 84.7% | 0.06 |
| LSB matching | 0.05 | 3.2% | 4.0% | 0.34 |
| LSB matching | 0.1 | 4.8% | 9.8% | 0.25 |
| LSB matching | 0.2 | 5.8% | 42.3% | 0.15 |
| LSB matching | 0.4 | 6.5% | 80.2% | 0.07 |
| LSB matching, scattered | 0.05 | 2.1% | 5.1% | 0.29 |
| LSB matching, scattered | 0.1 | 2.7% | 21.8% | 0.20 |
| LSB matching, scattered | 0.2 | 5.4% | 52.8% | 0.12 |
| LSB matching, scattered | 0.4 | 6.5% | 81.2% | 0.06 |
| Adaptive | 0.05 | 1.0% | 2.0% | 0.47 |
| Adaptive | 0.1 | 1.0% | 2.1% | 0.43 |
| Adaptive | 0.2 | 0.8% | 4.5% | 0.37 |
| Adaptive | 0.4 | 0.9% | 33.6% | 0.20 |
| DCT | 0.02 | 98.5% | 4.6% | 0.43 |
| Adaptive JPEG (quality-75 JPEG) | 0.02 | 0.1% | 0.0% | not run on JPEG |
| Adaptive JPEG (quality-75 JPEG) | 0.05 | 0.2% | 0.0% | not run on JPEG |
| Adaptive JPEG (quality-75 JPEG) | 0.1 | 0.2% | 0.0% | not run on JPEG |

What this says:

- **LSB replacement** is caught: two thirds of files at 0.05 bpp, nearly all from 0.1 bpp,
  scattered or not. The DCT lattice test catches **DCT** mode at its full payload.
- **LSB matching** gets past the statistical tests (3–6%, against 1% on clean photos) but not
  the learned detector at larger payloads: it flags 10–22% at 0.1 bpp, about half at 0.2 and
  80% at 0.4.
- **Adaptive** embedding is the hardest to see: up to 0.2 bpp the learned detector flags it
  little more often than it flags clean photos (2–5% against 1.7%), and a third at 0.4 bpp.
  It makes about half as many changes as LSB matching for the same data and puts them where
  the photo is busy.
- **Adaptive JPEG** is not seen at all. The learned detector does not read JPEG files, and the
  statistical tests are blind to it.
- **The learned detector's false alarms** came out at 1.7% on these photos, against the 1%
  its medium limit was set for. A first run, with limits set on a mix of photos with and
  without a JPEG history, gave 3.0%: photos that were once JPEGs score low, so a limit set on
  the mix sits too low for photos that never were. The limits are now set on held-out photos
  without a JPEG history only (465 of them, so the 1% limit rests on about five photos and
  carries that much noise). On photos with a JPEG history it flagged none. It never decides
  the verdict, so RAT Finder's false-alarm rate stays at 1.0% (0.3% for photos that were
  once JPEGs).

These numbers are for greyscale 512 × 512 photos and random encrypted data. Larger photos
hold more in absolute terms at the same bits per pixel, and detection at a given bits per
pixel varies with the photo's texture and history.

## The learned detector

`benchmarks/train_learned_detector.py` rebuilds the shipped models:

```bash
python benchmarks/train_learned_detector.py --boss /path/to/BOSSbase_1.01   # model_grey.npz
python benchmarks/train_learned_detector.py --photos /path/to/pexels           # model_colour.npz
```

Each photo is used once as a clean example and once with data hidden by 2PAC itself (LSB
matching in order or scattered, or adaptive embedding, at a random 0.05 to 0.5 bits per value);
half of the photos are first given a JPEG history (quality 70 to 95). Colour photos are first
shrunk by a whole-number factor until their short side is about 1,024 pixels (a JPEG at least
2×, which wipes out its 8 × 8 compression traces), then cut into up to six 512 × 512 crops. A
fifth of the photos never train the model; the clean ones among them without a JPEG history
set the score limit for each sensitivity. Crops of one photo always stay on the same side of
a split. *Held-out error* is the average of the false-alarm and miss
rates, with the score's own zero as the line, on a further tenth held out while choosing the
model's size.

| Model | Trained on | Held-out error | Limits checked on | Clean flagged at low / medium / high | Hidden data flagged at low / medium / high |
|---|---|---|---|---|---|
| Greyscale | 4,017 BOSSbase photos | 13.0% | 465 BOSSbase photos | 0.6% / 1.1% / 5.2% | 47% / 54% / 66% |
| Colour | 8,956 crops of 1,618 Pexels photos | 7.2% | 1,107 crops of 381 Pexels photos | 0.5% / 1.1% / 5.1% | 69% / 84% / 91% |

The colour model needs the cross-channel counts: in an earlier version trained on 400 DIV2K
photos, with only the per-channel features summed over red, green and blue, its held-out
error was 26.9% and it flagged 4% of hidden data at the medium limit; with the cross-channel
counts, 12.8% and 66%. Five times as many photos from Pexels brought it to 7.2% and 84%. The
limits rest on a few hundred clean photos, so the low limit (0.5% false alarms) is set by a
handful of them.

### Away from the training photos

`benchmarks/colour_check.py` scores a folder of colour photos the colour model never saw:

```bash
python benchmarks/colour_check.py /path/to/kodak
python benchmarks/colour_check.py /path/to/div2k   # 100 of its training photos, 0021 to 0120
```

Each photo is cut to its centre 1,000 × 1,000 pixels and scored at its own resolution.

| Photos | Kodak (24): low / medium / high | DIV2K (100): low / medium / high |
|---|---|---|
| Clean | 100% / 100% / 100% | 48% / 76% / 93% |
| Clean, after a JPEG save at quality 85 | 0% / 0% / 0% | 0% / 0% / 0% |
| LSB matching, 0.1 bits per value | 100% / 100% / 100% | 85% / 97% / 100% |
| LSB matching, 0.3 bits per value | 100% / 100% / 100% | 100% / 100% / 100% |
| Adaptive, 0.1 bits per value | 100% / 100% / 100% | 56% / 91% / 98% |
| Adaptive, 0.3 bits per value | 100% / 100% / 100% | 95% / 100% / 100% |
| LSB matching, 0.1, in the photo after the JPEG save | 0% / 12% / 67% | 0% / 5% / 65% |
| LSB matching, 0.3, in the photo after the JPEG save | 100% / 100% / 100% | 94% / 100% / 100% |
| Adaptive, 0.1, in the photo after the JPEG save | 0% / 0% / 25% | 0% / 0% / 13% |
| Adaptive, 0.3, in the photo after the JPEG save | 88% / 100% / 100% | 77% / 98% / 99% |

On photos that were a JPEG once, which is how most photos start, the model holds up away
from its training photos: no clean photo flagged, and nearly every payload of 0.3 bits per
value caught at the medium limit (0.1 is mostly missed there). On photos that never were,
it is wrong most of the time: every clean Kodak scan is flagged, and three in four clean DIV2K
photos at the medium limit. Every Pexels photo it learned from was a JPEG before it was
shrunk, so a likely reading is that the model learned the slight smoothing a JPEG leaves as a
sign of a clean photo; it has not been confirmed. It is not the shrinking: DIV2K photos
shrunk 2× the same way are flagged more often (86% at medium), not less. The DIV2K-trained
model shipped before this one flagged every Kodak scan too. In the other direction, the
greyscale model flagged 45% of clean colour photos (Kodak and DIV2K) at the medium limit
before there was a colour model.

### Was the photo ever a JPEG?

So RAT Finder now checks first and runs the colour model only on photos that show a JPEG
history (`learned_detector.was_jpeg`). A JPEG stores each 8 × 8 block as 64 frequencies and
rounds the fine ones, many of them to zero; decoded and saved again without loss, the photo
still has far more near-zero fine frequencies on that 8 × 8 grid than on any other. The check
takes the centre 520 × 520 pixels of the brightness, works out the frequencies of every block
at each of the 64 ways the grid could sit, and takes the share of fine frequencies (those
with *u* + *v* ≥ 5) below 0.5 at the best position, minus the median share at the others. A
photo that never was a JPEG has no favoured position and scores near 0. The limit is 0.02.
Greyscale photos are scored whatever the result: the greyscale model was set on BOSSbase
photos that never were JPEGs.

| Photos | Scored at or above 0.02 | Scores |
|---|---|---|
| Kodak, clean (24) | 0 | 0.002 to 0.006 |
| DIV2K, clean (400) | 1 | median 0.002; the one is 0.067, the next 0.019 |
| Kodak and DIV2K after a JPEG save at quality 75, 90, 95 or 98 (137 at each) | all | 0.024 to 0.64; the lowest at quality 98 |
| Pexels photos, shrunk 2× or more after their JPEG save (199) | 50% | median 0.018 |

The DIV2K photo that passes (0286) is then flagged by the colour model, so about one clean
never-JPEG photo in 500 still gets through to a false alarm. The cost is on the other side:
shrinking a photo after its JPEG save blurs the 8 × 8 grid, and half of such photos are not
scored at all. Hiding data does not hide the grid: with 0.5 bits per value hidden by LSB
matching or adaptive embedding after a JPEG save at quality 90 or 98, all 28 photos tried
(20 DIV2K, 8 Kodak) still passed, the lowest at 0.031. The check takes about two thirds of a
second.

That is why the learned detector is opt-in and never decides a verdict on its own: it is
useful on photos like the ones it learned from and can be confidently wrong on others. It is
also not run on JPEG files, so nothing in RAT Finder sees JPEG-domain hiding (F5, J-UNIWARD,
2PAC's `--jpeg-adaptive`).
