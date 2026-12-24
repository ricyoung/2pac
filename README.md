---
title: 2PAC + RAT Finder
emoji: 🔍
colorFrom: purple
colorTo: blue
sdk: gradio
sdk_version: 6.33.0
app_file: app.py
python_version: 3.11
pinned: false
license: openrail
short_description: Hide data in images, and find data hidden in them
tags:
  - steganography
  - steganalysis
  - image-forensics
  - security
  - education
---

# 2PAC + RAT Finder

**2PAC** hides data inside images. **RAT Finder** catches the rats - people sneaking hidden data through your images, or corrupt files breaking your collection.

You want to put data in - use **2PAC**. You want to catch a RAT - use **RAT Finder**.

**Try it live:** [Hugging Face Space](https://huggingface.co/spaces/richardyoung/2pac) - a live demo that hides your message in a photo and shows every pixel that changed, a side-by-side comparison of every hiding method (what it changes, whether RAT Finder catches it, whether it survives a JPEG save), plus every tool below in the browser and a builder for copy-paste commands.

```
pip install -r requirements.txt

# Put data in
python 2pac.py hide --image photo.png --data "secret" --output out.png

# Catch a RAT
python ratfinder.py detect suspicious.png --sensitivity high
python ratfinder.py check broken.jpg --check-visual
```

**Try it live:** [richardyoung-2pac.hf.space](https://richardyoung-2pac.hf.space)

---

## Two Tools

### 2PAC - Put Data In

2PAC is a steganography tool. It hides text, or any file, inside images using these methods:

| Method | How it works | Capacity | Survives |
|---|---|---|---|
| **LSB** | Overwrites the least significant bit(s) of pixel values; invisible to the eye | ~375 KB per megapixel | PNG only |
| **LSB matching** (`--matching`) | Nudges a pixel ±1 instead of overwriting its bit. Same extraction, but the statistical fingerprint RAT Finder looks for is gone | ~375 KB per megapixel | PNG only |
| **Adaptive** (`--adaptive`) | Scores every pixel (HILL cost map), then uses syndrome-trellis codes to make the fewest ±1 changes it can, in texture and noise rather than smooth areas. Needs a password | ~187 KB per megapixel | PNG only |
| **Adaptive JPEG** (`--jpeg-adaptive`) | The same cost-plus-code idea inside a JPEG file: J-UNIWARD costs on the stored luminance DCT coefficients, then syndrome-trellis codes. Input JPEGs keep their quantisation tables; other images are saved as a quality-90 JPEG first. Needs a password | ~60 KB per megapixel | It *is* a JPEG; a re-save or resize erases it |
| **LSB + Scatter** (`--scatter`) | Spreads the bits over the whole image. With a password the order comes from the password and a random per-image salt | Same as LSB | PNG only |
| **RDH** (`--rdh`) | Reversible data hiding via histogram shifting; original image perfectly restored. Not covert: the PNG carries the values needed to undo it | Low (depends on histogram peak) | PNG only |
| **DCT** (`--dct`) | Quantization index modulation of mid-frequency luminance DCT coefficients on JPEG's 8×8 grid | ~1.5 KB per megapixel | PNG, and JPEG re-save at quality ~95 |

```bash
# Hide a message
python 2pac.py hide --image photo.png --data "secret message" --output out.png

# Encrypted (AES-256-GCM, Argon2id key derivation). --password with no value
# prompts without echo, so the password stays out of your shell history
python 2pac.py hide --image photo.png --data "secret" --password --output out.png

# Keep the secret off the command line too: read it from a file or stdin
python 2pac.py hide --image photo.png --data-file note.txt --password --output out.png

# Hide a file of any type (its name travels with it; compressed when that helps)
python 2pac.py hide --image photo.png --file report.pdf --password --output out.png

# LSB matching: invisible to RS / SPA / WS / chi-square detectors
python 2pac.py hide --image photo.png --data "secret" --matching --output out.png

# Adaptive: fewest changes, placed where they hide best (password required)
python 2pac.py hide --image photo.png --data "secret" --password --adaptive --output out.png
python 2pac.py extract --image out.png --password --adaptive

# Adaptive inside a JPEG: the output is a .jpg (password required)
python 2pac.py hide --image photo.jpg --data "secret" --password --jpeg-adaptive --output out.jpg
python 2pac.py extract --image out.jpg --password --jpeg-adaptive

# Scattered over the whole image
python 2pac.py hide --image photo.png --data "secret" --password --scatter --output out.png

# DCT: lower capacity, but survives re-saving as JPEG (quality ~95)
python 2pac.py hide --image photo.png --data "secret" --dct --output out.png

# Reversible data hiding (lossless — original image restored on extraction)
python 2pac.py hide --image photo.png --data "secret" --rdh --output out.png

# Extract. Text goes to stdout, status messages to stderr
python 2pac.py extract --image out.png
python 2pac.py extract --image out.png --password            # prompts
TWOPAC_PASSWORD=hunter2 python 2pac.py extract --image out.png --password   # for scripts
python 2pac.py extract --image out.png --password --scatter
python 2pac.py extract --image out.png --password --save report.pdf   # a hidden file
python 2pac.py extract --image out.png --rdh --restore original.png
python 2pac.py extract --image out.jpg --dct

# Re-hide an image made by an older 2PAC in the current format
python 2pac.py upgrade --image old.png --password --output new.png
```

After `pip install .` the same commands are available as `2pac ...` and `ratfinder ...`.

**Key details:**
- Output is always PNG. JPEG compression destroys LSB/RDH data; DCT mode survives a JPEG re-save at quality ~95
- `hide`, `extract --save` and `upgrade` refuse to overwrite an existing file unless you add `--force`
- Passwords use **AES-256-GCM** with an **Argon2id**-derived key (RFC 9106 parameters). A wrong password is reported as wrong instead of returning garbage, and tampering is detected. Encryption adds 52 bytes
- **With a password, nothing marks the image as carrying a payload.** There is no marker: the length is encrypted too, and everything written to the image is a random salt or ciphertext. Without the password the hidden bits cannot be told from noise by reading them. With `--scatter` the pixel order is derived from the password and the per-image salt, so it differs for every image and cannot be precomputed
- **Without a password, a payload is not protected at all.** It starts with a fixed `2PAC` marker, and anyone with this tool can find it and read it. RAT Finder identifies such images by that marker
- **What a password does not hide:** how the pixels were changed. Plain LSB replacement is still measurable by statistics (see below), DCT mode leaves its coefficients on a recognisable lattice, and RDH images carry `rdh_peak`/`rdh_zero` PNG chunks. For an image nobody should suspect, use `--adaptive` (always with a password), or a password with `--matching` when you need the extra room
- `--password VALUE` still works, but the value is visible in shell history and to other users of the machine through the process list
- If you give a password and the image holds an **unencrypted** payload, extraction refuses it: anyone can write an unencrypted payload, so it must not pass as one protected by your password
- Text and files are compressed (zlib) when that makes them smaller. Extraction refuses to expand a payload beyond 64 MB
- A hidden file's name is stored with it. On extraction the name is reduced to its last component, so it can never write outside the place you choose with `--save`
- **Older images:** images made with earlier versions of 2PAC (XOR "encryption", fixed scatter order) still extract. XOR-protected text is shown with a warning, because that scheme is weak and cannot detect tampering. `2pac upgrade` re-hides such an image in the current format and overwrites the old payload
- 1–4 bits per channel: 1 is invisible, 4 gives more capacity but is visible in smooth areas
- A 1000×1000 image with 1 bit/channel hides ~375 KB
- **Detectability:** plain LSB replacement is caught by RAT Finder once the payload reaches a few percent of capacity, scattered or not; scattering only defeats the sequential chi-square attack. LSB matching and adaptive mode defeat all four structural detectors on photographs, but not RAT Finder's learned detector at larger payloads: see [benchmarks/README.md](benchmarks/README.md) for how often each method is caught at each payload. Keep the payload small relative to the image

What does 375 KB of text look like?

| Reference | Approximate size |
|---|---|
| A single text message | ~100 bytes |
| A typical email | ~2–5 KB |
| The US Constitution | ~46 KB |
| A 20-page research paper | ~150 KB |
| A full novel (~60,000 words) | ~360 KB |
| **1 megapixel image at 1 bit/channel** | **~375 KB** |

So a single 1000×1000 photo can hide roughly a full novel's worth of text. A 4K phone photo (4000×3000) can hide ~4.5 MB - about twelve novels.

### RAT Finder - Find Problems

RAT Finder detects two kinds of image problems:

**Steganography detection:** thirteen forensic techniques. Five of them decide the verdict; the rest add context.

| Technique | What it detects | Role |
|---|---|---|
| **Weighted Stego (WS)** | Estimates the fraction of pixels carrying LSB payload (Fridrich & Goljan 2004, Ker & Böhme 2008 predictor). ≈0 on clean photos; tracks the true rate for sequential *and* scattered payloads | Verdict + payload size estimate |
| **Chi-square attack** | Pairs of values (2k, 2k+1) equalise under LSB replacement; measures how far into the image a sequential payload runs (Westfeld & Pfitzmann 1999) | Verdict |
| **Trailing data** | Bytes appended after the JPEG/PNG end marker | Verdict |
| **Known tool signatures** | The `2PAC`/`DPAC` marker of payloads hidden without a password or by older 2PAC versions (1–4 bits per channel, sequential or scattered), the chunks RDH leaves, and readable text at the start of the lowest bit plane, which is what naive LSB tools and many CTF challenges produce | Verdict, names the tool |
| **2PAC DCT lattice** | DCT mode leaves three coefficients per block on multiples of 12. Encryption hides what the bits say, not that they sit on the lattice, so this finds DCT payloads with or without a password and estimates their size | Verdict |
| **RS analysis** | Regular/Singular groups under F₁/F₋₁ flipping, solved for the embedding rate (Fridrich, Goljan & Du 2001) | Corroboration |
| **Sample Pair Analysis** | Adjacent-pair trace sets, solved for the embedding rate (Dumitrescu, Wu & Wang 2003) | Corroboration |
| **Learned detector** (`--learned`, opt-in) | A classifier trained on photographs to tell the ±1 noise of LSB matching and adaptive hiding from a camera's own: rich-model residual features (after Fridrich & Kodovský 2012, with cross-channel counts for colour after Goljan, Fridrich & Cogranne 2014) and an ensemble of Fisher linear discriminants (Kodovský, Fridrich & Holub 2012). Two models: greyscale (trained on BOSSbase) and colour (trained on Pexels photos, which are free to use). Not run on JPEG files, nor on colour photos that never were one | Raises the score, never decides |
| Histogram, channel noise, file size, metadata markers, ELA | Older heuristics | Context only |

`--sensitivity` sets how small a payload gets flagged: **high** ≈3% of capacity, **medium** ≈5%, **low** ≈10%. Higher sensitivity flags more and gives more false positives.

**Limits:** the statistical tests are structural detectors for LSB *replacement*, by far the most common technique. The signature tests only know the tools listed above. LSB *matching* and adaptive hiding are seen only by the opt-in learned detector, and JPEG-domain tools (F5, J-UNIWARD, 2PAC's `--jpeg-adaptive`) by nothing here. The learned detector is opt-in because, like every learned steganalyser, it is reliable only on photos like the ones it was trained on: on 1,000 BOSSbase test photos it flagged 1.7% of clean ones and caught about half of LSB matching at 0.2 bits per pixel but under a twentieth of adaptive payloads that size. The colour model works best on photos that were a JPEG once, as most photos were: on Kodak and DIV2K photos given a JPEG history it flagged none of the clean ones and, at the medium limit, nearly all payloads of 0.3 bits per value. On colour photos that never were a JPEG it is often wrong (it flags every one of the 24 scanned-film Kodak photos and three in four clean DIV2K photos), so RAT Finder first looks for the 8 × 8 grid a JPEG save leaves and skips colour photos without one. That check skipped 523 of 524 never-JPEG photos and passed every JPEG copy from quality 75 to 98, but it also skips about half of photos shrunk after their JPEG save. The greyscale model flags nearly half of clean colour photos. See [benchmarks/README.md](benchmarks/README.md) for the measurements. A training-free test for LSB matching (Ker's calibrated histogram characteristic function) was tried and left out: its values for clean and fully loaded photos overlap, so no threshold separates them. A score is a reason to investigate, not proof.

**Measured on 1,000 BOSSbase photos** the detector never saw ([benchmarks/README.md](benchmarks/README.md)), with every payload encrypted so no marker gives it away:

| Method | Caught at 0.05 / 0.1 / 0.2 / 0.4 bits per pixel | By |
|---|---|---|
| LSB | 65% / 95% / 99% / 100% | statistical tests |
| LSB matching | 4% / 10% / 42% / 80% | learned detector (`--learned`) |
| Adaptive | 2% / 2% / 5% / 34% | learned detector (`--learned`) |
| Adaptive JPEG | 0.1–0.2% at 0.02–0.1, the same as clean JPEGs | nothing |
| DCT (its full 0.02) | 98.5% | DCT lattice test |

On the same photos, clean, RAT Finder's verdict flagged 1.0% and the learned detector 1.7%.

How the two new tests were checked: every 2PAC payload hidden without a password was identified (LSB at 1–4 bits, scattered or not, DCT, RDH) and none hidden with one; the DCT lattice test found 52 of 60 password-or-not DCT payloads in PNG output and 43 of 60 after a JPEG re-save; neither test fired on 592 unrelated images or on 5,460 clean JPEGs covering every quality from 10 to 100, single and double compressed.

**Image validation** - Multi-step pipeline that checks for structural corruption:

| Step | What it checks |
|---|---|
| Header verify | File format header is valid |
| Full pixel decode | Every pixel can be decoded - catches truncation |
| Visual corruption | Detects gray/black blocks from damaged storage |
| Structure audit | JPEG marker chain or PNG chunk validation |
| Re-encode test | Subtle decoder errors that pass basic checks |
| External tools | Runs exiftool and ImageMagick if installed |

```bash
# Detect steganography (exit code 1 = suspicious)
python ratfinder.py detect suspicious.png
python ratfinder.py detect ./downloads --sensitivity high --workers 8

# Also run the learned detector (sees LSB matching and adaptive hiding; never decides alone)
python ratfinder.py detect suspicious.png --learned

# Check a single image for corruption
python ratfinder.py check broken.jpg --check-visual

# Scan a directory (report only; exit code 1 = corrupt files found)
python ratfinder.py scan ./photos --thorough

# Scan and repair (originals are backed up first; repair aborts if the backup fails)
python ratfinder.py scan ./photos --thorough --repair --backup-dir ./backups
python ratfinder.py scan ./photos --thorough --repair --dry-run   # show what would change

# Move bad files
python ratfinder.py scan ./photos --move-to ./quarantine
```

**Supported formats:** JPEG, PNG, GIF (repairable). TIFF, BMP, WebP, ICO (detectable). HEIC is checked only when `pillow-heif` is installed; otherwise HEIC files are *skipped*, never deleted.

**Safety:** repair writes to a temp file and atomically replaces the original, keeping EXIF/ICC data and every GIF frame. Files that could not be checked (too large, no decoder for the format, unreadable because of permissions or an I/O error) are reported as *skipped* and are never moved, repaired or deleted. Files flagged only by the `--check-visual` heuristic decode fine and may be false positives, so they are never deleted; `--move-to` quarantines them. `--resume` re-checks earlier finds with the current settings before acting on them. `--move-to` never overwrites an existing file.

---

## How Steganography Works

Every pixel in a digital image is stored as numbers. In an RGB PNG, each pixel has three channels (red, green, blue), each 0–255 - 8 binary bits per channel.

LSB steganography modifies only the **last bit** (least significant bit) of each channel. The change is invisible:

```
Original:  R=156  G=89   B=201   →   10011100 01011001 11001001
                                                   ^-- becomes 0 or 1
Modified:  R=156  G=88   B=201   →   (89→88, invisible)
```

A 1000×1000 image can hide ~375 KB of text this way.

**DCT mode** works in the frequency domain instead. Each 8×8 block (JPEG's own grid) of the image's luminance is transformed with the DCT. Three mid-frequency coefficients are then snapped to a lattice whose even points mean 0 and odd points mean 1 (quantization index modulation). The change is applied equally to R, G and B, so only brightness changes. After rounding, every bit is read back and corrected, so extraction is exact. The wide lattice spacing means the data survives a JPEG re-save at quality ~95. The cost is capacity (3 bits per 64 pixels) and a slightly larger change (PSNR ~44 dB at full capacity).

**Adaptive mode** is the approach research steganography has used since HUGO (2010), in two parts. A *cost map* says how risky it is to change each value: 2PAC uses HILL (Li, Wang, Huang and Li, 2014), which is cheap in texture and noise and expensive in smooth areas such as sky. *Syndrome-trellis codes* (Filler, Judas and Fridrich, 2011) then choose a set of ±1 changes that carries the message at close to the lowest total cost. The message is read back as parity checks over the pixels, in an order that comes from the password, so the receiver does not need to know which pixels were changed or what the costs were. Measured on three test photographs against LSB matching with the same message: about half as many changed values, and at low and medium payloads 1–6% of them in the smoother half of the image instead of 50%. The code is implemented in numpy in `adaptive_steg.py` (constraint height 7; a batched Viterbi search over independent 256-bit chunks, about a million cover values per second), and a unit test checks it against brute force on small inputs.

**Adaptive JPEG mode** (`jpeg_adaptive_steg.py`) applies the same idea to the numbers a JPEG file stores: the quantised DCT coefficients of each 8×8 luminance block, read and written with [jpeglib](https://github.com/martinbenes1996/jpeglib) so nothing is decoded and re-encoded. The cost of a ±1 change to a coefficient comes from J-UNIWARD (Holub, Fridrich and Denemark, 2014): the change is turned back into pixels, run through three Daubechies-8 wavelet filters, and weighed against the photo's own wavelet response in the 23×23 pixels it touches. Changes in busy blocks cost little, changes in flat blocks a lot. The colour channels and quantisation tables are left exactly as they were. The payload format (salt, encrypted header, STC-coded body) is the adaptive PNG one. On the test suite's photo, smooth on top and textured below, 1,543 bytes took 4,403 coefficient changes (2.8 hidden bits per change), and 31 of them (0.7%) landed in the smooth half.

**LSB matching** writes the same bits as LSB, but when a pixel's last bit is wrong it adds or subtracts 1 at random instead of flipping the bit. Flipping always swaps 2k↔2k+1, which is exactly the fingerprint the chi-square, RS, SPA and WS detectors measure; ±1 changes don't leave it.

---

## Quick Start

### Option 1: Web UI (no install)

Go to [richardyoung-2pac.hf.space](https://richardyoung-2pac.hf.space) - hide data, catch rats, check images, and build CLI commands right in your browser. The Space is `app.py` from this repository; `docs/huggingface_setup.md` explains how it is deployed.

### Option 2: Local install

```bash
git clone https://github.com/ricyoung/2pac.git
cd 2pac
pip install -r requirements.txt     # exact versions CI tests, incl. the web UI
python app.py                       # Browser UI at http://localhost:7860

# or install the command-line tools only: gives you `2pac` and `ratfinder`
pip install .
```

Releases are published to PyPI as `twopac` (`pip install twopac`, or `pip install "twopac[web]"` for the browser UI) and archived on Zenodo with a DOI; `docs/releasing.md` explains how a release is made.

`requirements.txt` pins exact versions; `requirements-dev.txt` adds pytest. Dependabot proposes updates for both the Python packages and the GitHub Actions, which are pinned to commit hashes.

Or use the web UI: [richardyoung-2pac.hf.space](https://richardyoung-2pac.hf.space)

The web UI limits uploads to 25 MB and 25 megapixels (`TWOPAC_MAX_FILE_MB`, `TWOPAC_MAX_PIXELS`) and batch checks to 50 files, because image work costs memory by decoded size, not upload size. The command-line tools have no such limit.

---

## Project Structure

```
2pac/
├── 2pac.py                 # CLI: hide, extract, upgrade (wrapper around twopac_cli.py)
├── ratfinder.py            # CLI: detect stego + scan corrupt images
├── app.py                  # Gradio web UI (what the Hugging Face Space runs)
├── twopac_cli.py           # The 2pac command
├── stego_payload.py        # Payload format: AES-256-GCM/Argon2id, files, compression
├── steg_embedder.py        # LSB engine (replacement or matching, optional scattering)
├── adaptive_steg.py        # Content-adaptive engine (HILL costs + syndrome-trellis codes)
├── jpeg_adaptive_steg.py   # Adaptive hiding inside JPEG files (J-UNIWARD costs + STCs)
├── rdh_embedder.py         # Reversible data hiding engine (histogram shifting)
├── dct_steg.py             # DCT/QIM engine (JPEG-robust)
├── rat_finder.py           # Detection: WS, chi-square, RS, SPA, tool signatures, DCT lattice
├── learned_detector/       # Opt-in learned detector: rich-model features, FLD ensemble, weights
├── benchmarks/             # BOSSbase benchmark and the scripts that train the learned detector
├── find_bad_images/        # Image corruption scanner
│   ├── config.py           # Format definitions
│   ├── security.py         # File validation, path traversal prevention
│   ├── validation.py       # Integrity checks and visual corruption
│   ├── processing.py       # Batch scanning, repair, sessions
│   └── cli.py              # Internal CLI logic
├── twopac_utils.py         # Shared logging, sensitivity mapping
├── tests/                  # pytest suite (run: python -m pytest -q), also run by CI
├── pyproject.toml          # Package definition: `pip install .`
├── requirements.txt        # Pinned runtime dependencies (used by the Space)
├── requirements-dev.txt    # ... plus pytest
└── static/fonts/           # The web app's display font (SIL Open Font License)
```

---

## Future Directions

### Advanced Steganography Methods

2PAC implements LSB replacement, LSB matching, content-adaptive embedding (HILL costs with syndrome-trellis codes) in PNGs and inside JPEG files (J-UNIWARD costs), RDH and DCT/QIM embedding. What the current research literature offers beyond that, and what stands in the way of adding it:

| Method | How it works | Advantage |
|---|---|---|
| **Better cost maps** | Adaptive mode uses HILL. MiPOD (2016) derives costs from a statistical model of the image noise instead of a filter, and S-UNIWARD (2014) uses wavelet residuals. Either would slot into `hill_costs()` without changing the format. | Somewhat harder to detect at the same payload. The gain over HILL is modest, and measuring it needs a steganalysis benchmark this project does not have. |
| **JPEG hiding that survives recompression** | `--jpeg-adaptive` is destroyed by a re-save. Errorless and lattice-based robust schemes (2023 to 2025) choose changes that come through a known recompression intact. | Would survive the recompression social networks apply. Each scheme is tied to one quality setting and costs capacity. |
| **Spread spectrum** | Spreads the hidden signal across the entire image using a pseudo-random noise sequence keyed to a password. The signal is below the noise floor of the image. | Extremely resistant to detection and partially survives lossy compression, cropping, and resizing. Used in digital watermarking. |
| **Palette-based (GIF/PNG-8)** | For indexed-color images, reorders the color palette or modifies palette entries. The pixel indices don't change - only the color table does. | Works on formats that LSB can't touch. Invisible because the displayed image is identical. |
| **Wavelet-domain embedding** | Operates on wavelet coefficients instead of DCT blocks. Wavelet transforms capture both frequency and spatial information simultaneously. | Better capacity than DCT with similar detectability. Used in JPEG 2000 and some watermarking standards. |
| **Deep learning steganography** | Neural networks trained as encoder/decoder pairs. The encoder learns to produce stego images that are visually and statistically indistinguishable from clean images. | Potentially resistant to all known statistical detectors because the network learns to evade them during training. Still an active research area. |
| **Generative, provably secure steganography** | Hides data in the random choices a generative model makes while producing text or an image: Meteor (2021), Discop (2023), minimum entropy coupling (ICLR 2023), SparSamp (2025), and schemes built on latent diffusion models. | Can be provably undetectable, because the output follows the model's own distribution exactly. Both sides must run the same model, so it cannot hide anything in a photo you already have, and it does not fit a CPU-only tool. |

### Detection Improvements

- **Deep learning detectors** - CNN steganalysers (SRNet, EfficientNet models from the ALASKA2 competition) are more accurate than the rich-model ensemble RAT Finder ships, and a JPEG-domain model would cover F5, J-UNIWARD and `--jpeg-adaptive`. They need a GPU and tens of thousands of photos from many sources to train, and still suffer from the same mismatch between training photos and the photos they are used on
- **Calibration-based analysis** - Compare the image against a recalibrated version to detect subtle manipulation
- **Compression-resilient detection** - Methods that still detect steganography even after the image has been re-compressed or resized

### Image Validation Improvements

- **HEIC/AVIF support** - Add repair capability for modern formats
- **AI-based visual corruption** - Detect subtle artifacts (banding, color shifts, compression damage) that pixel-threshold checks miss
- **Archive health monitoring** - Periodic scanning with diff reports to catch bit rot early

---

## License

2PAC and RAT Finder are released under the [2PAC OpenRAIL-S License](LICENSE). It follows the
OpenRAIL model: you may use, change and share the code, including commercially, and in return
you agree not to use it for the harmful purposes listed in Attachment A of the license. Anyone
you pass the code or a modified version to is bound by the same list.

The banned uses are written for this kind of tool: hiding abuse material, malware or stolen
data; planting hidden data to frame someone; stalking or covert tracking; and treating a
detector's verdict as the only basis for a decision about a person. Security research,
forensics, teaching and private communication are not restricted.

Because it restricts use, this is not an open-source license as the Open Source Initiative
defines the term. Version 2.0.0 and earlier were labelled MIT; this license applies from
version 2.0.1.

The display font in the web app, Barlow Condensed, is served from `static/fonts` under the
SIL Open Font License ([static/fonts/OFL.txt](static/fonts/OFL.txt)).

To contribute, see [CONTRIBUTING.md](CONTRIBUTING.md). To report a security problem, see
[SECURITY.md](SECURITY.md).

## About

Created by [Richard J. Young](https://github.com/ricyoung), University of Nevada, Las Vegas | [CV](https://cv.deepneuro.ai) | [DeepNeuro.AI](https://deepneuro.ai) | [richard@deepneuro.ai](mailto:richard@deepneuro.ai)

To cite this software, use the "Cite this repository" button on GitHub (it reads `CITATION.cff`).

*In memory of Jeff Young. All Eyez On Your Images.*

---

[GitHub](https://github.com/ricyoung/2pac) | [Hugging Face Space](https://huggingface.co/spaces/richardyoung/2pac) | [DeepNeuro.AI](https://deepneuro.ai)
