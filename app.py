#!/usr/bin/env python3
"""
2PAC + RAT Finder - Hugging Face Space UI.

Two tools:
  - 2PAC: hide and extract secret data in images
  - RAT Finder: detect steganography, find corrupt images
"""

import atexit
import functools
import html
import io
import math
import os
import re
import shlex
import shutil
import tempfile
import time
import warnings

import gradio as gr
import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import gaussian_filter, gaussian_filter1d, maximum_filter

from adaptive_steg import AdaptiveStegEmbedder
from dct_steg import DctStegEmbedder
import find_bad_images
from jpeg_adaptive_steg import JpegAdaptiveStegEmbedder
import rat_finder
from rdh_embedder import RdhEmbedder
from steg_embedder import StegEmbedder
import stego_payload
from twopac_utils import slider_to_sensitivity


lsb = StegEmbedder()
dct = DctStegEmbedder()
rdh = RdhEmbedder()
adaptive = AdaptiveStegEmbedder()
jpeg_adaptive = JpegAdaptiveStegEmbedder()

# --- Limits for the public app -------------------------------------------
# Image work costs memory in proportion to the decoded pixel count, not the
# upload size: a 500 KB flat PNG can decode to 169 MP and several gigabytes.
# Every handler checks these before doing any work. Use the CLI for bigger
# images.
MAX_PIXELS = int(os.environ.get('TWOPAC_MAX_PIXELS', 25_000_000))
MAX_FILE_MB = int(os.environ.get('TWOPAC_MAX_FILE_MB', 25))
MAX_BATCH_FILES = 50
# Adaptive mode scores every pixel and runs a trellis over the ones it uses,
# so it gets a tighter limit than the other methods.
MAX_ADAPTIVE_PIXELS = int(os.environ.get('TWOPAC_MAX_ADAPTIVE_PIXELS', 6_000_000))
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
    return (f"{_badge('Too large', 'red')}\n\n"
            f"This image {size}; the web app accepts up to "
            f"**{MAX_PIXELS / 1e6:.0f} MP**. Use the command-line tools for larger images.")


