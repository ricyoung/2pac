#!/usr/bin/env python3
"""
2PAC + RAT Finder - Hugging Face Space UI.

Two tools:
  - 2PAC: hide and extract secret data in images
  - RAT Finder: detect steganography, find corrupt images
"""

import atexit
import math
import os
import re
import shutil
import tempfile
import time
import warnings

import gradio as gr
import numpy as np
from PIL import Image, ImageDraw

from dct_steg import DctStegEmbedder
import find_bad_images
import rat_finder
from rdh_embedder import RdhEmbedder
from steg_embedder import StegEmbedder
import stego_payload
from twopac_utils import slider_to_sensitivity


lsb = StegEmbedder()
dct = DctStegEmbedder()
rdh = RdhEmbedder()

# --- Limits for the public app -------------------------------------------
# Image work costs memory in proportion to the decoded pixel count, not the
# upload size: a 500 KB flat PNG can decode to 169 MP and several gigabytes.
# Every handler checks these before doing any work. Use the CLI for bigger
# images.
MAX_PIXELS = int(os.environ.get('TWOPAC_MAX_PIXELS', 25_000_000))
MAX_FILE_MB = int(os.environ.get('TWOPAC_MAX_FILE_MB', 25))
MAX_BATCH_FILES = 50
MAX_FRAME_PIXELS = 4 * MAX_PIXELS      # animated images: frames x pixels

# Pillow raises DecompressionBombError above twice this value. Gradio decodes
# gr.Image uploads itself, before our handlers run, so the limit must be
# global to the process.
Image.MAX_IMAGE_PIXELS = MAX_PIXELS // 2
warnings.simplefilter('ignore', Image.DecompressionBombWarning)

# Private (0700) directory: a fixed name in the shared temp dir could be
# pre-created or symlinked by another local user.
SAMPLE_DIR = tempfile.mkdtemp(prefix='2pac_samples_')
atexit.register(shutil.rmtree, SAMPLE_DIR, ignore_errors=True)


def _too_big(pixels=None):
    size = f"has **{pixels / 1e6:.1f} megapixels**" if pixels else "is too large"
    return (f"{_badge('TOO LARGE', 'red')}\n\n"
            f"This image {size}; the web app accepts up to "
            f"**{MAX_PIXELS / 1e6:.0f} MP**. Use the command-line tools for larger images.")


def _upload_problem(path):
    """Return an error message if an uploaded file is over the limits, else None."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return f"{_badge('ERROR', 'red')}\n\nCould not read the uploaded file."
    if size > MAX_FILE_MB * 1024 * 1024:
        return (f"{_badge('TOO LARGE', 'red')}\n\nThis file is **{size / 1e6:.1f} MB**; "
                f"the web app accepts up to **{MAX_FILE_MB} MB**.")
    try:
        with Image.open(path) as img:
            pixels = img.width * img.height
            frames = getattr(img, 'n_frames', 1)
    except Image.DecompressionBombError:
        return _too_big()
    except Exception:
        return None     # not decodable: let the handler report that itself
    if pixels > MAX_PIXELS:
        return _too_big(pixels)
    if pixels * frames > MAX_FRAME_PIXELS:
        return (f"{_badge('TOO LARGE', 'red')}\n\nThis animation has {frames:,} frames; "
                "that is too much to decode in the web app.")
    return None


# Extracted files are written here for download. Private to this process;
# old ones are pruned on each extraction.
EXTRACT_DIR = tempfile.mkdtemp(prefix='2pac_extract_')
atexit.register(shutil.rmtree, EXTRACT_DIR, ignore_errors=True)
MAX_TEXT_SHOWN = 100_000


def _offer_download(payload):
    """Write an extracted payload to a private path Gradio can serve."""
    now = time.time()
    for name in os.listdir(EXTRACT_DIR):
        old = os.path.join(EXTRACT_DIR, name)
        if now - os.path.getmtime(old) > 600:
            shutil.rmtree(old, ignore_errors=True)
    folder = tempfile.mkdtemp(dir=EXTRACT_DIR)
    # The embedded name is untrusted: safe_filename strips any directories.
    name = stego_payload.safe_filename(payload.filename) if payload.is_file else 'extracted.txt'
    path = os.path.join(folder, name)
    with open(path, 'wb') as f:
        f.write(payload.data)
    return path


def _secret_from(secret_text, file_obj):
    """(payload, error): a file if one was uploaded, else the text."""
    path = _file_path(file_obj)
    if path:
        if os.path.getsize(path) > MAX_FILE_MB * 1024 * 1024:
            return None, f"The file to hide is over {MAX_FILE_MB} MB."
        return stego_payload.Payload.from_file(path), None
    if not secret_text or not secret_text.strip():
        return None, "Enter text to hide, or choose a file."
    return secret_text, None


def _marker_line(encrypted, caveat):
    """What someone without the password can tell. ``caveat``: what still shows."""
    if not encrypted:
        return ("- **Readable by others:** Yes - no password, so anyone with 2PAC can find it by "
                "its marker and read it\n")
    return ("- **Readable by others:** No - no marker, and without the password the hidden bits "
            f"read as noise. {caveat}\n")


def _array_problem(image):
    """Same limit for images Gradio already decoded to an array."""
    pixels = int(image.shape[0]) * int(image.shape[1])
    return _too_big(pixels) if pixels > MAX_PIXELS else None


def _fenced(text):
    """A Markdown code block that ``text`` cannot break out of.

    Extracted text comes from the image, which may be hostile. A plain
    ``` fence can be closed from inside, letting the payload add links and
    remote images to the page. The fence used here is longer than any run
    of backticks in the text.
    """
    text = str(text)
    longest = max((len(run) for run in re.findall(r'`+', text)), default=0)
    fence = '`' * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def _save_numpy_image(image, suffix='.png'):
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        Image.fromarray(image).save(tmp.name, 'PNG')
        return tmp.name


def _cleanup(*paths):
    for path in paths:
        if path and os.path.exists(path):
            os.unlink(path)


def _badge(label, tone):
    colors = {
        'green': '#0f766e',
        'yellow': '#a16207',
        'red': '#b91c1c',
        'blue': '#1d4ed8',
        'purple': '#7e22ce',
    }
    color = colors.get(tone, '#374151')
    return f"<span style='background:{color};color:white;padding:0.25rem 0.55rem;border-radius:999px;font-weight:700'>{label}</span>"


