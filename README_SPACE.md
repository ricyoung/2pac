---
title: 2PAC + RAT Finder
emoji: 🔫
colorFrom: purple
colorTo: blue
sdk: gradio
sdk_version: 6.14.0
app_file: app.py
python_version: 3.11
pinned: false
license: mit
---

# 2PAC + RAT Finder

**2PAC** hides secret data inside images. **RAT Finder** catches problems - hidden data, corrupt files, broken images.

You want to put data in - use **2PAC**. You want to find out if it's bad - use **RAT Finder**.

## What You Can Do

### 2PAC (Put Data In)

- Hide text using **LSB steganography** - stable, high capacity, visually imperceptible
- **LSB matching** - ±1 embedding that the classic statistical detectors can't see
- **DCT mode** - frequency-domain embedding that survives JPEG re-compression (quality ~95)
- **Pixel scattering** - password-seeded pixel order
- **Reversible data hiding (RDH)** - histogram shifting; original image perfectly restored after extraction
- **Password-protect** your hidden data (AES-256-GCM + Argon2id)
- **Extract** messages from images created by 2PAC
- **Bit-layer visualization** - see all 8 bit planes per channel and understand where data hides
- Load generated demo images directly in the UI
- 1–4 bits per channel: 1 is invisible, 4 gives more capacity

### RAT Finder (Find Problems)

- **Detect steganography** - Weighted Stego payload estimation, the chi-square attack, RS and Sample Pair Analysis, plus appended-data and metadata checks
  - Estimates how much of the image's capacity carries hidden data
  - Files are analysed byte-for-byte, so appended data and JPEG structure are seen
- **Check image integrity** - validate JPEG, PNG, GIF, TIFF, BMP, WebP files
- **Batch validate** - upload multiple files and get a status table
- Find corrupt, truncated, and visually damaged images

## Local CLI

```bash
# 2PAC: hide and extract data
python 2pac.py hide --image photo.png --data "secret" --output out.png
python 2pac.py extract --image out.png

# RAT Finder: detect problems
python ratfinder.py detect suspicious.png --sensitivity high
python ratfinder.py check broken.jpg --check-visual
python ratfinder.py scan ./photos --thorough --repair
```

## Notes

- Keep LSB/RDH stego output as **PNG**. JPEG recompression destroys that data; DCT mode survives quality ~95.
- RAT Finder confidence is not proof of a secret message - it means forensic anomalies exist.
- Processing happens in the active session; temporary files are deleted after use.

Created by [Richard Young](https://github.com/ricyoung) | [DeepNeuro.AI](https://deepneuro.ai)

*In memory of Jeff Young. All Eyez On Your Images.*