def _upload_problem(path):
    """Return an error message if an uploaded file is over the limits, else None."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return f"{_badge('Error', 'red')}\n\nCould not read the uploaded file."
    if size > MAX_FILE_MB * 1024 * 1024:
        return (f"{_badge('Too large', 'red')}\n\nThis file is **{size / 1e6:.1f} MB**; "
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
        return (f"{_badge('Too large', 'red')}\n\nThis animation has {frames:,} frames; "
                "that is too much to decode in the web app.")
    return None


# Extracted files are written here for download. Private to this process;
# old ones are pruned on each extraction.
EXTRACT_DIR = tempfile.mkdtemp(prefix='2pac_extract_')
atexit.register(shutil.rmtree, EXTRACT_DIR, ignore_errors=True)
MAX_TEXT_SHOWN = 100_000

# Hidden JPEGs are written here for download: a JPEG cannot go through
# gr.Image, which would hand the visitor a re-encoded copy without the data.
HIDDEN_DIR = tempfile.mkdtemp(prefix='2pac_hidden_')
atexit.register(shutil.rmtree, HIDDEN_DIR, ignore_errors=True)


def _fresh_folder(parent):
    """A new private folder under ``parent``, pruning ones over ten minutes old."""
    now = time.time()
    for name in os.listdir(parent):
        old = os.path.join(parent, name)
        if now - os.path.getmtime(old) > 600:
            shutil.rmtree(old, ignore_errors=True)
    return tempfile.mkdtemp(dir=parent)


def _offer_download(payload):
    """Write an extracted payload to a private path Gradio can serve."""
    folder = _fresh_folder(EXTRACT_DIR)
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
        return None, "Type something to hide, or choose a file."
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


_TONES = {'green': 'ok', 'yellow': 'warn', 'red': 'bad', 'blue': 'info', 'purple': 'info'}


def _badge(label, tone):
    """A short status stamp. Styled by the .stamp rules in APP_CSS."""
    return f"<span class='stamp stamp-{_TONES.get(tone, 'info')}'>{label}</span>"


def _verdict(headline, tone, score=None, note=''):
    """The large result line that opens a report, with an optional 0-100 meter."""
    meter = ''
    if score is not None:
        pct = max(0.0, min(float(score), 100.0))
        meter = (f"<div class='meter'><div class='meter-fill' style='width:{pct:.0f}%'></div></div>"
                 f"<div class='meter-note'>Suspicion score {pct:.0f} out of 100</div>")
    # Notes can quote library and decoder messages, so they are escaped.
    note = f"<div class='verdict-note'>{html.escape(str(note))}</div>" if note else ''
    return (f"<div class='verdict verdict-{_TONES.get(tone, 'info')}'>"
            f"<div class='verdict-word'>{headline}</div>{note}{meter}</div>")


def _size(n):
    """A byte count for people: 512 bytes, 14 KB, 2.3 MB."""
    if n < 1024:
        return f"{n:,} bytes"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n / 1024 / 1024:.1f} MB"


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


def _ridge(rng, width, base, height, rough):
    """One mountain outline: summed octaves of smoothed noise."""
    line = np.zeros(width)
    for octave in range(6):
        scale = 2 ** octave
        line += gaussian_filter1d(rng.standard_normal(width), width / (6 * scale),
                                  mode='wrap') * scale ** rough
    line = (line - line.min()) / (np.ptp(line) + 1e-9)
    return base - height * line


@functools.lru_cache(maxsize=1)
def _sample_scene():
    """The sample photo: a lake at dusk, drawn from seeded noise.

    It has what a real photo has and the old flat drawing lacked: a smooth
    sky, textured ridges and water, and sensor grain. That is what lets the
    demo show *where* each method puts its changes. The seed is fixed, so
    every visitor and every test gets the same picture.
    """
    width, height = 480, 320
    rng = np.random.default_rng(1996)
    yy = np.linspace(0, 1, height)[:, None]
    xx = np.linspace(0, 1, width)[None, :]
    horizon = 0.62

    # Sky: deep blue overhead, warm at the horizon, a low sun behind the ridges.
    t = np.clip(yy / horizon, 0, 1) ** 1.4
    top, low = np.array([38, 66, 120.]), np.array([244, 176, 122.])
    img = top + (low - top) * t[..., None] + np.zeros((height, width, 1))
    glow = np.exp(-(np.hypot((xx - 0.72) * width / height, yy - 0.50) / 0.22) ** 2)
    img += glow[..., None] * np.array([70, 60, 30.])

    # Three ridges, the nearer ones darker and rougher.
    rows = np.arange(height)[:, None]
    for base, tall, rough, colour, grain in (
            (0.60, 0.26, -0.9, (112, 104, 140), 3.0),
            (0.63, 0.20, -0.75, (70, 72, 104), 5.0),
            (0.66, 0.13, -0.6, (34, 44, 62), 8.0)):
        edge = _ridge(rng, width, base, tall, rough) * height
        texture = gaussian_filter(rng.standard_normal((height, width)), 0.7) * grain
        shade = np.array(colour, dtype=float) + texture[..., None]
        img = np.where((rows >= edge[None, :])[..., None], shade, img)

    # Lake: the scene mirrored below the waterline, darkened and rippled.
    water = int(horizon * height) + 12
    depth = height - water
    mirror = img[water - 1::-1][:depth]
    shift = (np.sin(np.arange(depth) * 0.9) * 2 + rng.standard_normal(depth) * 1.5).astype(int)
    lake = np.stack([np.roll(mirror[i], shift[i], axis=0) for i in range(depth)])
    lake = gaussian_filter(lake, (0.6, 2.5, 0)) * 0.72 + np.array([10, 18, 30.])
    lake += (gaussian_filter(rng.standard_normal((depth, width)), (0.5, 3)) * 14)[..., None]
    img[water:] = lake

    # Reeds along the near shore: fine, busy texture.
    reeds = _ridge(rng, width, 0.97, 0.10, -0.2) * height
    stalks = gaussian_filter(rng.standard_normal((height, width)), (2.5, 0.5)) * 16
    img = np.where((rows >= reeds[None, :])[..., None],
                   np.array([24, 30, 30.]) + stalks[..., None], img)

    # Sensor grain: a little everywhere, as in any real photo.
    img += rng.standard_normal(img.shape) * 1.1
    scene = np.clip(np.round(img), 0, 255).astype(np.uint8)
    # Most photos were a JPEG once (a camera or phone saves them that way),
    # and the learned detector's colour model is only judged on photos that
    # were, so the sample is saved as a quality-95 JPEG and decoded again.
    buf = io.BytesIO()
    Image.fromarray(scene).save(buf, format='JPEG', quality=95)
    scene = np.asarray(Image.open(io.BytesIO(buf.getvalue())).convert('RGB')).copy()
    scene.setflags(write=False)
    return scene


def sample_clean_image():
    return _sample_scene().copy()


def sample_damaged_image():
    """The sample with the grey and black blocks a failing disk leaves behind."""
    img = Image.fromarray(sample_clean_image(), 'RGB')
    draw = ImageDraw.Draw(img)
    width, height = img.size
    draw.rectangle((width * 2 // 5, height // 4, width, height * 3 // 5), fill=(128, 128, 128))
    draw.rectangle((0, height * 3 // 4, width, height), fill=(18, 18, 18))
    draw.rectangle((width // 6, height * 2 // 3, width * 3 // 8, height * 3 // 4), fill=(128, 128, 128))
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


DEMO_SECRET = "Meet me at the library, 3rd floor, 10pm. Bring the flash drive."
DEMO_PASSWORD = 'the demo brings its own password'
DEMO_PLACEMENTS = ('Where changes hide best', 'In order from the top-left corner')

_PLATE_DARK = np.array([10, 27, 43], dtype=np.float32)
_PLATE_LIGHT = np.array([58, 112, 164], dtype=np.float32)
_PLATE_MARK = np.array([250, 252, 252], dtype=np.float32)
_PLATE_MAX_SIDE = 1600


def _rgb(image):
    if not isinstance(image, Image.Image):
        image = Image.fromarray(np.asarray(image))
    return np.asarray(image.convert('RGB'))


def change_plate(before, after):
    """A blueprint of what hiding the data changed.

    The picture is printed in dim Prussian blue and every pixel that differs
    is marked in white, brighter where the change is larger. Sparse marks
    are thickened so a single changed pixel is still visible on screen.
    Returns ``(plate, values_changed, values_total)``.
    """
    before, after = _rgb(before), _rgb(after)
    delta = np.maximum(before, after) - np.minimum(before, after)
    values_changed = int(np.count_nonzero(delta))
    values_total = int(delta.size)

    size = delta.max(axis=2).astype(np.float32)
    marked = size > 0
    if marked.any():
        # Scale to the typical change so +-1 edits are full white and the
        # few large DCT differences do not wash the rest out.
        strength = np.clip(size / max(1.0, float(np.percentile(size[marked], 95))), 0, 1)
        strength[marked] = np.maximum(strength[marked], 0.4)
        reach = 2 * max(1, round(max(marked.shape) / 400)) + 1
        if marked.mean() * reach * reach < 0.5:
            strength = maximum_filter(strength, size=reach)
    else:
        strength = size

    tone = (before.astype(np.float32).mean(axis=2) / 255.0)[..., None]
    plate = _PLATE_DARK + (_PLATE_LIGHT - _PLATE_DARK) * tone
    plate += (_PLATE_MARK - plate) * strength[..., None]
    plate = Image.fromarray(np.clip(plate, 0, 255).astype(np.uint8))
    if max(plate.size) > _PLATE_MAX_SIDE:
        plate.thumbnail((_PLATE_MAX_SIDE, _PLATE_MAX_SIDE), Image.Resampling.BOX)
    return np.asarray(plate), values_changed, values_total


def _share(part, whole):
    pct = part / whole * 100 if whole else 0
    return f"{pct:.2f}%" if pct < 1 else f"{pct:.1f}%"


def start_here_demo(secret_text, placement=DEMO_PLACEMENTS[0]):
    """The front-page demo: hide a message in the sample photo and read it back.

    Returns ``(original, with message, change plate, markdown)``.
    """
    if not secret_text or not secret_text.strip():
        secret_text = DEMO_SECRET
    best_places = placement != DEMO_PLACEMENTS[1]

    input_path = output_path = None
    try:
        image = sample_clean_image()
        input_path = _save_numpy_image(image)
        with tempfile.NamedTemporaryFile(delete=False, suffix='.png') as tmp:
            output_path = tmp.name

        if best_places:
            ok, msg, _ = adaptive.embed_data(input_path, secret_text, output_path,
                                             password=DEMO_PASSWORD)
        else:
            ok, msg, _ = lsb.embed_data(input_path, secret_text, output_path, bits_per_channel=1)
        if not ok:
            return image, None, None, f"{_badge('Not hidden', 'red')} {msg}"

        with Image.open(output_path) as img:
            stego = np.array(img.convert('RGB'))
        plate, changed, total = change_plate(image, stego)

        if best_places:
            ok, msg, extracted = adaptive.extract_data(output_path, password=DEMO_PASSWORD)
        else:
            ok, msg, extracted = lsb.extract_data(output_path, bits_per_channel=1)
        if not ok:
            return image, stego, plate, f"{_badge('Not read back', 'red')} {msg}"

        where = (
            "Most of the white marks in frame 3 sit in the ridges, the water and the reeds; few "
            "land in the smooth sky, where a change is easiest to detect. The short dash in the "
            "top-left corner is the random salt that goes with the password."
            if best_places else
            "The white dash at the top-left of frame 3 is the whole message: this method fills "
            "pixels in order from the first one, which is exactly where a detector looks first."
        )
        result = (
            f"**{changed:,} of {total:,}** colour values changed, each by a single step out of "
            f"256. That is {_share(changed, total)} of the picture. {where}\n\n"
            f"Read back out of frame 2:\n\n{_fenced(extracted)}"
        )
        return image, stego, plate, result
    except Exception as e:
        return None, None, None, f"{_badge('Error', 'red')} {str(e)}"
    finally:
        _cleanup(input_path, output_path)


def visualize_bit_layers(image, channel):
    """Extract and display all 8 bit planes for a selected channel."""
    if image is None:
        return None, "Choose an image first."
    problem = _array_problem(image)
    if problem:
        return None, problem

    channel_idx = {'Red': 0, 'Green': 1, 'Blue': 2}.get(channel, 1)

    arr = np.array(image)
    if arr.ndim == 2:
        arr = np.stack([arr] * 3, axis=-1)
    ch = arr[:, :, channel_idx]
    # The grid is 8x the input, so show large images at reduced size
    # (every Nth pixel; bit planes keep their look).
    step = max(1, math.ceil(math.sqrt(ch.size / 1_000_000)))
    ch = ch[::step, ::step]

    h, w = ch.shape
    grid = np.zeros((h * 2, w * 4, 3), dtype=np.uint8)
    for bit in range(8):
        plane = ((ch >> bit) & 1) * 255
        row, col = bit // 4, bit % 4
        grid[row * h:(row + 1) * h, col * w:(col + 1) * w] = plane[..., None].astype(np.uint8)

    info = (
        f"**{channel.capitalize()} channel, split into its 8 bits.** Top row: bits 0 to 3. "
        "Bottom row: bits 4 to 7. White means the bit is 1.\n\n"
        "Bit 0, top left, is the lowest bit and the one 2PAC writes to. In a camera photo it "
        "already looks like static, which is why a message there goes unseen. If part of it "
        "looks different from the rest (a band of finer or coarser static, or a flat area "
        "that suddenly has noise), something may have been written there.\n\n"
        "Bits 6 and 7, bottom right, carry the picture you actually see."
        + (f"\n\n*Large image: showing every {step}th pixel.*" if step > 1 else "")
    )
    return grid, info


HIDE_KEEP_PNG = ("Download the result and keep it as a PNG. Saving it as a JPEG, or sending it "
                 "through an app that recompresses pictures, erases the hidden data.")


def hide_lsb(image, secret_text, password, bits_per_channel, scatter=False, matching=False,
             file_obj=None):
    if image is None:
        return None, None, "Choose a photo first."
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

        if matching:
            bits_per_channel = 1
        with Image.open(input_path) as img:
            capacity = lsb.calculate_capacity(img, bits_per_channel)
        data_size = stego_payload.encoded_size(secret_text, password or None)

        if data_size > capacity:
            return None, None, (
                f"{_badge('Too large', 'red')}\n\n"
                f"This needs **{data_size:,} bytes**, and the photo has room for "
                f"**{capacity:,} bytes** with these settings.\n\n"
                "Use a larger photo" + ("." if matching else " or more bits per channel.")
            )

        pwd = password if password else None
        ok, msg, stats = lsb.embed_data(input_path, secret_text, output_path,
                                        password=pwd, bits_per_channel=bits_per_channel,
                                        scatter=scatter, matching=matching)
        if not ok:
            return None, None, f"{_badge('Not hidden', 'red')}\n\n{msg}"

        with Image.open(output_path) as img:
            result_img = img.convert('RGB')
        result = (
            f"{_verdict('Hidden with LSB matching' if matching else 'Hidden with LSB', 'green')}\n\n"
            f"- **Hidden:** {stats['kind']}, {stats['data_size']:,} bytes after compression and encryption\n"
            f"- **Encryption:** {stats['encryption']}\n"
            + _marker_line(stats['encrypted'],
                           "RAT Finder cannot measure LSB matching." if stats['matching'] else
                           "Statistical tests can still measure LSB replacement; LSB matching avoids that.") +
            f"- **Bits per channel:** {stats['bits_per_channel']}\n"
            f"- **Scattered:** {'Yes' if scatter else 'No'}\n"
            f"- **Room used:** {stats['utilization']}\n\n"
            f"{HIDE_KEEP_PNG}"
        )
        return image, result_img, result
    except Exception as e:
        return image, None, f"{_badge('Error', 'red')}\n\n{str(e)}"
    finally:
        _cleanup(input_path, output_path)


def hide_adaptive(image, secret_text, password, file_obj=None):
    """Content-adaptive embedding: fewest changes, placed where they hide best."""
    if image is None:
        return None, None, "Choose a photo first."
    problem = _array_problem(image)
    if problem:
        return None, None, problem
    pixels = int(image.shape[0]) * int(image.shape[1])
    if pixels > MAX_ADAPTIVE_PIXELS:
        return None, None, (
            f"{_badge('Too large', 'red')}\n\n"
            f"Adaptive mode works on photos up to **{MAX_ADAPTIVE_PIXELS / 1e6:.0f} MP** in the "
            f"web app; this one has {pixels / 1e6:.1f} MP. Use a smaller photo, another method, "
            "or the command-line tool."
        )
    if not password:
        return None, None, (
            f"{_badge('Password needed', 'yellow')}\n\n"
            "Adaptive mode places the data in an order that comes from the password, so it "
            "cannot work without one. Add a password and try again."
        )
    secret_text, problem = _secret_from(secret_text, file_obj)
    if problem:
        return None, None, problem

    input_path = output_path = None
    try:
        input_path = _save_numpy_image(image)
        with tempfile.NamedTemporaryFile(delete=False, suffix='.png') as tmp:
            output_path = tmp.name

        ok, msg, stats = adaptive.embed_data(input_path, secret_text, output_path, password=password)
        if not ok:
            tone = 'Too large' if 'too large' in msg.lower() or 'capacity' in msg.lower() else 'Not hidden'
            return None, None, f"{_badge(tone, 'red')}\n\n{msg}"

        with Image.open(output_path) as img:
            result_img = img.convert('RGB')
        result = (
            f"{_verdict('Hidden with adaptive embedding', 'green')}\n\n"
            f"- **Hidden:** {stats['kind']}, {stats['data_size']:,} bytes after compression and encryption\n"
            f"- **Encryption:** {stats['encryption']}\n"
            + _marker_line(True, "Changes are ±1 and sit in textured areas; RAT Finder's "
                                 "statistical tests cannot measure them.") +
            f"- **Efficiency:** {stats['bits_per_change']} hidden bits for every value changed "
            "(plain LSB manages 2)\n"
            f"- **Room used:** {stats['utilization']}\n\n"
            f"{HIDE_KEEP_PNG}"
        )
        return image, result_img, result
    except Exception as e:
        return image, None, f"{_badge('Error', 'red')}\n\n{str(e)}"
    finally:
        _cleanup(input_path, output_path)


def hide_dct(image, secret_text, password, file_obj=None):
    if image is None:
        return None, None, "Choose a photo first."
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
            return None, None, f"{_badge('Not hidden', 'red')}\n\n{msg}"

        with Image.open(output_path) as img:
            result_img = img.convert('RGB')
        result = (
            f"{_verdict('Hidden with DCT', 'green')}\n\n"
            f"- **Hidden:** {stats['data_size']:,} bytes\n"
            f"- **Encryption:** {'AES-256-GCM' if stats['encrypted'] else 'No'}\n"
            + _marker_line(stats['encrypted'],
                           "The DCT lattice itself stays detectable (RAT Finder finds it).") +
            f"- **Blocks used:** {stats['blocks_used']:,} of {stats['total_blocks']:,}\n"
            f"- **Image quality (PSNR):** {stats['psnr_db']} dB\n\n"
            "This one survives being saved as a JPEG at quality 95 or so. Lower qualities and "
            "resizing still destroy it."
        )
        return image, result_img, result
    except Exception as e:
        return image, None, f"{_badge('Error', 'red')}\n\n{str(e)}"
    finally:
        _cleanup(input_path, output_path)


def hide_jpeg_adaptive(image, secret_text, password, file_obj=None):
    """Adaptive hiding inside a JPEG's coefficients.

    Returns ``(cover, result, markdown, jpeg path)``: the photo as a plain
    quality-90 JPEG and as the JPEG that carries the data, both decoded for
    display, and the file to download.
    """
    if image is None:
        return None, None, "Choose a photo first.", None
    problem = _array_problem(image)
    if problem:
        return None, None, problem, None
    pixels = int(image.shape[0]) * int(image.shape[1])
    if pixels > MAX_ADAPTIVE_PIXELS:
        return None, None, (
            f"{_badge('Too large', 'red')}\n\n"
            f"Adaptive JPEG works on photos up to **{MAX_ADAPTIVE_PIXELS / 1e6:.0f} MP** in the "
            f"web app; this one has {pixels / 1e6:.1f} MP. Use a smaller photo or the "
            "command-line tool."
        ), None
    if not password:
        return None, None, (
            f"{_badge('Password needed', 'yellow')}\n\n"
            "Adaptive JPEG places the data in an order that comes from the password, so it "
            "cannot work without one. Add a password and try again."
        ), None
    secret_text, problem = _secret_from(secret_text, file_obj)
    if problem:
        return None, None, problem, None

    try:
        with tempfile.TemporaryDirectory(prefix='2pac_jpeg_') as work:
            cover_path = os.path.join(work, 'cover.jpg')
            Image.fromarray(image).convert('RGB').save(cover_path, 'JPEG',
                                                       quality=JPEG_QUALITY)
            output_path = os.path.join(_fresh_folder(HIDDEN_DIR), 'hidden.jpg')
            ok, msg, stats = jpeg_adaptive.embed_data(cover_path, secret_text, output_path,
                                                      password=password)
            if not ok:
                tone = 'Too large' if 'too large' in msg.lower() else 'Not hidden'
                return None, None, f"{_badge(tone, 'red')}\n\n{msg}", None
            with Image.open(cover_path) as img:
                cover = np.asarray(img.convert('RGB'))
        with Image.open(output_path) as img:
            result = np.asarray(img.convert('RGB'))
        info = (
            f"{_verdict('Hidden with adaptive JPEG', 'green')}\n\n"
            f"- **Hidden:** {stats['kind']}, {stats['data_size']:,} bytes after compression "
            "and encryption\n"
            f"- **Encryption:** {stats['encryption']}\n"
            + _marker_line(True, "Changes are ±1 on JPEG coefficients in busy 8×8 blocks; "
                                 "RAT Finder's tests cannot measure them.") +
            f"- **Changed:** {stats['coefficients_changed']:,} JPEG coefficients, "
            f"{stats['bits_per_change']} hidden bits for each\n"
            f"- **Room used:** {stats['utilization']}\n\n"
            f"Your photo was first saved as a JPEG at quality {JPEG_QUALITY}, and the data "
            "hidden in that JPEG. **Download the .jpg file above.** It is the only copy "
            "that carries the data: the preview pictures are re-encoded for display, and "
            "re-saving or resizing the JPEG erases the message."
        )
        return cover, result, info, output_path
    except Exception as e:
        return None, None, f"{_badge('Error', 'red')}\n\n{str(e)}", None


HIDE_METHODS = ('LSB', 'LSB matching', 'Adaptive', 'DCT')
JPEG_QUALITY = 90
# The Hide tab also offers hiding inside a JPEG; the comparison does not.
HIDE_TAB_METHODS = HIDE_METHODS + ('Adaptive JPEG',)
METHOD_HELP = {
    'LSB': "**LSB** overwrites the lowest bit of each colour value, in order. It holds the "
           "most. RAT Finder's statistical tests can measure it.",
    'LSB matching': "**LSB matching** nudges a value up or down by one instead of overwriting "
                    "its last bit. Same room as 1-bit LSB, and the classic statistical tests "
                    "cannot measure it.",
    'Adaptive': "**Adaptive** scores every pixel, then makes as few changes as it can in the "
                "places that hide them best: texture and noise, not smooth sky. About half the "
                "room of LSB and half the changes of LSB matching. Needs a password.",
    'DCT': "**DCT** stores the data in the frequencies JPEG keeps, so it survives being saved "
           "as a JPEG at quality 95 or so. It holds far less, and RAT Finder can identify it.",
    'Adaptive JPEG': "**Adaptive JPEG** saves the photo as a JPEG, then hides the data in the "
                     "JPEG itself: the fewest changes it can make, in the busiest 8×8 blocks. "
                     "The result is a .jpg to download. Needs a password.",
}
HIDE_RESULT_LABEL = "Result: download this PNG"
HIDE_EMPTY = ("The finished image appears here, next to a map of every pixel that changed.")


def _empty(text):
    """The marked-out space where a tab's result will appear."""
    return f'<div class="tp-empty">{text}</div>'