def _gauge(confidence):
    if confidence >= 70:
        color = '#dc2626'
        label = 'HIGH'
    elif confidence >= 40:
        color = '#d97706'
        label = 'MODERATE'
    else:
        color = '#059669'
        label = 'LOW'
    pct = min(confidence, 100)
    bar_bg = '#1f2937'
    return (
        f"<div style='margin:8px 0'>"
        f"<div style='background:{bar_bg};border-radius:8px;overflow:hidden;height:28px;position:relative'>"
        f"<div style='background:{color};height:100%;width:{pct}%;transition:width 0.5s;border-radius:8px'></div>"
        f"<span style='position:absolute;top:3px;left:12px;color:white;font-weight:700;font-size:14px'>"
        f"{label} - {confidence:.1f}%</span></div></div>"
    )


def _format_issues(issues):
    if not issues:
        return "Image failed validation but no specific issue was identified."
    if isinstance(issues, dict):
        return "\n".join(f"- **{key}:** {value}" for key, value in issues.items())
    if isinstance(issues, tuple) and len(issues) == 2:
        return f"- **{issues[0]}:** {issues[1]}"
    return f"- {issues}"


def _file_path(file_obj):
    if file_obj is None:
        return None
    if isinstance(file_obj, str):
        return file_obj
    return getattr(file_obj, 'name', None) or getattr(file_obj, 'path', None)


def sample_clean_image():
    width, height = 320, 240
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    sky = np.linspace(135, 200, width, dtype=np.uint8)
    arr[:140, :, 0] = sky[None, :] - 40
    arr[:140, :, 1] = sky[None, :] - 10
    arr[:140, :, 2] = sky[None, :] + 30
    arr[140:, :, 0] = 34
    arr[140:, :, 1] = 120
    arr[140:, :, 2] = 50
    arr[140:160, :, 0] = 80
    arr[140:160, :, 1] = 160
    arr[140:160, :, 2] = 70
    img = Image.fromarray(arr, 'RGB')
    draw = ImageDraw.Draw(img)
    draw.ellipse((220, 20, 280, 80), fill=(255, 220, 80))
    draw.polygon([(40, 140), (60, 100), (80, 140)], fill=(20, 60, 20))
    draw.polygon([(100, 140), (115, 110), (130, 140)], fill=(30, 70, 25))
    draw.polygon([(200, 140), (225, 90), (250, 140)], fill=(25, 55, 20))
    draw.rectangle((50, 160, 120, 200), fill=(180, 150, 100))
    draw.polygon([(45, 160), (85, 130), (125, 160)], fill=(140, 50, 40))
    draw.rectangle((75, 175, 95, 200), fill=(100, 70, 40))
    draw.text((10, 210), "2PAC sample - clean image", fill=(255, 255, 255))
    return np.array(img)


def sample_damaged_image():
    img = Image.fromarray(sample_clean_image(), 'RGB')
    draw = ImageDraw.Draw(img)
    draw.rectangle((130, 60, 320, 140), fill=(128, 128, 128))
    draw.rectangle((0, 180, 320, 240), fill=(18, 18, 18))
    draw.rectangle((50, 160, 120, 180), fill=(128, 128, 128))
    draw.text((10, 195), "CORRUPTED REGION", fill=(255, 80, 80))
    draw.text((10, 210), "2PAC sample - damaged image", fill=(255, 255, 255))
    return np.array(img)