def capacity_note(image, method_name, bits):
    """One line under the method choice: how much this photo holds that way."""
    if image is None:
        return ""
    try:
        arr = np.asarray(image)
        pixels = int(arr.shape[0]) * int(arr.shape[1])
        if pixels > MAX_PIXELS or (method_name in ('Adaptive', 'Adaptive JPEG')
                                   and pixels > MAX_ADAPTIVE_PIXELS):
            return ""       # the handler explains the limit when asked to hide
        pil = Image.fromarray(arr)
        if method_name == 'Adaptive JPEG':
            room = jpeg_adaptive.calculate_capacity(pil)
        elif method_name == 'DCT':
            room = dct.calculate_capacity(pil)
        elif method_name == 'Adaptive':
            room = adaptive.calculate_capacity(pil)
        else:
            room = lsb.calculate_capacity(pil, 1 if method_name == 'LSB matching' else int(bits))
    except Exception:
        return ""
    if room <= 0:
        return "This photo is too small to hold anything with this method."
    return (f"This photo has room for about **{_size(room)}** this way: roughly "
            f"{max(1, room // 6):,} words of plain text.")


def method_changed(method_name, image, bits):
    """Show only the options the chosen method has."""
    return (METHOD_HELP.get(method_name, ''),
            gr.update(visible=method_name == 'LSB'),
            gr.update(visible=method_name in ('LSB', 'LSB matching')),
            capacity_note(image, method_name, bits))


def _hide(method_name, image, text, password, bits, scatter, file_obj):
    """Hide with the chosen method.

    Returns ``(result image, change plate, markdown, JPEG to download or None)``.
    """
    jpeg_path = None
    if method_name == 'Adaptive JPEG':
        original, result_img, info, jpeg_path = hide_jpeg_adaptive(image, text, password,
                                                                   file_obj=file_obj)
    elif method_name == 'DCT':
        original, result_img, info = hide_dct(image, text, password, file_obj=file_obj)
    elif method_name == 'Adaptive':
        original, result_img, info = hide_adaptive(image, text, password, file_obj=file_obj)
    else:
        original, result_img, info = hide_lsb(image, text, password, bits, scatter=scatter,
                                              matching=method_name == 'LSB matching',
                                              file_obj=file_obj)
    if result_img is None:
        return None, None, info, None
    plate, changed, total = change_plate(original, result_img)
    what = ("the decoded pictures differ in" if jpeg_path else "")
    info += (f"\n\n**What changed:** {what + ' ' if what else ''}{changed:,} of {total:,} "
             f"colour values ({_share(changed, total)}). Each white mark on the map is a "
             "changed pixel.")
    return result_img, plate, info, jpeg_path


def hide_router(method_name, image, text, password, bits, scatter, file_obj):
    """Hide with the chosen method. Returns ``(result image, change plate, markdown)``."""
    return _hide(method_name, image, text, password, bits, scatter, file_obj)[:3]


def hide_for_page(method_name, image, text, password, bits, scatter, file_obj):
    """``hide_router`` plus the download for a hidden JPEG."""
    result_img, plate, info, jpeg_path = _hide(method_name, image, text, password, bits,
                                               scatter, file_obj)
    if jpeg_path:
        # The preview is a re-encoded copy without the data: no download
        # button on it, and the real file offered below instead.
        shown = gr.update(value=result_img, label="Preview: download the .jpg below",
                          buttons=["fullscreen"])
    else:
        shown = gr.update(value=result_img, label=HIDE_RESULT_LABEL,
                          buttons=["download", "fullscreen"])
    return shown, plate, info, gr.update(value=jpeg_path, visible=bool(jpeg_path))


# ---- Compare: one payload, every method ------------------------------------

COMPARE_AMOUNTS = ('The message above',
                   'Random data filling 5% of the photo',
                   'Random data filling 30% of the photo')
# Larger photos are scaled down first: the comparison runs every method, every
# detector and a JPEG round trip, about 10 seconds per megapixel.
COMPARE_PIXELS = int(os.environ.get('TWOPAC_COMPARE_PIXELS', 1_000_000))
_COMPARE_FILL = {COMPARE_AMOUNTS[1]: 0.05, COMPARE_AMOUNTS[2]: 0.30}


def _compare_payload(image, secret_text, amount):
    """What every method is asked to hide. Random bytes do not compress, so the
    size is the size: a share of the photo's room at one bit per colour value."""
    fill = _COMPARE_FILL.get(amount)
    if fill is None:
        text = secret_text if secret_text and secret_text.strip() else DEMO_SECRET
        return text, f"the message ({len(text.encode('utf-8')):,} bytes)"
    values = int(image.shape[0]) * int(image.shape[1]) * 3
    size = max(1, int(values / 8 * fill) - stego_payload.KEYED_OVERHEAD - 64)
    data = np.random.default_rng(2026).integers(0, 256, size, dtype=np.uint8).tobytes()
    return (stego_payload.Payload(stego_payload.KIND_FILE, data, 'random.bin'),
            f"{_size(size)} of random data")


def _smooth_share(before, after):
    """Share of the changed pixels that sit in the smoother half of the picture,
    the half where a change is easiest to detect."""
    gray = before.astype(np.float32).mean(axis=2)
    texture = gaussian_filter(np.abs(gray - gaussian_filter(gray, 1.0)), 2.0)
    smooth = texture <= np.median(texture)
    changed = np.any(before != after, axis=2)
    count = int(changed.sum())
    return (float((changed & smooth).sum()) / count) if count else 0.0


def _embed_for_compare(method, cover_path, payload, out_path):
    if method == 'Adaptive':
        return adaptive.embed_data(cover_path, payload, out_path, password=DEMO_PASSWORD)
    if method == 'DCT':
        return dct.embed_data(cover_path, payload, out_path, password=DEMO_PASSWORD)
    return lsb.embed_data(cover_path, payload, out_path, password=DEMO_PASSWORD,
                          bits_per_channel=1, matching=method == 'LSB matching')


def _read_back(method, path):
    if method == 'Adaptive':
        ok, _, payload = adaptive.extract_payload(path, password=DEMO_PASSWORD)
    elif method == 'DCT':
        ok, _, payload = dct.extract_payload(path, password=DEMO_PASSWORD)
    else:
        ok, _, payload = lsb.extract_payload(path, password=DEMO_PASSWORD, bits_per_channel=1)
    return payload if ok else None


def _survives_jpeg(method, stego_path, payload):
    """Save as a JPEG at quality 95, decode it again, and try to read the data."""
    jpeg_path = back_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix='.jpg') as tmp:
            jpeg_path = tmp.name
        with tempfile.NamedTemporaryFile(delete=False, suffix='.png') as tmp:
            back_path = tmp.name
        with Image.open(stego_path) as img:
            img.convert('RGB').save(jpeg_path, 'JPEG', quality=95)
        with Image.open(jpeg_path) as img:
            img.convert('RGB').save(back_path, 'PNG')
        found = _read_back(method, back_path)
        return found is not None and found.data == stego_payload.as_payload(payload).data
    except Exception:
        return False
    finally:
        _cleanup(jpeg_path, back_path)


def compare_methods(image, secret_text, amount=COMPARE_AMOUNTS[0]):
    """Hide the same thing with every method and measure each result.

    Returns ``(gallery items, markdown)``. Each gallery item is a change
    plate with its caption.
    """
    if image is None:
        image = sample_clean_image()
    problem = _array_problem(np.asarray(image))
    if problem:
        return [], problem
    image = _rgb(image)
    scaled = ''
    pixels = int(image.shape[0]) * int(image.shape[1])
    if pixels > COMPARE_PIXELS:
        factor = (COMPARE_PIXELS / pixels) ** 0.5
        size = (max(8, int(image.shape[1] * factor)), max(8, int(image.shape[0] * factor)))
        image = np.asarray(Image.fromarray(image).resize(size, Image.Resampling.LANCZOS))
        scaled = (f" The photo was scaled down to {size[0]:,} × {size[1]:,} pixels first, to "
                  "keep the comparison quick.")

    payload, described = _compare_payload(image, secret_text, amount)
    cover_path = None
    try:
        cover_path = _save_numpy_image(image)
        # The learned detector only means something on photos it judges clean.
        cover_learned = rat_finder.check_learned(cover_path)
        use_learned = 'score' in cover_learned[2] and not cover_learned[0]
        gallery, rows, found_by = [], [], []
        for method in HIDE_METHODS:
            out_path = None
            try:
                with tempfile.NamedTemporaryFile(delete=False, suffix='.png') as tmp:
                    out_path = tmp.name
                ok, msg, _ = _embed_for_compare(method, cover_path, payload, out_path)
                if not ok:
                    reason = 'does not fit' if 'too large' in msg.lower() or 'capacity' in msg.lower() else 'failed'
                    rows.append(f"| {method} | {reason} | | | |")
                    continue
                with Image.open(out_path) as img:
                    stego = np.array(img.convert('RGB'))
                plate, changed, total = change_plate(image, stego)
                smooth = _smooth_share(image, stego)
                flagged, score, details = rat_finder.analyze_image(out_path, sensitivity='medium',
                                                                   learned=use_learned)
                deciders = [SIGNAL_LABELS.get(k, k) for k in rat_finder.STRONG_SIGNALS
                            if isinstance(details.get(k), dict) and details[k].get('suspicious')]
                if flagged:
                    found_by.append(f"**{method}** (by {', '.join(deciders)})")
                if flagged:
                    verdict = _badge('Found', 'red')
                elif (details.get('learned_analysis') or {}).get('suspicious'):
                    verdict = _badge('Suspected', 'yellow')
                else:
                    verdict = _badge('Not found', 'green')
                survives = 'yes' if _survives_jpeg(method, out_path, payload) else 'no'
                rows.append(f"| {method} | {changed:,} ({_share(changed, total)}) | "
                            f"{smooth * 100:.0f}% | {verdict} {score:.0f} | {survives} |")
                gallery.append((plate, f"{method}: {changed:,} values changed"))
            finally:
                _cleanup(out_path)

        summary = (f"Every method hid **{described}** in the same photo, encrypted with the same "
                   "password, so no marker gives any of them away. ")
        if found_by:
            summary += f"RAT Finder found the data hidden with {'; '.join(found_by)}."
        else:
            summary += "RAT Finder found none of them at this size."
        summary += scaled
        if 'score' in cover_learned[2] and not use_learned:
            summary += (" The learned detector reacts to your original photo too, so it was left "
                        "out: on this photo its results would mean nothing.")
        table = "\n".join([
            "| Method | Changed | In smooth areas | RAT Finder | Survives JPEG |",
            "|---|---|---|---|---|",
            *rows])
        notes = ("*In smooth areas* is the share of changed pixels in the smoother half of the "
                 "photo, where a change is easiest to spot. LSB and LSB matching fill the photo "
                 "from the top, so their share depends on what is at the top: here, often sky. "
                 "*Survives JPEG* is measured: the result is saved as a JPEG at "
                 "quality 95, decoded and read again. RAT Finder runs at medium sensitivity. Its "
                 "statistical tests are built for LSB replacement; *Suspected* means only its "
                 "learned detector reacted (it judged your original photo clean). "
                 "*Not found* is a limit of the detector, not proof the data is safe.")
        return gallery, f"{summary}\n\n{table}\n\n{notes}"
    except Exception as e:
        return [], f"{_badge('Error', 'red')} {str(e)}"
    finally:
        _cleanup(cover_path)


def compare_for_page(image, secret_text, amount):
    """``compare_methods`` laid out as one frame per method."""
    gallery, md = compare_methods(image, secret_text, amount)
    plates = {caption.split(':')[0]: (plate, caption) for plate, caption in gallery}
    frames = []
    for method in HIDE_METHODS:
        if method in plates:
            plate, caption = plates[method]
            frames.append(gr.update(value=plate, label=caption))
        else:
            frames.append(gr.update(value=None, label=f"{method}: did not fit" if gallery else method))
    return (*frames, md)


EXTRACT_METHODS = ('Auto', 'LSB', 'Adaptive', 'Adaptive JPEG', 'DCT', 'RDH')
_METHOD_NAMES = {'LSB': 'LSB', 'Adaptive': 'adaptive embedding',
                 'Adaptive JPEG': 'adaptive JPEG embedding', 'DCT': 'DCT',
                 'RDH': 'reversible data hiding'}


# How a failed attempt reads when the method simply found nothing. Anything
# else ("not encrypted but a password was given", "data is damaged") is worth
# showing even when another method is tried afterwards.
_NOTHING_THERE = ('No ', 'Adaptive mode needs', 'JPEG adaptive mode needs', 'Error extracting')


def _extract_attempts(method, bits_per_channel, scatter, has_password):
    """The (method, bits, scatter) settings to try, in order."""
    if method != 'Auto':
        return [(method, int(bits_per_channel or 1), bool(scatter))]
    tries = [('LSB', 1, False), ('LSB', 1, True)]
    if has_password:
        tries += [('Adaptive', 1, False), ('Adaptive JPEG', 1, False)]
    tries += [('DCT', 1, False), ('RDH', 1, False)]
    tries += [('LSB', bits, spread) for bits in (2, 3, 4) for spread in (False, True)]
    return tries


def _extract_once(path, password, method, bits, scatter):
    if method == 'DCT':
        return dct.extract_payload(path, password=password)
    if method == 'RDH':
        return rdh.extract_payload(path, password=password)
    if method == 'Adaptive':
        return adaptive.extract_payload(path, password=password)
    if method == 'Adaptive JPEG':
        return jpeg_adaptive.extract_payload(path, password=password)
    return lsb.extract_payload(path, password=password, bits_per_channel=bits, scatter=scatter)


def _settings_text(method, bits, scatter):
    text = _METHOD_NAMES.get(method, method)
    if method == 'LSB':
        text += f", {bits} bit{'s' if bits > 1 else ''} per channel"
        if scatter:
            text += ", scattered"
    return text


def extract_data(file_obj, password, bits_per_channel, method, scatter=False):
    """Returns (markdown, path of a file to download or None).

    ``method`` is one of EXTRACT_METHODS. 'Auto' tries every method and
    setting 2PAC has and reports the one that worked.
    """
    path = _file_path(file_obj)
    if not path:
        return "Choose an image first.", None
    problem = _upload_problem(path)
    if problem:
        return problem, None

    try:
        pwd = password if password else None
        ok, msg, payload, used = False, '', None, None
        specific = None     # a failure that says more than "nothing found"
        for attempt in _extract_attempts(method, bits_per_channel, scatter, bool(pwd)):
            ok, msg, payload = _extract_once(path, pwd, *attempt)
            if ok:
                used = attempt
                break
            if specific is None and not msg.startswith(_NOTHING_THERE):
                specific = msg

        if not ok:
            if method == 'Auto':
                msg = specific or stego_payload.not_found_message(pwd).replace(
                    "the password or the settings (method, bits/channel, scatter) are wrong",
                    "the password is wrong")
                hint = ("Every 2PAC method and setting was tried. If the image was re-saved "
                        "(as a JPEG or otherwise), resized or screenshotted since the data was "
                        "hidden, the data is gone (only DCT survives a high-quality JPEG save).")
            else:
                hint = ("Check the password and the settings, or choose **Find it for me** to "
                        "try every method. If the image was re-saved as a JPEG since, only DCT "
                        "data survives.")
            return f"{_verdict('Nothing extracted', 'yellow', note=msg)}\n\n{hint}", None

        # The status line of a file payload quotes its (untrusted) name, so
        # only the fixed text-payload warning is ever shown as markup.
        caution = (f"{_badge('Caution', 'yellow')} {msg}\n\n"
                   if 'WARNING' in msg and not payload.is_file else "")
        found = f"Found with {_settings_text(*used)}." if method == 'Auto' else ''
        head = f"{_verdict('Extracted', 'green', note=found)}\n\n{caution}"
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
        return f"{_badge('Error', 'red')}\n\n{str(e)}", None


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
    'learned_analysis': 'Learned detector (±1 noise)',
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
    if key == 'learned_analysis':
        if 'score' in details:
            return f"score {details['score']:.2f}, limit {details['limit']:.2f}"
        return details.get('note', '')
    if key == 'trailing_data_analysis':
        return f"{details.get('appended_bytes', 0):,} bytes appended"
    if key == 'metadata_analysis' and details.get('suspicious_markers'):
        return f"{len(details['suspicious_markers'])} marker(s)"
    return ''


DETECT_LIMITS = (
    "**What this cannot see.** The statistical tests measure LSB *replacement*. Signatures "
    "identify 2PAC payloads hidden without a password, 2PAC DCT and reversible images, and "
    "readable text left by simple LSB tools. Data hidden with LSB matching or adaptive "
    "embedding is seen only by the learned detector, which is off unless you tick it. "
    "JPEG-domain hiding (F5, J-UNIWARD, 2PAC's Adaptive JPEG) goes unseen. A clean result is "
    "not proof that nothing is there."
)


LEARNED_NOTE = (
    "**About the learned detector.** It was trained on two photo collections (greyscale "
    "BOSSbase photos and colour photos from Pexels) to tell the faint ±1 noise of LSB "
    "matching and adaptive hiding from a camera's own. Tested on 1,000 BOSSbase photos it "
    "never saw, it reacted to about 2 clean photos in 100, caught about half of LSB matching "
    "at 0.2 bits per pixel and 80% at 0.4, but under 1 in 20 adaptive payloads up to 0.2 "
    "bits per pixel. It works best on photos that were a JPEG once, as most photos were. On "
    "colour photos that never were it can be badly wrong (it reacted to every scanned-film "
    "photo we tried and to three in four of a set of high-resolution PNG photos), so it "
    "first looks for the 8×8 grid a JPEG save leaves and skips colour photos without one. "
    "A photo shrunk after it was saved as a JPEG often loses that grid and is skipped too. "
    "It is not run on JPEG files. Treat a reaction as a reason to look closer, not as a "
    "finding."
)


def detect_stego(file_obj, sensitivity, learned=False):
    path = _file_path(file_obj)
    if not path:
        return None, None, "Choose an image to analyse."
    problem = _upload_problem(path)
    if problem:
        return None, None, problem

    try:
        sens = slider_to_sensitivity(sensitivity)
        is_suspicious, confidence, details = rat_finder.analyze_image(path, sensitivity=sens,
                                                                     learned=bool(learned))
        if 'error' in details:
            return _preview(path), None, f"{_badge('Error', 'red')}\n\n{details['error']}"

        flagged = [SIGNAL_LABELS.get(key, key) for key in rat_finder.STRONG_SIGNALS
                   if isinstance(details.get(key), dict) and details[key].get('suspicious')]
        if is_suspicious:
            verdict = _verdict('Hidden data likely', 'red', confidence,
                               'Flagged by: ' + ', '.join(flagged) + '.')
        elif confidence >= 40:
            learned = (details.get('learned_analysis') or {}).get('suspicious')
            verdict = _verdict('Inconclusive', 'yellow', confidence,
                               'The learned detector reacted. It can see ±1 hiding that the '
                               'deciding tests cannot, but it also reacts to about 2 clean '
                               'photos in 100.' if learned else
                               'Some tests reacted, but none of the ones that decide.')
        else:
            verdict = _verdict('No hidden data detected', 'green', confidence,
                               'None of the deciding tests reacted.')

        lines = [verdict, ""]
        ws = details.get('weighted_stego_analysis', {}).get('details', {})
        if ws.get('estimated_rate', 0) >= rat_finder.RATE_THRESHOLDS['high']:
            lines.append(
                f"**Estimated LSB payload:** {ws['estimated_rate'] * 100:.1f}% of capacity "
                f"(about {ws.get('estimated_payload_bytes', 0):,} bytes)\n"
            )
        preview = (details.get('tool_signature_analysis', {}).get('details') or {}).get('lsb_text_preview')
        if preview:
            # Recovered from the image, so untrusted: keep it inside a code block.
            lines.extend(["**Text recovered from the lowest bit plane:**", "", _fenced(preview), ""])

        lines += ["| Test | Decides | Score | Result | What it found |",
                  "|---|---|---|---|---|"]
        ordered = sorted((key for key, value in details.items() if isinstance(value, dict)),
                         key=lambda key: key not in rat_finder.STRONG_SIGNALS)
        for key in ordered:
            result = details[key]
            lines.append(
                f"| {SIGNAL_LABELS.get(key, key)} | {'yes' if key in rat_finder.STRONG_SIGNALS else 'no'} | "
                f"{result.get('confidence', 0):.0f} | {'suspicious' if result.get('suspicious') else 'clean'} | "
                f"{_signal_note(key, result.get('details'))} |"
            )
        lines.extend(["", f"Sensitivity: **{sens}**. The other tests only shape the score.", "",
                      LEARNED_NOTE if learned else DETECT_LIMITS])

        ela_img = None
        if path.lower().endswith(('.jpg', '.jpeg', '.jfif')):
            _, _, ela_details = rat_finder.perform_ela_analysis(path)
            ela_img = ela_details.get('diff_image') if isinstance(ela_details, dict) else None
        return _preview(path), ela_img, '\n'.join(lines)
    except Exception as e:
        return None, None, f"{_badge('Error', 'red')}\n\n{str(e)}"


def validate_image(file_obj, sensitivity, check_visual):
    path = _file_path(file_obj)
    if not path:
        return "Choose an image to check."
    problem = _upload_problem(path)
    if problem:
        return problem

    try:
        sens = slider_to_sensitivity(sensitivity)
        status, message = find_bad_images.validate_image(path, thorough=True, sensitivity=sens,
                                                         check_visual=check_visual)
        if status == 'valid':
            checks = "structure, full decode, metadata" + (" and visual damage" if check_visual else "")
            return _verdict('This file is intact', 'green', note=f"It passed every check: {checks}.")
        if status == 'skipped':
            return _verdict('Not checked', 'yellow', note=message)
        if status == 'suspect':
            return (
                f"{_verdict('Looks damaged', 'yellow', note=message)}\n\n"
                "The file opens and its structure is sound, but the picture has the large flat "
                "blocks that a partly unreadable file leaves behind. Look at it before you rely "
                "on it: a picture that really is mostly one colour triggers this too."
            )

        issues = find_bad_images.diagnose_image_issue(path)
        return (
            f"{_verdict('This file is damaged', 'red', note=message)}\n\n"
            f"{_format_issues(issues)}\n\n"
            "Get a fresh copy from the source if you can. The command-line scanner can attempt "
            "a repair of JPEG, PNG and GIF files."
        )
    except Exception as e:
        return f"{_badge('Error', 'red')}\n\n{str(e)}"