def sample_lsb_stego_image():
    input_path = output_path = None
    try:
        image = sample_clean_image()
        input_path = _save_numpy_image(image)
        with tempfile.NamedTemporaryFile(delete=False, suffix='.png') as tmp:
            output_path = tmp.name
        # Fill ~30% of capacity: big enough for RAT Finder to measure, still readable.
        line = "Meet me at the library, 3rd floor, 10pm. Bring the flash drive. "
        capacity = lsb.calculate_capacity(Image.open(input_path))
        secret = (line * (capacity // len(line) + 1))[:int(capacity * 0.3)]
        ok, _, _ = lsb.embed_data(input_path, secret, output_path, bits_per_channel=1)
        if not ok:
            return image
        return np.array(Image.open(output_path).convert('RGB'))
    finally:
        _cleanup(input_path, output_path)


def _sample_file(name, image):
    """Write a sample to a stable temp path (re-used, so nothing piles up)."""
    os.makedirs(SAMPLE_DIR, exist_ok=True)
    path = os.path.join(SAMPLE_DIR, name)
    Image.fromarray(image).save(path, 'PNG')
    return path


def sample_clean_file():
    return _sample_file('clean_sample.png', sample_clean_image())


def sample_damaged_file():
    return _sample_file('damaged_sample.png', sample_damaged_image())


def sample_lsb_stego_file():
    return _sample_file('lsb_stego_sample.png', sample_lsb_stego_image())


def sample_truncated_jpeg_file():
    """A JPEG cut off mid-download: the classic corrupt file."""
    os.makedirs(SAMPLE_DIR, exist_ok=True)
    path = os.path.join(SAMPLE_DIR, 'truncated_sample.jpg')
    Image.fromarray(sample_clean_image()).save(path, 'JPEG', quality=90)
    with open(path, 'rb') as f:
        data = f.read()
    with open(path, 'wb') as f:
        f.write(data[:len(data) * 2 // 3])
    return path


def sample_appended_data_file():
    """A PNG with a ZIP-style payload glued on after IEND."""
    path = _sample_file('appended_sample.png', sample_clean_image())
    with open(path, 'ab') as f:
        f.write(b'PK\x03\x04' + os.urandom(2048))
    return path


def _preview(path):
    try:
        with Image.open(path) as img:
            img.load()
            return np.array(img.convert('RGB'))
    except Exception:
        return None


def start_here_demo(secret_text):
    """Live demo: embed a secret, show the two images, extract it back."""
    if not secret_text or not secret_text.strip():
        secret_text = "Meet me at the library, 3rd floor, 10pm. Bring the flash drive."

    input_path = output_path = None
    try:
        image = sample_clean_image()
        input_path = _save_numpy_image(image)
        with tempfile.NamedTemporaryFile(delete=False, suffix='.png') as tmp:
            output_path = tmp.name

        ok, _, stats = lsb.embed_data(input_path, secret_text, output_path, bits_per_channel=1)
        if not ok:
            return image, None, None, "Embedding failed."

        stego = np.array(Image.open(output_path).convert('RGB'))

        # Show the difference amplified so it's visible
        diff = np.abs(image.astype(np.int16) - stego.astype(np.int16))
        diff_amplified = np.clip(diff * 255, 0, 255).astype(np.uint8)

        ok2, _, extracted = lsb.extract_data(output_path, bits_per_channel=1)
        if not ok2:
            return image, stego, diff_amplified, "Extraction failed."

        changed = int(np.sum(diff > 0))
        total = diff.size
        pct = changed / total * 100

        result = (
            f"**Step 1 — Embedded.** Your {stats['data_size']}-byte message went into the image.\n\n"
            f"**Step 2 — Compare.** The two images look identical. "
            f"Only **{changed:,} of {total:,}** pixel values changed ({pct:.1f}%), each by exactly 1.\n\n"
            f"The third image shows the difference amplified 255× — that's your secret, made visible.\n\n"
            f"**Step 3 — Extracted back:**\n\n"
            f"{_fenced(extracted)}"
        )
        return image, stego, diff_amplified, result
    except Exception as e:
        return None, None, None, f"Demo error: {str(e)}"
    finally:
        _cleanup(input_path, output_path)


def visualize_bit_layers(image, channel):
    """Extract and display all 8 bit planes for a selected channel."""
    if image is None:
        return None, "Upload an image first."
    problem = _array_problem(image)
    if problem:
        return None, problem

    channel_idx = {'Red': 0, 'Green': 1, 'Blue': 2}.get(channel, 1)
    channel_name = channel.lower()

    arr = np.array(image)
    if arr.ndim == 2:
        arr = np.stack([arr] * 3, axis=-1)
    ch = arr[:, :, channel_idx]
    # The grid is 8x the input, so show large images at reduced size
    # (every Nth pixel; bit planes keep their look).
    step = max(1, math.ceil(math.sqrt(ch.size / 1_000_000)))
    ch = ch[::step, ::step]

    h, w = ch.shape
    cell_h, cell_w = h, w
    grid = np.zeros((cell_h * 2, cell_w * 4, 3), dtype=np.uint8)

    labels = []
    for bit in range(8):
        plane = ((ch >> bit) & 1) * 255
        plane_rgb = np.stack([plane] * 3, axis=-1).astype(np.uint8)
        row = bit // 4
        col = bit % 4
        grid[row * cell_h:(row + 1) * cell_h, col * cell_w:(col + 1) * cell_w] = plane_rgb
        labels.append(f"Bit {bit}")

    info = (
        f"**{channel.capitalize()} channel — 8 bit planes**\n\n"
        f"Each image shows one bit plane (bit 0 = LSB, bit 7 = MSB).\n"
        f"White pixels = bit is 1, black = bit is 0.\n\n"
        f"**Bit 0 (LSB)** is where 2PAC hides data at 1 bit/channel. "
        f"Notice how it looks like random noise — that's what makes LSB steganography hard to see.\n\n"
        f"Higher bits show the actual image structure. "
        f"Bits 6–7 carry most of the visual information."
        + (f"\n\n*Large image: showing every {step}th pixel.*" if step > 1 else "")
    )
    return grid, info


def hide_lsb(image, secret_text, password, bits_per_channel, scatter=False, matching=False,
             file_obj=None):
    if image is None:
        return None, None, "Upload an image first."
    problem = _array_problem(image)
    if problem:
        return None, None, problem
    secret_text, problem = _secret_from(secret_text, file_obj)
    if problem:
        return None, None, problem

    input_path = output_path = None
    try:
        input_path = _save_numpy_image(image)
        with tempfile.NamedTemporaryFile(delete=False, suffix='.png') as tmp:
            output_path = tmp.name

        img = Image.open(input_path)
        capacity = lsb.calculate_capacity(img, bits_per_channel)
        data_size = stego_payload.encoded_size(secret_text, password or None)

        if data_size > capacity:
            return None, None, (
                f"{_badge('TOO LARGE', 'red')}\n\n"
                f"Payload is **{data_size:,} bytes**, but this image can hold **{capacity:,} bytes**.\n\n"
                "Use a larger image or increase bits/channel."
            )

        pwd = password if password else None
        if matching:
            bits_per_channel = 1
        ok, msg, stats = lsb.embed_data(input_path, secret_text, output_path,
                                        password=pwd, bits_per_channel=bits_per_channel,
                                        scatter=scatter, matching=matching)
        if not ok:
            return None, None, f"{_badge('ERROR', 'red')}\n\n{msg}"

        result_img = Image.open(output_path).convert('RGB')
        result = (
            f"{_badge('LSB MATCHING' if matching else 'LSB EMBEDDED', 'green')}\n\n"
            f"- **Hidden:** {stats['kind']}, {stats['data_size']:,} bytes after compression and encryption\n"
            f"- **Encryption:** {stats['encryption']}\n"
            + _marker_line(stats['encrypted'],
                           "RAT Finder cannot measure LSB matching." if stats['matching'] else
                           "Statistical tests can still measure LSB replacement; LSB matching avoids that.") +
            f"- **Bits/channel:** {stats['bits_per_channel']}\n"
            f"- **Scattered:** {'Yes - remember to tick Scatter when extracting' if scatter else 'No'}\n"
            f"- **Capacity used:** {stats['utilization']}\n\n"
            "Download the output image and keep it as PNG."
        )
        return image, result_img, result
    except Exception as e:
        return image, None, f"{_badge('ERROR', 'red')}\n\n{str(e)}"
    finally:
        _cleanup(input_path, output_path)


def hide_dct(image, secret_text, password, file_obj=None):
    if image is None:
        return None, None, "Upload an image first."
    problem = _array_problem(image)
    if problem:
        return None, None, problem
    secret_text, problem = _secret_from(secret_text, file_obj)
    if problem:
        return None, None, problem

    input_path = output_path = None
    try:
        input_path = _save_numpy_image(image)
        with tempfile.NamedTemporaryFile(delete=False, suffix='.png') as tmp:
            output_path = tmp.name

        pwd = password if password else None
        ok, msg, stats = dct.embed_data(input_path, secret_text, output_path, password=pwd)
        if not ok:
            return None, None, f"{_badge('DCT ERROR', 'red')}\n\n{msg}"

        result_img = Image.open(output_path).convert('RGB')
        result = (
            f"{_badge('DCT EMBEDDED', 'purple')}\n\n"
            "Data sits in mid-frequency DCT coefficients of the luminance, on JPEG's own 8x8 grid. "
            "It survives a JPEG re-save at quality ~95, which LSB data never does.\n\n"
            f"- **Payload:** {stats['data_size']:,} bytes\n"
            f"- **Encryption:** {'AES-256-GCM' if stats['encrypted'] else 'No'}\n"
            + _marker_line(stats['encrypted'],
                           "The DCT lattice itself stays detectable (RAT Finder finds it).") +
            f"- **Blocks used:** {stats['blocks_used']}/{stats['total_blocks']}\n"
            f"- **Image quality (PSNR):** {stats['psnr_db']} dB\n"
        )
        return image, result_img, result
    except Exception as e:
        return image, None, f"{_badge('ERROR', 'red')}\n\n{str(e)}"
    finally:
        _cleanup(input_path, output_path)


def extract_data(file_obj, password, bits_per_channel, method, scatter=False):
    """Returns (markdown, path of a file to download or None)."""
    path = _file_path(file_obj)
    if not path:
        return "Upload an image first.", None
    problem = _upload_problem(path)
    if problem:
        return problem, None

    try:
        pwd = password if password else None
        if method == 'DCT':
            ok, msg, payload = dct.extract_payload(path, password=pwd)
        elif method == 'RDH':
            ok, msg, payload = rdh.extract_payload(path, password=pwd)
        else:
            ok, msg, payload = lsb.extract_payload(path, password=pwd,
                                                   bits_per_channel=bits_per_channel,
                                                   scatter=scatter)

        if not ok:
            return (
                f"{_badge('NOT EXTRACTED', 'yellow')}\n\n"
                f"{msg}\n\n"
                "Check the method, password, bits/channel and scatter setting, and whether the "
                "image was re-saved (only DCT survives JPEG)."
            ), None

        caution = f"{_badge('CAUTION', 'yellow')} {msg}\n\n" if 'WARNING' in msg else ""
        head = f"{_badge('EXTRACTED', 'green')}\n\n{caution}"
        if payload.is_file:
            # File names come from the image: show them as code, never as markup.
            return (f"{head}A hidden **file** was found ({len(payload.data):,} bytes). "
                    f"Download it below. Treat it like any file from an unknown sender.\n\n"
                    f"{_fenced(payload.filename)}"), _offer_download(payload)
        text = payload.text
        if len(text) > MAX_TEXT_SHOWN:
            return (f"{head}Showing the first {MAX_TEXT_SHOWN:,} of {len(text):,} characters; "
                    f"download the full text below.\n\n{_fenced(text[:MAX_TEXT_SHOWN])}"), _offer_download(payload)
        return f"{head}{_fenced(text)}", None
    except Exception as e:
        return f"{_badge('ERROR', 'red')}\n\n{str(e)}", None


SIGNAL_LABELS = {
    'weighted_stego_analysis': 'Weighted Stego (payload estimate)',
    'lsb_analysis': 'Chi-square attack',
    'rs_analysis': 'RS analysis',
    'sample_pair_analysis': 'Sample pair analysis',
    'trailing_data_analysis': 'Data after end of file',
    'tool_signature_analysis': 'Known tool signatures',
    'dct_lattice_analysis': 'DCT lattice (2PAC DCT mode)',
    'metadata_analysis': 'Metadata markers',
    'file_size_analysis': 'File size',
    'visual_noise_analysis': 'Channel noise',
    'histogram_analysis': 'Histogram',
    'ela_analysis': 'Error level analysis',
}


def _signal_note(key, details):
    if not isinstance(details, dict):
        return ''
    if 'error' in details:
        return f"skipped ({details['error']})"
    if 'estimated_rate' in details:
        return f"estimated rate {details['estimated_rate'] * 100:.1f}%"
    if key == 'lsb_analysis':
        return f"sequential run {details.get('sequential_payload_fraction', 0) * 100:.0f}% of image"
    if key == 'tool_signature_analysis':
        found = details.get('signatures') or []
        return '; '.join(found) if found else details.get('note', '')
    if key == 'dct_lattice_analysis':
        if details.get('payload_blocks'):
            return (f"about {details.get('estimated_payload_bytes', 0):,} bytes in the first "
                    f"{details['payload_blocks']:,} blocks")
        return details.get('note', '')
    if key == 'trailing_data_analysis':
        return f"{details.get('appended_bytes', 0):,} bytes appended"
    if key == 'metadata_analysis' and details.get('suspicious_markers'):
        return f"{len(details['suspicious_markers'])} marker(s)"
    return ''


def detect_stego(file_obj, sensitivity):
    path = _file_path(file_obj)
    if not path:
        return None, None, "Upload an image to analyze."
    problem = _upload_problem(path)
    if problem:
        return None, None, problem

    try:
        sens = slider_to_sensitivity(sensitivity)
        is_suspicious, confidence, details = rat_finder.analyze_image(path, sensitivity=sens)
        if 'error' in details:
            return _preview(path), None, f"{_badge('ERROR', 'red')}\n\n{details['error']}"

        if is_suspicious:
            badge = _badge('HIDDEN DATA LIKELY', 'red')
        elif confidence >= 40:
            badge = _badge('INCONCLUSIVE', 'yellow')
        else:
            badge = _badge('NO HIDDEN DATA DETECTED', 'green')

        lines = [f"{badge}\n", _gauge(confidence), ""]
        ws = details.get('weighted_stego_analysis', {}).get('details', {})
        if ws.get('estimated_rate', 0) >= rat_finder.RATE_THRESHOLDS['high']:
            lines.append(
                f"**Estimated LSB payload:** {ws['estimated_rate'] * 100:.1f}% of capacity "
                f"(~{ws.get('estimated_payload_bytes', 0):,} bytes)\n"
            )
        lines += ["| Signal | Score | Verdict | Note |", "|---|---|---|---|"]
        for key, result in details.items():
            if not isinstance(result, dict):
                continue
            verdict = "suspicious" if result.get('suspicious') else "clean"
            lines.append(
                f"| {SIGNAL_LABELS.get(key, key)} | {result.get('confidence', 0):.0f}% | {verdict} | "
                f"{_signal_note(key, result.get('details'))} |"
            )
        lines.extend([
            "",
            f"Sensitivity: **{sens}**. The verdict comes from the payload estimate, the chi-square attack, "
            "appended data, known tool signatures and the 2PAC DCT lattice. The other tests only shape the score.",
            "",
            "*Limits:* the statistical tests target LSB **replacement**. Signatures identify 2PAC payloads "
            "hidden without a password, 2PAC DCT and reversible images, and readable text left by naive "
            "LSB tools. LSB **matching** (±1) with a password, and JPEG-domain tools such as F5 or "
            "J-UNIWARD, need machine-learning steganalysis trained on a photo corpus, which this tool "
            "does not include.",
        ])
        preview = (details.get('tool_signature_analysis', {}).get('details') or {}).get('lsb_text_preview')
        if preview:
            # Recovered from the image, so untrusted: keep it inside a code block.
            lines.extend(["", "**Text recovered from the lowest bit plane:**", "", _fenced(preview)])

        ela_img = None
        if path.lower().endswith(('.jpg', '.jpeg', '.jfif')):
            _, _, ela_details = rat_finder.perform_ela_analysis(path)
            ela_img = ela_details.get('diff_image') if isinstance(ela_details, dict) else None
        return _preview(path), ela_img, '\n'.join(lines)
    except Exception as e:
        return None, None, f"{_badge('ERROR', 'red')}\n\n{str(e)}"


def validate_image(file_obj, sensitivity, check_visual):
    path = _file_path(file_obj)
    if not path:
        return "Upload an image to check."
    problem = _upload_problem(path)
    if problem:
        return problem

    try:
        sens = slider_to_sensitivity(sensitivity)
        valid = find_bad_images.is_valid_image(path, thorough=True,
                                               sensitivity=sens,
                                               check_visual=check_visual)
        if valid:
            return (
                f"{_badge('VALID IMAGE', 'green')}\n\n"
                "The file passed structure, decode, metadata and the selected visual checks.\n\n"
                "**Recommendation:** Safe to use."
            )

        issues = find_bad_images.diagnose_image_issue(path)
        return (
            f"{_badge('ISSUES DETECTED', 'red')}\n\n"
            f"{_format_issues(issues)}\n\n"
            "**Recommendation:** Re-download from source or use repair tooling if this is an important archive image."
        )
    except Exception as e:
        return f"{_badge('ERROR', 'red')}\n\n{str(e)}"


def batch_validate(files, sensitivity, check_visual):
    if not files:
        return [], "Upload one or more image files."

    if len(files) > MAX_BATCH_FILES:
        return [], f"Too many files: the web app checks up to **{MAX_BATCH_FILES}** at a time."

    rows = []
    sens = slider_to_sensitivity(sensitivity)
    for file_obj in files:
        path = _file_path(file_obj)
        name = os.path.basename(path) if path else "unknown"
        if not path or _upload_problem(path):
            rows.append([name, "Skipped", f"Over the web app's size limits "
                         f"({MAX_FILE_MB} MB, {MAX_PIXELS / 1e6:.0f} MP)", "Use the command-line scanner"])
            continue
        try:
            valid = find_bad_images.is_valid_image(path, thorough=True,
                                                   sensitivity=sens,
                                                   check_visual=check_visual)
            issues = find_bad_images.diagnose_image_issue(path)
            if valid:
                rows.append([name, "Valid", "None", "Safe to use"])
            else:
                issue_text = _format_issues(issues).replace('\n', ' ')
                rows.append([name, "Issues detected", issue_text, "Re-download or repair"])
        except Exception as e:
            rows.append([name, "Error", str(e), "Check file format"])

    summary = f"Checked **{len(rows)}** file(s)."
    return rows, summary


def _build_stego_cmd(subcommand, image_path, data, output, password, dct_flag, bits,
                     scatter=False, matching=False):
    parts = ["python 2pac.py", subcommand]
    if image_path:
        parts.append(f"--image {image_path}")
    if subcommand == "hide":
        if data:
            parts.append(f'--data "{data}"')
        if output:
            parts.append(f"--output {output}")
    if password:
        parts.append("--password ****")
    if dct_flag:
        parts.append("--dct")
    else:
        if bits and bits != 1 and not (matching and subcommand == "hide"):
            parts.append(f"--bits {bits}")
        if scatter:
            parts.append("--scatter")
        if matching and subcommand == "hide":
            parts.append("--matching")
    return " \\\n  ".join(parts) if len(parts) > 3 else " ".join(parts)


def _build_ratfinder_cmd(subcommand, path, sensitivity, non_recursive, workers,
                        visual_reports, reports_dir, thorough, check_visual, repair,
                        backup_dir, move_to, delete, formats, resume, output):
    parts = ["python ratfinder.py", subcommand]
    if subcommand == "detect":
        if path:
            parts.append(path)
        if sensitivity != "medium":
            parts.append(f"--sensitivity {sensitivity}")
        if non_recursive:
            parts.append("--non-recursive")
        if workers and workers != 1:
            parts.append(f"--workers {workers}")
        if visual_reports:
            parts.append("--visual-reports")
        if reports_dir:
            parts.append(f"--reports-dir {reports_dir}")
    elif subcommand == "scan":
        if path:
            parts.append(path)
        if thorough:
            parts.append("--thorough")
        if check_visual:
            parts.append("--check-visual")
        if sensitivity != "medium":
            parts.append(f"--sensitivity {sensitivity}")
        if repair:
            parts.append("--repair")
        if backup_dir:
            parts.append(f"--backup-dir {backup_dir}")
        if move_to:
            parts.append(f"--move-to {move_to}")
        elif delete:
            parts.append("--delete")
        if formats:
            parts.append(f"--formats {' '.join(formats)}")
        if workers and workers != 1:
            parts.append(f"--workers {workers}")
        if resume:
            parts.append(f"--resume {resume}")
        if output:
            parts.append(f"--output {output}")
    elif subcommand == "check":
        if path:
            parts.append(path)
        if check_visual:
            parts.append("--check-visual")
        if sensitivity != "medium":
            parts.append(f"--sensitivity {sensitivity}")
    return " \\\n  ".join(parts) if len(parts) > 3 else " ".join(parts)


HEADER = """
# 2PAC + RAT Finder

**2PAC** hides data inside images. **RAT Finder** catches the rats - people sneaking hidden data through your images, or corrupt files breaking your collection.
"""


MEMORIAL = """
*In memory of Jeff Young. All Eyez On Your Images.*
"""


INTRO_SECTION = """
### Two tools, two jobs.

| | **2PAC** | **RAT Finder** |
|---|---|---|
| **Job** | Put data **in** | Find what's **wrong** |
| **You want to...** | Hide a secret message inside an image | Check if an image hides something — or is corrupt |
| **Go to tab** | → **2PAC** | → **RAT Finder** |

**The core idea:** a digital photo is just a grid of numbers. Change the *last digit* of a few numbers and nobody can tell — but those digits can carry a message. That's steganography.
"""


HOW_STEGO_WORKS = """
Every pixel is three numbers (red, green, blue), each 0–255 — that's 8 binary bits each.

LSB steganography flips only the **last bit** of a pixel value. The change is invisible:

```
Original:   G = 89   →  01011001
Modified:   G = 88   →  01011000
                              ^ this bit now stores your secret
```

89 vs 88 — your eye can't see it, but that one bit carries data.

**How much fits?** A 1000×1000 photo holds ~375 KB:

| Reference | Size |
|---|---|
| A text message | ~100 bytes |
| A typical email | ~2–5 KB |
| The US Constitution | ~46 KB |
| A 20-page research paper | ~150 KB |
| **A full novel (~60,000 words)** | **~360 KB** |

One photo ≈ one novel. A 4K phone photo ≈ twelve novels.

Add a password and the payload is encrypted with **AES-256-GCM** (key stretched with Argon2id) before hiding. Everything is encrypted, including the length, and there is no marker, so without the password the hidden bits cannot be told from noise; a wrong password is detected rather than producing garbage. Text or **any file** can be hidden, and it is compressed first when that helps. **2PAC** also offers:

- **LSB matching:** nudges pixels ±1 instead of overwriting bits, which defeats the statistical tests in RAT Finder.
- **DCT mode:** hides data in JPEG-style frequency coefficients, so it survives a JPEG re-save.
- **Pixel scattering:** spreads the bits over the whole image in an order derived from the password and a per-image random salt.
- **Reversible data hiding:** the original image is restored exactly (CLI).
"""


HOW_DETECTION_WORKS = """
RAT Finder runs **ten forensic tests**. Three can decide the verdict; the rest add context.

| Test | What it looks for | Role |
|---|---|---|
| **Weighted Stego (WS)** | Predicts each pixel from its neighbours and estimates *what fraction carries hidden bits* (Fridrich & Goljan 2004; Ker & Böhme 2008) | Verdict + payload estimate |
| **Chi-square attack** | LSB replacement makes value pairs (2k, 2k+1) equally common; finds payloads written front-to-back (Westfeld & Pfitzmann 1999) | Verdict |
| **Trailing data** | Bytes appended after the file's official end marker | Verdict |
| **RS analysis** | Regular/Singular pixel groups under two kinds of bit flips (Fridrich et al. 2001) | Corroboration |
| **Sample Pair Analysis** | Adjacent-pixel pair statistics (Dumitrescu, Wu & Wang 2003) | Corroboration |
| **Histogram, channel noise, file size, metadata, ELA** | Older heuristics | Context only |

**Sensitivity:** high flags payloads of ~3% of capacity, medium ~5%, low ~10%.

**Limits:** these are *structural* detectors for LSB **replacement**, the most common technique. They do not see LSB **matching** (±1 changes) or JPEG-domain tools. Catching those reliably takes trained deep-learning steganalysers such as SRNet. A score is a reason to investigate, not proof.
"""


HOW_VALIDATION_WORKS = """
Separate from steganography, RAT Finder also checks whether image files are **damaged** — broken headers, truncated downloads, gray blocks from failing storage.

The pipeline, in order:

1. **Header check** — is the file format signature valid?
2. **Full pixel decode** — can every pixel actually be read? (catches truncation)
3. **Visual corruption** *(optional)* — detects gray/black blocks a damaged file produces
4. **Structure audit** — validates the JPEG marker chain or PNG chunk structure
5. **Re-encode test** — catches subtle decoder errors that pass the basic checks
6. **External tools** — runs `exiftool` and ImageMagick if installed

Supports JPEG, PNG, GIF, TIFF, BMP, WebP, HEIC, ICO. **Repair** is available for JPEG, PNG, and GIF.
"""


QUICK_START = """
### Try it in 30 seconds

1. Click **"Run the demo"** below — a secret message gets hidden in a sample image, then extracted back out.
2. Compare the first two images. They look identical — that's the point.
3. The third image shows the difference amplified 255×. That's your secret, made visible.

Then go to the **2PAC** tab to hide your own message, or the **RAT Finder** tab to analyze a suspicious image.
"""


dark_noir = gr.themes.Soft(
    primary_hue="violet",
    secondary_hue="blue",
    neutral_hue="stone",
).set(
    body_background_fill="#0d0d0d",
    body_background_fill_dark="#0d0d0d",
    background_fill_primary="#1a1a1a",
    background_fill_primary_dark="#1a1a1a",
    background_fill_secondary="#1f1f1f",
    background_fill_secondary_dark="#1f1f1f",
    border_color_primary="#333333",
    border_color_primary_dark="#333333",
    body_text_color="#e0e0e0",
    body_text_color_dark="#e0e0e0",
    body_text_color_subdued="#a0a0a0",
    body_text_color_subdued_dark="#a0a0a0",
    button_primary_background_fill="#7c3aed",
    button_primary_background_fill_dark="#7c3aed",
    button_primary_text_color="#ffffff",
    button_primary_text_color_dark="#ffffff",
    button_secondary_background_fill="#2a2a2a",
    button_secondary_background_fill_dark="#2a2a2a",
    button_secondary_text_color="#e0e0e0",
    button_secondary_text_color_dark="#e0e0e0",
    input_background_fill="#1a1a1a",
    input_background_fill_dark="#1a1a1a",
    input_border_color="#333333",
    input_border_color_dark="#333333",
    block_background_fill="#1a1a1a",
    block_background_fill_dark="#1a1a1a",
    block_border_color="#333333",
    block_border_color_dark="#333333",
    block_label_text_color="#a0a0a0",
    block_label_text_color_dark="#a0a0a0",
)


with gr.Blocks(title="2PAC + RAT Finder") as demo:
    gr.Markdown(HEADER)
    gr.Markdown(MEMORIAL)

    with gr.Tabs():
        with gr.Tab("Start Here"):
            gr.Markdown(INTRO_SECTION)

            with gr.Accordion("▶ Try it in 30 seconds", open=True):
                gr.Markdown(QUICK_START)
                with gr.Row():
                    with gr.Column(scale=1):
                        demo_secret = gr.Textbox(
                            label="Your secret message",
                            lines=2,
                            value="Meet me at the library, 3rd floor, 10pm. Bring the flash drive.",
                        )
                        demo_btn = gr.Button("Run the demo", variant="primary")
                    with gr.Column(scale=2):
                        with gr.Row():
                            demo_orig = gr.Image(label="1. Original", height=180, format="png", interactive=False)
                            demo_stego = gr.Image(label="2. With secret hidden", height=180, format="png", interactive=False)
                            demo_diff = gr.Image(label="3. Difference (×255)", height=180, format="png", interactive=False)
                        demo_out = gr.Markdown()
                demo_btn.click(
                    fn=start_here_demo,
                    inputs=[demo_secret],
                    outputs=[demo_orig, demo_stego, demo_diff, demo_out],
                )

            with gr.Accordion("How steganography works", open=False):
                gr.Markdown(HOW_STEGO_WORKS)

            with gr.Accordion("How RAT Finder detects hidden data", open=False):
                gr.Markdown(HOW_DETECTION_WORKS)

            with gr.Accordion("How image validation works", open=False):
                gr.Markdown(HOW_VALIDATION_WORKS)

        with gr.Tab("2PAC"):
            with gr.Tabs():
                with gr.Tab("Hide"):
                    method = gr.Radio(
                        ['LSB - high capacity',
                         'LSB matching - evades classic detectors',
                         'DCT - survives JPEG re-save'],
                        value='LSB - high capacity', label="Method")
                    gr.Markdown(
                        "*LSB* writes the last bit(s) of each pixel. *LSB matching* nudges pixels ±1 "
                        "instead, which RAT Finder's statistical tests can't see (1 bit/channel). "
                        "*DCT* stores far less but survives JPEG re-compression at quality ~95. "
                        "With a password the payload is AES-256-GCM encrypted and carries no marker; "
                        "without one, anyone who knows 2PAC can find and read it."
                    )
                    with gr.Row():
                        with gr.Column(scale=1):
                            hide_in = gr.Image(label="Source image", type="numpy", height=300, format="png")
                            with gr.Row():
                                gr.Button("Load clean sample").click(fn=sample_clean_image, outputs=[hide_in])
                                gr.Button("Load visual-damage sample").click(fn=sample_damaged_image, outputs=[hide_in])
                            hide_text = gr.Textbox(label="Text to hide", lines=5, placeholder="Type your secret message")
                            hide_file = gr.File(label="...or a file to hide (used instead of the text)",
                                                type="filepath")
                            hide_pass = gr.Textbox(
                                label="Password", type="password",
                                placeholder="recommended: without one, anyone can find and read it")
                            hide_bits = gr.Slider(1, 4, value=1, step=1, label="Bits/channel (LSB only)")
                            hide_scatter = gr.Checkbox(value=False, label="Scatter bits (secret order only with a password)")
                            hide_btn = gr.Button("Embed", variant="primary")
                        with gr.Column(scale=1):
                            with gr.Row():
                                hide_orig = gr.Image(label="Original", height=220, format="png", interactive=False)
                                hide_out_img = gr.Image(label="Stego output (download as PNG)", height=220, format="png", interactive=False)
                            hide_out_text = gr.Markdown()

                    def _hide_router(method_name, image, text, password, bits, scatter, file_obj):
                        if method_name.startswith('DCT'):
                            return hide_dct(image, text, password, file_obj=file_obj)
                        return hide_lsb(image, text, password, bits, scatter=scatter,
                                        matching=method_name.startswith('LSB matching'),
                                        file_obj=file_obj)

                    hide_btn.click(fn=_hide_router,
                                   inputs=[method, hide_in, hide_text, hide_pass, hide_bits, hide_scatter,
                                           hide_file],
                                   outputs=[hide_orig, hide_out_img, hide_out_text])
                    gr.Markdown("**The two images above should look identical - that's the point.** Keep LSB output as PNG: JPEG destroys LSB data.")

                with gr.Tab("Extract"):
                    with gr.Row():
                        with gr.Column(scale=1):
                            # gr.File keeps the exact bytes (alpha channel, PNG metadata for RDH)
                            ext_in = gr.File(label="Image with hidden data", type="filepath",
                                             file_types=["image"])
                            gr.Button("Load LSB stego sample").click(fn=sample_lsb_stego_file, outputs=[ext_in])
                            ext_method = gr.Radio(['LSB', 'DCT', 'RDH'], value='LSB', label="Method")
                            ext_pass = gr.Textbox(label="Password", type="password", placeholder="if encrypted")
                            ext_bits = gr.Slider(1, 4, value=1, step=1, label="Bits/channel (LSB only)")
                            ext_scatter = gr.Checkbox(value=False, label="Scattered (LSB only)")
                            ext_btn = gr.Button("Extract", variant="primary")
                        with gr.Column(scale=1):
                            ext_out = gr.Markdown()
                            ext_file = gr.File(label="Extracted file", interactive=False)
                    ext_btn.click(fn=extract_data, inputs=[ext_in, ext_pass, ext_bits, ext_method, ext_scatter],
                                  outputs=[ext_out, ext_file])

                with gr.Tab("Bit Layers"):
                    gr.Markdown(
                        "### Bit-Plane Visualization\n\n"
                        "Every pixel value is 8 bits. This tool splits each channel into its 8 bit planes "
                        "so you can see exactly where hidden data lives.\n\n"
                        "**Bit 0 (LSB)** looks like random noise — that's where 2PAC embeds data. "
                        "**Bits 6–7** carry the visible image. Modify bit 0 and nobody can tell."
                    )
                    with gr.Row():
                        with gr.Column(scale=1):
                            bit_in = gr.Image(label="Image to analyze", type="numpy", height=300, format="png")
                            with gr.Row():
                                gr.Button("Load clean sample").click(fn=sample_clean_image, outputs=[bit_in])
                                gr.Button("Load LSB stego sample").click(fn=sample_lsb_stego_image, outputs=[bit_in])
                            bit_channel = gr.Radio(['Red', 'Green', 'Blue'], value='Green', label="Channel")
                            bit_btn = gr.Button("Show Bit Layers", variant="primary")
                        with gr.Column(scale=2):
                            bit_out = gr.Image(label="Bit planes (bit 0–3 top row, bit 4–7 bottom row)", height=400, format="png", interactive=False)
                            bit_info = gr.Markdown()
                    bit_btn.click(fn=visualize_bit_layers, inputs=[bit_in, bit_channel], outputs=[bit_out, bit_info])

        with gr.Tab("RAT Finder"):
            with gr.Tabs():
                with gr.Tab("Detect Steganography"):
                    with gr.Row():
                        with gr.Column(scale=1):
                            # gr.File, not gr.Image: Gradio re-encodes images, which would erase
                            # appended data, metadata and JPEG structure before analysis.
                            det_in = gr.File(label="Image to analyze (analysed byte-for-byte)",
                                             type="filepath", file_types=["image"])
                            with gr.Row():
                                gr.Button("Clean sample").click(fn=sample_clean_file, outputs=[det_in])
                                gr.Button("LSB stego sample").click(fn=sample_lsb_stego_file, outputs=[det_in])
                                gr.Button("Appended-data sample").click(fn=sample_appended_data_file, outputs=[det_in])
                            det_sens = gr.Slider(1, 10, value=5, step=1,
                                                 label="Sensitivity (higher flags smaller payloads)")
                            det_btn = gr.Button("Run RAT Finder", variant="primary")
                        with gr.Column(scale=1):
                            with gr.Row():
                                det_orig = gr.Image(label="Original", height=220, format="png", interactive=False)
                                det_ela = gr.Image(label="ELA visualization", height=220, format="png", interactive=False)
                            det_out = gr.Markdown()
                    det_btn.click(fn=detect_stego, inputs=[det_in, det_sens], outputs=[det_orig, det_ela, det_out])

                with gr.Tab("Check Image"):
                    with gr.Row():
                        with gr.Column(scale=1):
                            val_in = gr.File(label="Image to validate (checked byte-for-byte)",
                                             type="filepath", file_types=["image"])
                            with gr.Row():
                                gr.Button("Clean sample").click(fn=sample_clean_file, outputs=[val_in])
                                gr.Button("Truncated JPEG").click(fn=sample_truncated_jpeg_file, outputs=[val_in])
                                gr.Button("Visual-damage sample").click(fn=sample_damaged_file, outputs=[val_in])
                            val_sens = gr.Slider(1, 10, value=5, step=1, label="Validation sensitivity")
                            val_vis = gr.Checkbox(value=True, label="Visual corruption check")
                            val_btn = gr.Button("Check Integrity", variant="primary")
                        with gr.Column(scale=1):
                            val_out = gr.Markdown()
                    val_btn.click(fn=validate_image, inputs=[val_in, val_sens, val_vis], outputs=[val_out])

                with gr.Tab("Batch Check"):
                    gr.Markdown("Upload multiple files to check archive health.")
                    batch_files = gr.File(label="Upload images", file_count="multiple", type="filepath")
                    with gr.Row():
                        batch_sens = gr.Slider(1, 10, value=5, step=1, label="Validation sensitivity")
                        batch_vis = gr.Checkbox(value=False, label="Visual corruption check")
                    batch_btn = gr.Button("Check Batch", variant="primary")
                    batch_table = gr.Dataframe(headers=["File", "Status", "Issue", "Recommendation"], datatype=["str", "str", "str", "str"])
                    batch_summary = gr.Markdown()
                    batch_btn.click(fn=batch_validate,
                                    inputs=[batch_files, batch_sens, batch_vis],
                                    outputs=[batch_table, batch_summary])

        with gr.Tab("CLI Builder"):
            gr.Markdown(
                "## Command-Line Builder\n\n"
                "Build the command you need, then copy and paste it into your terminal. "
                "[Install 2PAC](https://github.com/ricyoung/2pac) locally to use the CLI."
            )
            cli_tool = gr.Radio(["2PAC (hide/extract)", "RAT Finder (detect/scan/check)"],
                                value="2PAC (hide/extract)", label="Select tool")

            with gr.Column(visible=True) as cli_2pac_col:
                stego_sub = gr.Radio(["hide", "extract"], value="hide", label="Subcommand")
                with gr.Row():
                    with gr.Column():
                        stego_image = gr.Textbox(label="--image", placeholder="photo.png")
                        stego_data = gr.Textbox(label="--data (hide only)", placeholder="secret message")
                        stego_output = gr.Textbox(label="--output (hide only)", placeholder="out.png")
                    with gr.Column():
                        stego_password = gr.Textbox(label="--password", type="password", placeholder="optional")
                        stego_dct = gr.Checkbox(label="--dct  (use DCT mode)")
                        stego_bits = gr.Dropdown([1, 2, 3, 4], value=1, label="--bits (LSB bits/channel)")
                        stego_scatter = gr.Checkbox(label="--scatter  (spread bits over the whole image, LSB)")
                        stego_matching = gr.Checkbox(label="--matching  (LSB matching, hide only)")
                stego_cmd_out = gr.Code(label="Generated command", language="shell", interactive=False)
                for c in [stego_sub, stego_image, stego_data, stego_output, stego_password, stego_dct,
                          stego_bits, stego_scatter, stego_matching]:
                    c.change(fn=_build_stego_cmd,
                             inputs=[stego_sub, stego_image, stego_data, stego_output,
                                     stego_password, stego_dct, stego_bits, stego_scatter, stego_matching],
                             outputs=[stego_cmd_out])

            with gr.Column(visible=False) as cli_rat_col:
                rat_sub = gr.Radio(["detect", "scan", "check"], value="detect", label="Subcommand")
                with gr.Row():
                    with gr.Column():
                        rat_path = gr.Textbox(label="File or directory", placeholder="suspicious.png or ./images")
                        rat_sens = gr.Dropdown(["low", "medium", "high"], value="medium", label="--sensitivity")
                        rat_workers = gr.Slider(1, 16, value=1, step=1, label="--workers")
                    with gr.Column():
                        rat_thorough = gr.Checkbox(label="--thorough (scan/check)")
                        rat_visual = gr.Checkbox(label="--check-visual (scan/check)")
                        rat_repair = gr.Checkbox(label="--repair (scan)")
                        rat_delete = gr.Checkbox(label="--delete (scan, overrides --move-to)")
                with gr.Row():
                    rat_move = gr.Textbox(label="--move-to (scan)", placeholder="./quarantine")
                    rat_backup = gr.Textbox(label="--backup-dir (scan)", placeholder="./backups")
                    rat_formats = gr.CheckboxGroup(["JPEG", "PNG", "GIF", "TIFF", "BMP", "WEBP"], label="--formats (scan)")
                with gr.Row():
                    rat_nonrec = gr.Checkbox(label="--non-recursive (detect)")
                    rat_reports = gr.Checkbox(label="--visual-reports (detect)")
                    rat_reports_dir = gr.Textbox(label="--reports-dir (detect)", placeholder="./reports")
                with gr.Row():
                    rat_resume = gr.Textbox(label="--resume session ID (scan)", placeholder="abc123")
                    rat_output_file = gr.Textbox(label="--output results file (scan)", placeholder="results.txt")
                rat_cmd_out = gr.Code(label="Generated command", language="shell", interactive=False)
                for c in [rat_sub, rat_path, rat_sens, rat_workers, rat_thorough, rat_visual,
                          rat_repair, rat_delete, rat_move, rat_backup, rat_formats,
                          rat_nonrec, rat_reports, rat_reports_dir, rat_resume, rat_output_file]:
                    c.change(fn=_build_ratfinder_cmd,
                             inputs=[rat_sub, rat_path, rat_sens, rat_nonrec, rat_workers,
                                     rat_reports, rat_reports_dir, rat_thorough, rat_visual, rat_repair,
                                     rat_backup, rat_move, rat_delete, rat_formats, rat_resume, rat_output_file],
                             outputs=[rat_cmd_out])

            def _toggle_cli(tool):
                if tool.startswith("2PAC"):
                    return gr.update(visible=True), gr.update(visible=False)
                return gr.update(visible=False), gr.update(visible=True)

            cli_tool.change(fn=_toggle_cli, inputs=[cli_tool], outputs=[cli_2pac_col, cli_rat_col])

    gr.Markdown(
        "---\n"
        "[GitHub](https://github.com/ricyoung/2pac) | "
        "[DeepNeuro.AI](https://deepneuro.ai) | "
        "In memory of Jeff Young"
    )


if __name__ == "__main__":
    # max_size bounds the backlog; max_file_size rejects big uploads before
    # they are written to disk.
    demo.queue(max_size=32)
    demo.launch(theme=dark_noir, ssr_mode=False, max_file_size=f"{MAX_FILE_MB}mb")