def batch_validate(files, sensitivity, check_visual):
    if not files:
        return [], "Choose one or more image files."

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
            status, message = find_bad_images.validate_image(
                path, thorough=True, sensitivity=sens, check_visual=check_visual)
            if status == 'valid':
                rows.append([name, "Intact", "None", "Safe to use"])
            elif status == 'suspect':
                rows.append([name, "Looks damaged", message, "Look at it before relying on it"])
            elif status == 'skipped':
                rows.append([name, "Skipped", message, "Not checked"])
            else:
                rows.append([name, "Damaged", message, "Get a fresh copy or repair"])
        except Exception as e:
            rows.append([name, "Error", str(e), "Check the file format"])

    intact = sum(row[1] == "Intact" for row in rows)
    summary = (f"Checked **{len(rows)}** files: **{intact}** intact, "
               f"**{len(rows) - intact}** with problems or skipped.")
    return rows, summary


def check_files(files, sensitivity, check_visual):
    """One file gets a full report; several get a table."""
    if isinstance(files, (str, bytes)) or not isinstance(files, (list, tuple)):
        files = [files] if files else []
    if len(files) == 1:
        return validate_image(files[0], sensitivity, check_visual), gr.update(value=[], visible=False)
    rows, summary = batch_validate(files, sensitivity, check_visual)
    return summary, gr.update(value=rows, visible=bool(rows))


def _command(parts):
    """One line for short commands, one option per line for long ones."""
    return " \\\n  ".join(parts) if len(parts) > 3 else " ".join(parts)


def _build_stego_cmd(subcommand, image_path, data, output, password, method='LSB', bits=1,
                     scatter=False, file_path='', save_path=''):
    """The 2PAC command for these choices. Values are quoted for a POSIX shell.

    The password is never put in the command: ``--password`` alone makes the
    tool ask for it, which keeps it out of the shell history.
    """
    quote = shlex.quote
    hiding = subcommand == "hide"
    parts = ["python 2pac.py", subcommand]
    if image_path:
        parts.append(f"--image {quote(image_path)}")
    if hiding:
        if file_path:
            parts.append(f"--file {quote(file_path)}")
        elif data:
            parts.append(f"--data {quote(data)}")
        if output:
            parts.append(f"--output {quote(output)}")
    elif save_path:
        parts.append(f"--save {quote(save_path)}")
    if password or method in ('Adaptive', 'Adaptive JPEG'):
        parts.append("--password")
    flag = {'Adaptive': '--adaptive', 'Adaptive JPEG': '--jpeg-adaptive', 'DCT': '--dct',
            'RDH': '--rdh'}.get(method)
    if flag:
        parts.append(flag)
    else:
        matching = method == 'LSB matching'
        if matching and hiding:
            parts.append("--matching")
        elif not matching and bits and int(bits) != 1:
            parts.append(f"--bits {int(bits)}")
        if scatter:
            parts.append("--scatter")
    return _command(parts)


def _build_ratfinder_cmd(subcommand, path, sensitivity, non_recursive, workers,
                        visual_reports, reports_dir, thorough, check_visual, repair,
                        backup_dir, move_to, delete, formats, resume, output):
    quote = shlex.quote
    parts = ["python ratfinder.py", subcommand]
    if path:
        parts.append(quote(path))
    if subcommand == "detect":
        if sensitivity != "medium":
            parts.append(f"--sensitivity {sensitivity}")
        if non_recursive:
            parts.append("--non-recursive")
        if workers and workers != 1:
            parts.append(f"--workers {int(workers)}")
        if visual_reports:
            parts.append("--visual-reports")
        if reports_dir:
            parts.append(f"--reports-dir {quote(reports_dir)}")
    elif subcommand == "scan":
        if thorough:
            parts.append("--thorough")
        if check_visual:
            parts.append("--check-visual")
        if sensitivity != "medium":
            parts.append(f"--sensitivity {sensitivity}")
        if repair:
            parts.append("--repair")
        if backup_dir:
            parts.append(f"--backup-dir {quote(backup_dir)}")
        if move_to:
            parts.append(f"--move-to {quote(move_to)}")
        elif delete:
            parts.append("--delete")
        if formats:
            parts.append(f"--formats {' '.join(quote(f) for f in formats)}")
        if workers and workers != 1:
            parts.append(f"--workers {int(workers)}")
        if resume:
            parts.append(f"--resume {quote(resume)}")
        if output:
            parts.append(f"--output {quote(output)}")
    elif subcommand == "check":
        if check_visual:
            parts.append("--check-visual")
        if sensitivity != "medium":
            parts.append(f"--sensitivity {sensitivity}")
    return _command(parts)


# --- Words on the page ----------------------------------------------------

HEADER_HTML = """
<header class="tp-head">
  <div class="tp-head-main">
    <h1 class="tp-mark">2PAC + RAT Finder</h1>
    <p class="tp-lede">Hide a message or a file inside a picture. Check a picture for hidden
    data, or a folder of pictures for damage.</p>
  </div>
  <p class="tp-memorial">In memory of Jeff Young.<br>All Eyez On Your Images.</p>
</header>
"""

FOOTER_HTML = """
<footer class="tp-foot">
  <span>Made by Richard Young, University of Nevada, Las Vegas</span>
  <span>In memory of Jeff Young</span>
  <a href="https://github.com/ricyoung/2pac" target="_blank" rel="noopener">Source on GitHub</a>
  <a href="https://github.com/ricyoung/2pac/blob/main/LICENSE" target="_blank" rel="noopener">License: OpenRAIL-S, no harmful use</a>
  <a href="https://deepneuro.ai" target="_blank" rel="noopener">DeepNeuro.AI</a>
</footer>
"""

START_INTRO = """
## A photo can carry a message nobody can see

Every colour in a digital photo is stored as a number. Change some of those numbers by one
and the picture looks the same, but the changes can spell out a message. Type one and try it
on the sample photo.
"""

START_2PAC = """
### 2PAC puts data in

Hide text or any file in a photo of your own, four different ways, locked with a password
if you want one.
"""

START_RAT = """
### RAT Finder looks for it

Run twelve forensic tests on an image someone sent you, or check a batch of photos for
damaged files.
"""


def _frame_caption(number, text):
    return f"<p class='frame-cap'><span class='frame-no'>{number}</span>{text}</p>"


COMPARE_INTRO = """
## Same message, every method

Hide one payload with each method, then see what each one changed, how much of it landed in
smooth areas, whether RAT Finder catches it, and whether it survives a JPEG save. Larger
payloads show the differences best.
"""

HOW_HIDING_WORKS = """
## How a photo carries a message

Every pixel is three numbers, for red, green and blue, each from 0 to 255. In binary that is
eight bits per number, and the last bit barely matters to the eye:

```
green = 89   01011001
green = 88   01011000
                    ^ the last bit
```

That bit can hold one bit of your message.

A 1000 × 1000 photo has three million of these numbers. One bit from each is room for about
370 KB, which is a short novel.

## Ways to hide it

| Method | What it does | Room in a 1000 × 1000 photo | Survives a JPEG save | What RAT Finder sees |
|---|---|---|---|---|
| LSB | Overwrites the last bit of each value, in order. Can use up to 4 bits per value. | About 370 KB per bit | No | Measures it and estimates its size |
| LSB matching | Adds or subtracts one instead of overwriting the bit. | About 370 KB | No | Nothing, when a password is set |
| Adaptive | Scores every pixel, then makes the fewest changes it can in the places that hide them best. | About 185 KB | No | Nothing |
| Adaptive JPEG | The same idea inside a JPEG file: ±1 changes to the stored coefficients of the busiest 8 × 8 blocks. The result is a .jpg. | About 60 KB | It is a JPEG; saving it again erases the data | Nothing |
| DCT | Writes to mid-frequency coefficients on the 8 × 8 grid JPEG uses. | About 6 KB | Yes, at quality 95 or so | Identifies it |
| Reversible (command line only) | Shifts part of the histogram; the original image can be restored exactly. | Depends on the image | No | Identifies it |

Adaptive mode is the approach research steganography has used since 2010. The cost of
changing each pixel comes from HILL (Li, Wang, Huang and Li, 2014): low in texture and noise,
high in smooth areas. Syndrome-trellis codes (Filler, Judas and Fridrich, 2011) then find a
set of ±1 changes that carries the message at close to the lowest total cost. The message is
read back as parity checks over the pixels, so the receiver needs only the password.

Adaptive JPEG works on the numbers a JPEG file actually stores: the rounded frequency
coefficients of each 8 × 8 block. Its costs come from J-UNIWARD (Holub, Fridrich and Denemark,
2014), which asks how much a change to one coefficient disturbs the photo's fine detail as
measured by wavelet filters; busy blocks absorb it, flat ones do not. Only brightness is
changed, and the JPEG's quality settings are kept, so the file looks like any other JPEG from
the same camera or app.

## What a password does

With a password, everything is encrypted with AES-256-GCM, including the length, and the key
is derived with Argon2id. There is no marker in the image, so without the password the hidden
bits cannot be told from noise, and a wrong password looks exactly like an empty image.

Without a password, the payload starts with a marker. Anyone who knows 2PAC can find it and
read it, and RAT Finder does exactly that.

Text or any file can be hidden. It is compressed first when that makes it smaller.
"""

HOW_DETECTION_WORKS = """
## How RAT Finder decides

It runs twelve tests, thirteen if you tick the learned detector. Five of them can decide the
verdict on their own; the others only add to the score.

| Test | What it looks for | Role |
|---|---|---|
| Weighted Stego | Predicts each pixel from its neighbours and estimates what fraction of the image carries hidden bits (Fridrich and Goljan 2004; Ker and Böhme 2008) | Decides, and estimates the size |
| Chi-square attack | Overwriting last bits makes neighbouring values equally common. Finds payloads written from the start of the image (Westfeld and Pfitzmann 1999) | Decides |
| Data after end of file | Bytes added after the image's official end marker | Decides |
| Known tool signatures | 2PAC's marker at every bit depth and in scattered order, the chunks reversible hiding leaves in a PNG, and readable text in the lowest bit plane | Decides |
| DCT lattice | Frequency coefficients sitting on the grid 2PAC's DCT mode snaps them to | Decides |
| RS analysis | How pixel groups respond to two kinds of bit flips (Fridrich, Goljan and Du 2001) | Supports |
| Sample pair analysis | Statistics of neighbouring pixel pairs (Dumitrescu, Wu and Wang 2003) | Supports |
| Learned detector (when ticked) | A classifier trained on thousands of photos to recognise the faint ±1 noise of LSB matching and adaptive hiding | Raises the score, never decides |
| Histogram, channel noise, file size, metadata, error level analysis | Older rules of thumb | Context only |

Sensitivity sets how small a payload gets flagged: about 3% of capacity on high, 5% on
medium, 10% on low.

## What it cannot see

The statistical tests measure LSB *replacement*, the most common technique. Data hidden with
LSB matching or adaptive embedding changes values by ±1 in a way those tests are blind to.
Only the learned detector sees it, and only on photos like the ones it learned from: on
1,000 such photos it caught about half of LSB matching at 0.2 bits per pixel, few adaptive
payloads below 0.4, and reacted to about 2 clean photos in 100. It works best on photos that
were a JPEG once. On colour photos that never were, it reacted to every scanned-film photo we
tried and to three in four of a set of high-resolution PNG photos, so it now skips colour
photos that show no trace of the 8×8 grid a JPEG save leaves. That is why it is off
unless you tick it and never decides on its own. JPEG-domain tools
such as F5, J-UNIWARD and 2PAC's own Adaptive JPEG work on data no test here reads. A clean
result is not proof that nothing is there, and a high score is a reason to look closer, not
proof either.

## What is not in here, and why

- **Generative steganography** (Meteor, Discop, minimum entropy coupling, 2021 to 2025)
  hides data in the choices an AI model makes while it generates text or an image, and can
  be provably undetectable. Both sides need the same model, so it cannot hide anything in a
  photo you already have.
- **Deep-learning detectors** (SRNet and the EfficientNet models of the ALASKA2 contest) are
  more accurate than the learned detector here, but need a GPU and far more training photos,
  from many cameras, to be trusted outside the collection they learned from.
- **A detector for JPEG-domain hiding.** It would need its own model, trained on JPEG
  coefficients.
"""

HOW_VALIDATION_WORKS = """
## How file checking works

Separately from steganography, RAT Finder checks whether image files are damaged: broken
headers, downloads that stopped early, grey blocks from a failing disk. In order:

1. Is the format signature valid?
2. Can every pixel be decoded? This catches files that were cut short.
3. Optionally, are there large grey or black blocks of the kind damage leaves?
4. Is the JPEG marker chain or PNG chunk structure sound?
5. Does the image survive being re-encoded? This catches subtle decoder errors.
6. Do `exiftool` and ImageMagick agree, where they are installed?

It reads JPEG, PNG, GIF, TIFF, BMP, WebP, HEIC and ICO. The command-line scanner can also
repair JPEG, PNG and GIF files, and move or delete the ones that cannot be saved.
"""


# --- Look -----------------------------------------------------------------
# A light table and a cyanotype print. Photographs are the subject, so the
# page stays out of their way: cool grey ground, paper-white surfaces,
# Prussian-blue ink. The one loud element is the change map, printed like a
# blueprint. Amber belongs to RAT Finder's warnings and nothing else.

_blue = gr.themes.Color(
    name="cyanotype",
    c50="#EEF5FB", c100="#D9E8F5", c200="#B5D2EB", c300="#86B5DD", c400="#4C8FCB",
    c500="#1E6FB8", c600="#1561A8", c700="#0F4F8C", c800="#0D406F", c900="#0F2B46",
    c950="#0A1B2B",
)
_grey = gr.themes.Color(
    name="lighttable",
    c50="#F6F8F9", c100="#E8EDEF", c200="#D8E0E4", c300="#C3CFD6", c400="#93A6B2",
    c500="#6B8291", c600="#4A6274", c700="#244560", c800="#10273B", c900="#0D2133",
    c950="#0A1B2B",
)

theme = gr.themes.Base(
    primary_hue=_blue,
    secondary_hue=_blue,
    neutral_hue=_grey,
    radius_size=gr.themes.sizes.radius_sm,
    font=[gr.themes.GoogleFont("IBM Plex Sans"), "system-ui", "sans-serif"],
    font_mono=[gr.themes.GoogleFont("IBM Plex Mono"), "ui-monospace", "monospace"],
).set(
    body_background_fill="#E8EDEF",
    body_background_fill_dark="#0A1B2B",
    body_text_color="#0F2B46",
    body_text_color_dark="#E4ECF1",
    body_text_color_subdued="#4A6274",
    body_text_color_subdued_dark="#9DB3C2",
    background_fill_primary="#FBFCFC",
    background_fill_primary_dark="#10273B",
    background_fill_secondary="#F1F4F5",
    background_fill_secondary_dark="#0D2133",
    border_color_primary="#C3CFD6",
    border_color_primary_dark="#244560",
    block_background_fill="#FBFCFC",
    block_background_fill_dark="#10273B",
    block_border_color="#C3CFD6",
    block_border_color_dark="#244560",
    block_border_width="1px",
    block_shadow="none",
    block_label_background_fill="#FBFCFC",
    block_label_background_fill_dark="#10273B",
    block_label_text_color="#4A6274",
    block_label_text_color_dark="#9DB3C2",
    block_title_text_color="#0F2B46",
    block_title_text_color_dark="#E4ECF1",
    block_title_text_weight="600",
    input_background_fill="#FFFFFF",
    input_background_fill_dark="#0D2133",
    input_border_color="#93A6B2",
    input_border_color_dark="#3A5E7C",
    input_border_color_focus="#1561A8",
    input_border_color_focus_dark="#6DB3F2",
    input_shadow="none",
    input_shadow_focus="0 0 0 2px #B5D2EB",
    input_shadow_focus_dark="0 0 0 2px #0D406F",
    button_primary_background_fill="#1561A8",
    button_primary_background_fill_dark="#6DB3F2",
    button_primary_background_fill_hover="#0F4F8C",
    button_primary_background_fill_hover_dark="#93C8F7",
    button_primary_text_color="#FFFFFF",
    button_primary_text_color_dark="#06182A",
    button_primary_border_color="#1561A8",
    button_primary_border_color_dark="#6DB3F2",
    button_secondary_background_fill="#FBFCFC",
    button_secondary_background_fill_dark="#10273B",
    button_secondary_background_fill_hover="#E8EDEF",
    button_secondary_background_fill_hover_dark="#16344D",
    button_secondary_text_color="#0F2B46",
    button_secondary_text_color_dark="#E4ECF1",
    button_secondary_border_color="#0F2B46",
    button_secondary_border_color_dark="#9DB3C2",
    button_border_width="1px",
    button_large_text_weight="600",
    button_medium_text_weight="600",
    color_accent="#1561A8",
    color_accent_soft="#D9E8F5",
    color_accent_soft_dark="#0D406F",
    link_text_color="#1561A8",
    link_text_color_dark="#6DB3F2",
    link_text_color_hover="#0F4F8C",
    link_text_color_hover_dark="#93C8F7",
    link_text_color_visited="#1561A8",
    link_text_color_visited_dark="#6DB3F2",
    slider_color="#1561A8",
    slider_color_dark="#6DB3F2",
    checkbox_background_color_selected="#1561A8",
    checkbox_background_color_selected_dark="#6DB3F2",
    checkbox_border_color_selected="#1561A8",
    checkbox_border_color_selected_dark="#6DB3F2",
    checkbox_label_background_fill="#FBFCFC",
    checkbox_label_background_fill_dark="#10273B",
    checkbox_label_background_fill_selected="#D9E8F5",
    checkbox_label_background_fill_selected_dark="#0D406F",
    checkbox_label_border_width="1px",
    checkbox_label_border_width_dark="1px",
    checkbox_label_border_color="#93A6B2",
    checkbox_label_border_color_dark="#3A5E7C",
    checkbox_label_border_color_selected="#1561A8",
    checkbox_label_border_color_selected_dark="#6DB3F2",
    code_background_fill="#EEF2F4",
    code_background_fill_dark="#0A1B2B",
    table_even_background_fill="#FBFCFC",
    table_even_background_fill_dark="#10273B",
    table_odd_background_fill="#F1F4F5",
    table_odd_background_fill_dark="#0D2133",
    table_border_color="#C3CFD6",
    table_border_color_dark="#244560",
    prose_header_text_weight="600",
)

# The display face, Barlow Condensed (SIL Open Font License, static/fonts/OFL.txt),
# is served by the app itself, so visitors' browsers make no request to a font
# service.
FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'fonts')
gr.set_static_paths(paths=[FONT_DIR])


def _font_faces():
    faces = []
    for weight in (500, 600, 700):
        path = os.path.join(FONT_DIR, f'barlow-condensed-{weight}.woff2')
        faces.append("@font-face { font-family: 'Barlow Condensed'; font-style: normal; "
                     f"font-weight: {weight}; font-display: swap; "
                     f"src: url('gradio_api/file={path}') format('woff2'); }}")
    return '<style>' + ' '.join(faces) + '</style>'


APP_HEAD = _font_faces()

APP_CSS = """
.gradio-container {
  --tp-ink: #0F2B46; --tp-quiet: #4A6274; --tp-rule: #C3CFD6; --tp-paper: #FBFCFC;
  --tp-blue: #1561A8; --tp-amber: #F0A81C;
  --tp-ok: #1F7A4D; --tp-ok-soft: #E3F1EA;
  --tp-warn: #8A5A00; --tp-warn-soft: #FCEFCF;
  --tp-bad: #B3261E; --tp-bad-soft: #F9E3E1;
  --tp-display: 'Barlow Condensed', 'Arial Narrow', 'Helvetica Neue', sans-serif;
  width: 100% !important;
  max-width: 1180px !important;
  margin-inline: auto !important;
}
.dark .gradio-container, .gradio-container.dark {
  --tp-ink: #E4ECF1; --tp-quiet: #9DB3C2; --tp-rule: #244560; --tp-paper: #10273B;
  --tp-blue: #6DB3F2;
  --tp-ok: #6FCF9B; --tp-ok-soft: #123627;
  --tp-warn: #F0A81C; --tp-warn-soft: #3A2C08;
  --tp-bad: #FF8A80; --tp-bad-soft: #401916;
}

/* Header and footer */
.gradio-container .html-container { padding: 0 !important; }
.tp-head { display: flex; justify-content: space-between; align-items: flex-end; gap: 2rem;
  padding: 1.25rem 0 1rem; border-bottom: 3px solid var(--tp-ink); }
.tp-mark { font-family: var(--tp-display); font-weight: 700; font-size: clamp(2.4rem, 7vw, 4rem);
  line-height: 0.95; letter-spacing: -0.01em; margin: 0; color: var(--tp-ink); }
.tp-lede { margin: 0.6rem 0 0; max-width: 46ch; font-size: 1.05rem; line-height: 1.45;
  color: var(--tp-ink); }
.tp-memorial { margin: 0; text-align: right; font-size: 0.875rem; line-height: 1.5;
  color: var(--tp-quiet); font-style: italic; white-space: nowrap; }
.tp-foot { display: flex; flex-wrap: wrap; gap: 0.5rem 1.5rem; padding: 1rem 0 0.5rem;
  border-top: 1px solid var(--tp-rule); font-size: 0.875rem; color: var(--tp-quiet); }
.tp-foot a { color: var(--tp-blue); }
@media (max-width: 640px) {
  .tp-head { flex-direction: column; align-items: flex-start; gap: 0.75rem; }
  .tp-memorial { text-align: left; }
}

/* Type */
.gradio-container .prose h2, .gradio-container .prose h3 {
  font-family: var(--tp-display); font-weight: 600; letter-spacing: 0; color: var(--tp-ink); }
.gradio-container .prose h2 { font-size: 2rem; line-height: 1.1; margin: 0.2em 0 0.4em; }
.gradio-container .prose h3 { font-size: 1.5rem; line-height: 1.15; margin: 0.2em 0 0.3em; }
.gradio-container .prose p, .gradio-container .prose li { max-width: 72ch; line-height: 1.55; }
.gradio-container .prose table p { max-width: none; }
.tp-wide.prose p, .tp-wide .prose p { max-width: none; }

/* Text read out of an image is prose, so long lines wrap instead of
   pushing the page wider than the screen */
.gradio-container .prose pre { white-space: pre-wrap; overflow-wrap: anywhere;
  max-height: 22rem; overflow-y: auto; }
.gradio-container .prose pre code { white-space: inherit; }

/* Tables: rules between rows, no boxes, no words broken mid-way */
.gradio-container .prose table { border: 0 !important; border-collapse: collapse; width: 100%; }
.gradio-container .prose table thead, .gradio-container .prose table tbody,
.gradio-container .prose table tr { border: 0 !important; }
.gradio-container .prose th, .gradio-container .prose td {
  border: 0 !important; border-bottom: 1px solid var(--tp-rule) !important;
  padding: 0.5rem 0.75rem 0.5rem 0;
  text-align: left; vertical-align: top; word-break: normal; overflow-wrap: normal;
  background: transparent; }
.gradio-container .prose th { border-bottom: 2px solid var(--tp-ink) !important; font-weight: 600; }
.gradio-container .prose tr { background: transparent; }

/* The three frames on the first page, laid out like prints on a light table */
.frame-cap { display: flex; align-items: baseline; gap: 0.6rem; margin: 0 0 0.35rem;
  font-weight: 600; color: var(--tp-ink); }
.frame-no { font-family: var(--tp-display); font-weight: 700; font-size: 1.75rem; line-height: 1;
  min-width: 1ch; color: var(--tp-ink); }
.frame-col { gap: 0.25rem !important; }
.frame, .frame > div { border-radius: 2px !important; }
.frame { border-color: var(--tp-ink) !important; }
.frame img { border-radius: 0 !important; }

/* Results */
.verdict { border-left: 6px solid var(--tp-blue); background: var(--tp-paper);
  padding: 0.75rem 1rem 0.85rem; margin: 0 0 0.5rem; }
.verdict-word { font-family: var(--tp-display); font-weight: 700; font-size: 2rem;
  line-height: 1.05; color: var(--tp-ink); }
.verdict-note { margin-top: 0.3rem; color: var(--tp-ink); }
.verdict-ok { border-left-color: var(--tp-ok); background: var(--tp-ok-soft); }
.verdict-warn { border-left-color: var(--tp-amber); background: var(--tp-warn-soft); }
.verdict-bad { border-left-color: var(--tp-bad); background: var(--tp-bad-soft); }
.meter { height: 10px; margin-top: 0.7rem; background: rgba(15, 43, 70, 0.14);
  border-radius: 0; overflow: hidden; }
.dark .meter { background: rgba(228, 236, 241, 0.18); }
.meter-fill { height: 100%; background: var(--tp-ink); }
.verdict-warn .meter-fill { background: var(--tp-amber); }
.verdict-bad .meter-fill { background: var(--tp-bad); }
.verdict-ok .meter-fill { background: var(--tp-ok); }
.meter-note { margin-top: 0.3rem; font-size: 0.875rem; color: var(--tp-quiet); }
.stamp { display: inline-block; padding: 0.1rem 0.5rem; border: 1.5px solid currentColor;
  border-radius: 2px; font-weight: 600; color: var(--tp-blue); }
.stamp-ok { color: var(--tp-ok); }
.stamp-warn { color: var(--tp-warn); }
.stamp-bad { color: var(--tp-bad); }

/* Text boxes show a scrollbar only when the text overflows, in the page's colours */
.gradio-container textarea { overflow-y: auto !important; scrollbar-width: thin;
  scrollbar-color: var(--tp-rule) transparent; }

/* Start: the options column fills the row, the button sits on its bottom edge */
.tp-fill, .tp-fill label { display: flex; flex-direction: column; }
.tp-fill label, .tp-fill .input-container { flex: 1 1 auto; }
.tp-fill .input-container { align-items: stretch; }
.tp-fill textarea { height: auto !important; }
.tp-controls > .form { flex: 1 1 auto !important; }
.tp-controls > .form > .block { height: 100% !important; }
/* The read-back is a line of text, not a full-width panel */
.tp-measure .code_wrap { max-width: 72ch; }

/* Where a result will appear, before there is one */
.tp-empty { border: 1px dashed var(--tp-rule); border-radius: 2px; padding: 1.5rem 1.25rem;
  min-height: 10rem; display: flex; align-items: center; color: var(--tp-quiet); }

/* Tabs: the task names are the navigation, so give them room */
.gradio-container .tab-container button, .gradio-container .tab-nav button {
  font-size: 1rem; font-weight: 600; }

/* Keyboard focus stays visible on every control */
.gradio-container :focus-visible { outline: 2px solid var(--tp-blue); outline-offset: 2px; }

@media (prefers-reduced-motion: reduce) {
  .gradio-container * { transition: none !important; animation: none !important; }
}
"""


# --- Page -----------------------------------------------------------------

_HERO = start_here_demo(DEMO_SECRET, DEMO_PLACEMENTS[0])

with gr.Blocks(title="2PAC + RAT Finder") as demo:
    gr.HTML(HEADER_HTML, padding=False)

    with gr.Tabs(selected="start") as tabs:
        with gr.Tab("Start", id="start"):
            gr.Markdown(START_INTRO)
            with gr.Row(equal_height=True):
                demo_secret = gr.Textbox(label="Your message", lines=3, max_lines=6,
                                         max_length=2000, value=DEMO_SECRET, scale=5,
                                         elem_classes="tp-fill")
                with gr.Column(scale=4, min_width=280, elem_classes="tp-controls"):
                    demo_place = gr.Radio(list(DEMO_PLACEMENTS), value=DEMO_PLACEMENTS[0],
                                          label="Where the changes go")
                    demo_btn = gr.Button("Hide it in the photo", variant="primary")
            with gr.Row():
                with gr.Column(min_width=240, elem_classes="frame-col"):
                    gr.HTML(_frame_caption(1, "Original"), padding=False)
                    demo_orig = gr.Image(value=_HERO[0], label="Original photo", show_label=False,
                                         format="png", interactive=False, buttons=["fullscreen"],
                                         elem_classes="frame")
                with gr.Column(min_width=240, elem_classes="frame-col"):
                    gr.HTML(_frame_caption(2, "With your message inside"), padding=False)
                    demo_stego = gr.Image(value=_HERO[1], label="Photo with the message inside",
                                          show_label=False, format="png", interactive=False,
                                          buttons=["download", "fullscreen"], elem_classes="frame")
                with gr.Column(min_width=240, elem_classes="frame-col"):
                    gr.HTML(_frame_caption(3, "What changed"), padding=False)
                    demo_plate = gr.Image(value=_HERO[2], label="Map of the changed pixels",
                                          show_label=False, format="png", interactive=False,
                                          buttons=["fullscreen"], elem_classes="frame")
            demo_out = gr.Markdown(_HERO[3], elem_classes="tp-measure")
            for trigger, visibility in ((demo_btn.click, "public"), (demo_secret.submit, "private"),
                                        (demo_place.change, "private")):
                trigger(fn=start_here_demo, inputs=[demo_secret, demo_place],
                        outputs=[demo_orig, demo_stego, demo_plate, demo_out],
                        api_name="demo", api_visibility=visibility)

            with gr.Row():
                with gr.Column(min_width=280):
                    gr.Markdown(START_2PAC)
                    go_hide = gr.Button("Hide something of your own")
                with gr.Column(min_width=280):
                    gr.Markdown(START_RAT)
                    go_detect = gr.Button("Check an image for hidden data")

        with gr.Tab("Hide", id="hide"):
            with gr.Row(equal_height=True):
                with gr.Column(scale=5, min_width=320):
                    hide_in = gr.Image(label="Photo to hide it in", type="numpy", height=240,
                                       format="png", sources=["upload", "clipboard"])
                    hide_sample = gr.Button("Use the sample photo", size="sm")
                with gr.Column(scale=6, min_width=320):
                    hide_text = gr.Textbox(label="Text to hide", lines=4, max_lines=8,
                                           placeholder="Type or paste the message")
                    hide_file = gr.File(label="Or a file to hide instead of the text",
                                        type="filepath", height=120)
            with gr.Row():
                with gr.Column(scale=5, min_width=320):
                    hide_pass = gr.Textbox(
                        label="Password", type="password",
                        info="Without one, anyone who knows 2PAC can find and read what you hide.")
                    hide_method = gr.Radio(list(HIDE_TAB_METHODS), value="LSB", label="Method")
                    hide_method_help = gr.Markdown(METHOD_HELP["LSB"])
                    hide_bits = gr.Slider(1, 4, value=1, step=1, label="Bits per channel",
                                          info="More bits hold more and are easier to detect.")
                    hide_scatter = gr.Checkbox(
                        value=False, label="Scatter the bits over the whole image",
                        info="With a password, the order is secret too.")
                    hide_room = gr.Markdown()
                    hide_btn = gr.Button("Hide it", variant="primary")
                with gr.Column(scale=6, min_width=320):
                    with gr.Row():
                        hide_out_img = gr.Image(label=HIDE_RESULT_LABEL,
                                                format="png", interactive=False,
                                                buttons=["download", "fullscreen"],
                                                elem_classes="frame", min_width=200)
                        hide_plate = gr.Image(label="What changed", format="png",
                                              interactive=False, buttons=["fullscreen"],
                                              elem_classes="frame", min_width=200)
                    hide_out_jpeg = gr.File(label="The JPEG that carries your data",
                                            visible=False, interactive=False)
                    hide_out_text = gr.Markdown(HIDE_EMPTY)

            hide_sample.click(fn=sample_clean_image, outputs=[hide_in], api_visibility="private")
            hide_method.change(fn=method_changed, inputs=[hide_method, hide_in, hide_bits],
                               outputs=[hide_method_help, hide_bits, hide_scatter, hide_room],
                               api_visibility="private")
            for trigger in (hide_in.change, hide_bits.release):
                trigger(fn=capacity_note, inputs=[hide_in, hide_method, hide_bits],
                        outputs=[hide_room], api_visibility="private")
            hide_btn.click(fn=hide_for_page,
                           inputs=[hide_method, hide_in, hide_text, hide_pass, hide_bits,
                                   hide_scatter, hide_file],
                           outputs=[hide_out_img, hide_plate, hide_out_text, hide_out_jpeg],
                           api_name="hide")

        with gr.Tab("Compare", id="compare"):
            gr.Markdown(COMPARE_INTRO)
            with gr.Row(equal_height=True):
                cmp_in = gr.Image(label="Photo (leave empty for the sample)", type="numpy",
                                  height=220, format="png", sources=["upload", "clipboard"],
                                  scale=3, min_width=260)
                with gr.Column(scale=4, min_width=280):
                    cmp_text = gr.Textbox(label="Message", lines=3, max_lines=6,
                                          max_length=2000, value=DEMO_SECRET)
                    cmp_amount = gr.Radio(list(COMPARE_AMOUNTS), value=COMPARE_AMOUNTS[2],
                                          label="What to hide")
                    cmp_btn = gr.Button("Compare the methods", variant="primary")
            cmp_plates = []
            with gr.Row():
                for method in HIDE_METHODS:
                    with gr.Column(min_width=160, elem_classes="frame-col"):
                        cmp_plates.append(gr.Image(label=method, format="png", interactive=False,
                                                   buttons=["fullscreen"], elem_classes="frame"))
            cmp_out = gr.Markdown("Press **Compare the methods** to run every method on the "
                                  "same photo.")
            cmp_btn.click(fn=compare_for_page, inputs=[cmp_in, cmp_text, cmp_amount],
                          outputs=[*cmp_plates, cmp_out], api_name="compare")

        with gr.Tab("Extract", id="extract"):
            with gr.Row():
                with gr.Column(scale=5, min_width=320):
                    # gr.File keeps the exact bytes (alpha channel, PNG metadata for RDH)
                    ext_in = gr.File(label="Image with something hidden in it", type="filepath",
                                     file_types=["image"], height=160)
                    ext_sample = gr.Button("Use a sample with a hidden message", size="sm")
                    ext_pass = gr.Textbox(label="Password", type="password",
                                          info="Leave empty if none was used.")
                    ext_method = gr.Radio(
                        [("Find it for me", "Auto"), ("LSB", "LSB"), ("Adaptive", "Adaptive"),
                         ("Adaptive JPEG", "Adaptive JPEG"), ("DCT", "DCT"),
                         ("Reversible", "RDH")],
                        value="Auto", label="Method",
                        info="Find it for me tries every method and setting.")
                    ext_bits = gr.Slider(1, 4, value=1, step=1, label="Bits per channel",
                                         visible=False)
                    ext_scatter = gr.Checkbox(value=False, label="The bits were scattered",
                                              visible=False)
                    ext_btn = gr.Button("Extract", variant="primary")
                with gr.Column(scale=6, min_width=320):
                    ext_out = gr.Markdown(_empty("Whatever is hidden in the image appears here."))
                    ext_file = gr.File(label="Extracted file", interactive=False, visible=False)

            def _lsb_options(method_name):
                show = method_name == "LSB"
                return gr.update(visible=show), gr.update(visible=show)

            def _extract_ui(file_obj, password, bits, method_name, scatter):
                report, path = extract_data(file_obj, password, bits, method_name, scatter)
                return report, gr.update(value=path, visible=path is not None)

            ext_sample.click(fn=sample_lsb_stego_file, outputs=[ext_in], api_visibility="private")
            ext_method.change(fn=_lsb_options, inputs=[ext_method], outputs=[ext_bits, ext_scatter],
                              api_visibility="private")
            ext_btn.click(fn=_extract_ui,
                          inputs=[ext_in, ext_pass, ext_bits, ext_method, ext_scatter],
                          outputs=[ext_out, ext_file], api_name="extract")

        with gr.Tab("Detect", id="detect"):
            with gr.Row():
                with gr.Column(scale=4, min_width=300):
                    # gr.File, not gr.Image: Gradio re-encodes images, which would erase
                    # appended data, metadata and JPEG structure before analysis.
                    det_in = gr.File(label="Image to analyse", type="filepath",
                                     file_types=["image"], height=160)
                    gr.Markdown("The file is analysed byte for byte, exactly as uploaded. "
                                "No image of your own to hand? Try a sample:")
                    with gr.Row():
                        det_clean = gr.Button("Clean photo", size="sm", min_width=90)
                        det_lsb = gr.Button("Hidden message", size="sm", min_width=90)
                        det_tail = gr.Button("Data after the end", size="sm", min_width=90)
                    det_sens = gr.Slider(1, 10, value=5, step=1, label="Sensitivity",
                                         info="Higher flags smaller payloads and raises more false alarms.")
                    det_learned = gr.Checkbox(
                        value=False, label="Also run the learned detector",
                        info="Sees LSB matching and adaptive hiding, but is only reliable on "
                             "photos like the ones it was trained on. Colour photos that never "
                             "were a JPEG are skipped. It never decides alone.")
                    det_btn = gr.Button("Analyse", variant="primary")
                    with gr.Row():
                        det_orig = gr.Image(label="The image", height=200, format="png",
                                            interactive=False, buttons=["fullscreen"],
                                            elem_classes="frame", min_width=140)
                        det_ela = gr.Image(label="Error level map (JPEG only)", height=200,
                                           format="png", interactive=False, visible=False,
                                           buttons=["fullscreen"], elem_classes="frame",
                                           min_width=140)
                with gr.Column(scale=7, min_width=320):
                    det_out = gr.Markdown(_empty("The verdict and the result of each test appear here."),
                                          elem_classes="tp-wide")

            def _detect_ui(file_obj, sensitivity, learned):
                image, ela, report = detect_stego(file_obj, sensitivity, learned)
                return image, gr.update(value=ela, visible=ela is not None), report

            det_clean.click(fn=sample_clean_file, outputs=[det_in], api_visibility="private")
            det_lsb.click(fn=sample_lsb_stego_file, outputs=[det_in], api_visibility="private")
            det_tail.click(fn=sample_appended_data_file, outputs=[det_in], api_visibility="private")
            det_btn.click(fn=_detect_ui, inputs=[det_in, det_sens, det_learned],
                          outputs=[det_orig, det_ela, det_out], api_name="detect")

        with gr.Tab("Check files", id="check"):
            with gr.Row():
                with gr.Column(scale=4, min_width=300):
                    val_in = gr.File(label="Images to check for damage", type="filepath",
                                     file_count="multiple", height=180)
                    gr.Markdown(f"One file gets a full report; up to {MAX_BATCH_FILES} at once "
                                "get a table. Or try a sample:")
                    with gr.Row():
                        val_clean = gr.Button("Intact photo", size="sm", min_width=90)
                        val_cut = gr.Button("Cut-off JPEG", size="sm", min_width=90)
                        val_blocks = gr.Button("Grey blocks", size="sm", min_width=90)
                    val_sens = gr.Slider(1, 10, value=5, step=1, label="Strictness")
                    val_vis = gr.Checkbox(value=True, label="Also look for grey or black blocks",
                                          info="Slower. Finds damage in files that still open.")
                    val_btn = gr.Button("Check", variant="primary")
                with gr.Column(scale=7, min_width=320):
                    val_out = gr.Markdown(_empty("The result for each file appears here."))
                    val_table = gr.Dataframe(headers=["File", "Status", "Problem", "What to do"],
                                             datatype=["str", "str", "str", "str"],
                                             visible=False, wrap=True)

            val_clean.click(fn=lambda: [sample_clean_file()], outputs=[val_in], api_visibility="private")
            val_cut.click(fn=lambda: [sample_truncated_jpeg_file()], outputs=[val_in], api_visibility="private")
            val_blocks.click(fn=lambda: [sample_damaged_file()], outputs=[val_in], api_visibility="private")
            val_btn.click(fn=check_files, inputs=[val_in, val_sens, val_vis],
                          outputs=[val_out, val_table], api_name="check")

        with gr.Tab("Bit layers", id="bits"):
            with gr.Row():
                with gr.Column(scale=4, min_width=300):
                    bit_in = gr.Image(label="Image to take apart", type="numpy", height=260,
                                      format="png", sources=["upload", "clipboard"])
                    with gr.Row():
                        bit_clean = gr.Button("Clean sample", size="sm", min_width=90)
                        bit_stego = gr.Button("Sample with a message", size="sm", min_width=90)
                    bit_channel = gr.Radio(['Red', 'Green', 'Blue'], value='Green', label="Channel")
                    bit_btn = gr.Button("Show the bit layers", variant="primary")
                with gr.Column(scale=7, min_width=320):
                    bit_out = gr.Image(label="Bits 0 to 3 on top, 4 to 7 below", format="png",
                                       interactive=False, buttons=["fullscreen"],
                                       elem_classes="frame")
                    bit_info = gr.Markdown(
                        "Each colour value is eight bits. This splits one channel into eight "
                        "black-and-white images, one per bit, so you can see where hidden data "
                        "would sit.")
            bit_clean.click(fn=sample_clean_image, outputs=[bit_in], api_visibility="private")
            bit_stego.click(fn=sample_lsb_stego_image, outputs=[bit_in], api_visibility="private")
            bit_btn.click(fn=visualize_bit_layers, inputs=[bit_in, bit_channel],
                          outputs=[bit_out, bit_info], api_name="bit_layers")

        with gr.Tab("Commands", id="commands"):
            gr.Markdown(
                "## The same tools on your own machine\n\n"
                "The command-line versions have no size limits and can scan whole folders. "
                "[Get them from GitHub](https://github.com/ricyoung/2pac), fill in what you "
                "want to do, and copy the command.")
            cli_tool = gr.Radio([("2PAC: hide and extract", "2pac"),
                                 ("RAT Finder: detect, scan and check", "rat")],
                                value="2pac", label="Tool")

            with gr.Column(visible=True) as cli_2pac_col:
                stego_sub = gr.Radio(["hide", "extract"], value="hide", label="Action")
                with gr.Row():
                    with gr.Column(min_width=280):
                        stego_image = gr.Textbox(label="Image", placeholder="photo.png")
                        stego_data = gr.Textbox(label="Text to hide", placeholder="secret message")
                        stego_file = gr.Textbox(label="Or a file to hide", placeholder="report.pdf")
                        stego_output = gr.Textbox(label="Where to save the result",
                                                  placeholder="out.png")
                        stego_save = gr.Textbox(label="Where to save what is extracted",
                                                placeholder="recovered.txt", visible=False)
                    with gr.Column(min_width=280):
                        stego_method = gr.Dropdown(
                            [("LSB", "LSB"), ("LSB matching", "LSB matching"),
                             ("Adaptive", "Adaptive"), ("Adaptive JPEG", "Adaptive JPEG"),
                             ("DCT", "DCT"), ("Reversible", "RDH")],
                            value="LSB", label="Method")
                        stego_password = gr.Checkbox(
                            label="Protect it with a password",
                            info="The command asks for the password when it runs, so it "
                                 "never lands in your shell history.")
                        stego_bits = gr.Dropdown([1, 2, 3, 4], value=1,
                                                 label="Bits per channel (LSB)")
                        stego_scatter = gr.Checkbox(label="Scatter the bits (LSB)")
                stego_cmd_out = gr.Code(label="Command", language="shell", interactive=False,
                                        value=_build_stego_cmd("hide", "", "", "", False))
                stego_inputs = [stego_sub, stego_image, stego_data, stego_output, stego_password,
                                stego_method, stego_bits, stego_scatter, stego_file, stego_save]
                for control in stego_inputs:
                    control.change(fn=_build_stego_cmd, inputs=stego_inputs,
                                   outputs=[stego_cmd_out], api_visibility="private")

                def _stego_fields(action):
                    hiding = action == "hide"
                    return (gr.update(visible=hiding), gr.update(visible=hiding),
                            gr.update(visible=hiding), gr.update(visible=not hiding))

                stego_sub.change(fn=_stego_fields, inputs=[stego_sub],
                                 outputs=[stego_data, stego_file, stego_output, stego_save],
                                 api_visibility="private")

            with gr.Column(visible=False) as cli_rat_col:
                rat_sub = gr.Radio(["detect", "scan", "check"], value="detect", label="Action",
                                   info="detect looks for hidden data; scan checks a folder "
                                        "for damaged files; check tests one file.")
                with gr.Row():
                    with gr.Column(min_width=280):
                        rat_path = gr.Textbox(label="File or folder",
                                              placeholder="suspicious.png or ./photos")
                        rat_sens = gr.Dropdown(["low", "medium", "high"], value="medium",
                                               label="Sensitivity")
                        rat_workers = gr.Slider(1, 16, value=1, step=1, label="Parallel workers")
                    with gr.Column(min_width=280):
                        rat_thorough = gr.Checkbox(label="Thorough checks (scan)")
                        rat_visual = gr.Checkbox(label="Look for grey or black blocks (scan, check)")
                        rat_repair = gr.Checkbox(label="Try to repair damaged files (scan)")
                        rat_delete = gr.Checkbox(label="Delete damaged files (scan)")
                with gr.Accordion("More options", open=False):
                    with gr.Row():
                        rat_move = gr.Textbox(label="Move damaged files to (scan)",
                                              placeholder="./quarantine")
                        rat_backup = gr.Textbox(label="Back up before repair to (scan)",
                                                placeholder="./backups")
                    rat_formats = gr.CheckboxGroup(["JPEG", "PNG", "GIF", "TIFF", "BMP", "WEBP"],
                                                   label="Only these formats (scan)")
                    with gr.Row():
                        rat_nonrec = gr.Checkbox(label="Do not look in sub-folders (detect)")
                        rat_reports = gr.Checkbox(label="Save a picture report per image (detect)")
                        rat_reports_dir = gr.Textbox(label="Save reports to (detect)",
                                                     placeholder="./reports")
                    with gr.Row():
                        rat_resume = gr.Textbox(label="Resume a scan by session ID (scan)",
                                                placeholder="abc123")
                        rat_output_file = gr.Textbox(label="Write results to (scan)",
                                                     placeholder="results.txt")
                rat_cmd_out = gr.Code(label="Command", language="shell", interactive=False,
                                      value="python ratfinder.py detect")
                rat_inputs = [rat_sub, rat_path, rat_sens, rat_nonrec, rat_workers,
                              rat_reports, rat_reports_dir, rat_thorough, rat_visual, rat_repair,
                              rat_backup, rat_move, rat_delete, rat_formats, rat_resume,
                              rat_output_file]
                for control in rat_inputs:
                    control.change(fn=_build_ratfinder_cmd, inputs=rat_inputs,
                                   outputs=[rat_cmd_out], api_visibility="private")

            def _toggle_cli(tool):
                return gr.update(visible=tool == "2pac"), gr.update(visible=tool == "rat")

            cli_tool.change(fn=_toggle_cli, inputs=[cli_tool],
                            outputs=[cli_2pac_col, cli_rat_col], api_visibility="private")

        with gr.Tab("How it works", id="how"):
            gr.Markdown(HOW_HIDING_WORKS)
            gr.Markdown(HOW_DETECTION_WORKS)
            gr.Markdown(HOW_VALIDATION_WORKS)

    go_hide.click(fn=lambda: gr.Tabs(selected="hide"), outputs=[tabs], api_visibility="private")
    go_detect.click(fn=lambda: gr.Tabs(selected="detect"), outputs=[tabs],
                    api_visibility="private")

    gr.HTML(FOOTER_HTML, padding=False)


if __name__ == "__main__":
    # max_size bounds the backlog; max_file_size rejects big uploads before
    # they are written to disk.
    demo.queue(max_size=32)
    demo.launch(theme=theme, css=APP_CSS, head=APP_HEAD, ssr_mode=False,
                max_file_size=f"{MAX_FILE_MB}mb")
