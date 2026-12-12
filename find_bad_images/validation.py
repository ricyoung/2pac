import os
import struct
import io
import shutil
import tempfile
import subprocess
import logging
import warnings
from contextlib import contextmanager

import numpy as np
from PIL import Image, ImageFile, ImageSequence, PngImagePlugin

from find_bad_images.config import SUPPORTED_FORMATS, REPAIRABLE_FORMATS
from find_bad_images.security import validate_subprocess_path, safe_join_path, unique_destination

EOI_MISSING_MSG = "Missing EOI marker at end of file"

# HEIC/HEIF needs a plugin; use it when installed so those files are checked
# instead of skipped.
try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass

# ImageMagick failures that come from its own resource policy, not from the
# file. These must never mark an image corrupt.
_IDENTIFY_RESOURCE_ERRORS = ('resource', 'policy', 'limit', 'exceeds', 'memory allocation failed')


def has_decoder(file_path):
    """True if Pillow can open files with this extension."""
    ext = os.path.splitext(file_path)[1].lower()
    return ext in Image.registered_extensions()


@contextmanager
def _truncated_images(allowed):
    """Set ImageFile.LOAD_TRUNCATED_IMAGES for the duration of the block only."""
    previous = ImageFile.LOAD_TRUNCATED_IMAGES
    ImageFile.LOAD_TRUNCATED_IMAGES = allowed
    try:
        yield
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = previous


@contextmanager
def _quiet_bomb_warnings():
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', Image.DecompressionBombWarning)
        yield


def _decode_all_frames(img):
    """Fully decode every frame of an opened image (raises on decode errors)."""
    for frame in ImageSequence.Iterator(img):
        frame.load()


def diagnose_image_issue(file_path):
    """
    Attempts to diagnose what's wrong with the image.
    Returns: (error_type, details)
    """
    try:
        with open(file_path, 'rb') as f:
            header = f.read(16)

        if len(header) == 0:
            return "empty_file", "File is empty (0 bytes)"

        lower = file_path.lower()
        if lower.endswith(SUPPORTED_FORMATS['JPEG']):
            if not header.startswith(b'\xff\xd8\xff'):
                return "invalid_header", "Invalid JPEG header"
        elif lower.endswith(SUPPORTED_FORMATS['PNG']):
            if not header.startswith(b'\x89PNG\r\n\x1a\n'):
                return "invalid_header", "Invalid PNG header"

        with _truncated_images(False), _quiet_bomb_warnings():
            try:
                with Image.open(file_path) as img:
                    img.verify()
            except Image.DecompressionBombError as e:
                return "too_large", f"Image exceeds the decompression-bomb pixel limit: {e}"
            except Exception as e:
                error_str = str(e).lower()
                if "truncated" in error_str:
                    return "truncated", "File is truncated"
                elif "corrupt" in error_str:
                    return "corrupt_data", "Data corruption detected"
                elif "incorrect mode" in error_str or "decoder" in error_str:
                    return "decoder_issue", "Image decoder issue"
                else:
                    return "unknown", f"Unknown issue: {str(e)}"

            try:
                with Image.open(file_path) as img:
                    _decode_all_frames(img)
            except Image.DecompressionBombError as e:
                return "too_large", f"Image exceeds the decompression-bomb pixel limit: {e}"
            except Exception as e:
                if "truncated" in str(e).lower():
                    return "truncated", f"File is truncated ({e})"
                return "data_load_failed", f"Image data couldn't be loaded: {str(e)}"

        if lower.endswith(SUPPORTED_FORMATS['JPEG']):
            ok, msg = check_jpeg_structure(file_path)
            if not ok:
                return "structure_error", msg
        elif lower.endswith(SUPPORTED_FORMATS['PNG']):
            ok, msg = check_png_structure(file_path)
            if not ok:
                return "structure_error", msg

        return "unknown", "No specific issue identified"

    except Exception as e:
        return "access_error", f"Error accessing file: {str(e)}"


def check_jpeg_structure(file_path):
    """
    Walk the JPEG marker structure.
    Returns (is_valid, message). Trailing bytes after EOI are accepted (many
    cameras/phones append data), and reported in the message.
    """
    try:
        with open(file_path, 'rb') as f:
            data = f.read()

        n = len(data)
        if not data.startswith(b'\xFF\xD8'):
            return False, "Invalid JPEG header (missing SOI marker)"

        has_sof = False
        has_sos = False
        eoi_pos = None
        i = 2
        while i < n:
            if data[i] != 0xFF:
                # Entropy-coded data (or junk): jump to the next 0xFF.
                nxt = data.find(b'\xFF', i)
                if nxt == -1:
                    break
                i = nxt
                continue
            # Skip fill bytes
            while i + 1 < n and data[i + 1] == 0xFF:
                i += 1
            if i + 1 >= n:
                break
            m = data[i + 1]
            if m == 0x00 or m == 0x01 or 0xD0 <= m <= 0xD8:
                # Stuffed byte, TEM, RSTn, stray SOI: no length field
                i += 2
                continue
            if m == 0xD9:
                eoi_pos = i
                break
            if i + 4 > n:
                return False, f"Truncated marker {m:02X} at position {i}"
            length = struct.unpack('>H', data[i + 2:i + 4])[0]
            if length < 2:
                return False, f"Invalid segment length for marker {m:02X}"
            if i + 2 + length > n:
                return False, f"Invalid segment length for marker {m:02X}"
            if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                has_sof = True
            elif m == 0xDA:
                has_sos = True
            i += 2 + length

        if not has_sof:
            return False, "No Start of Frame (SOF) marker found"
        if not has_sos:
            return False, "No Start of Scan (SOS) marker found"
        if eoi_pos is None:
            return False, EOI_MISSING_MSG

        trailing = n - (eoi_pos + 2)
        if trailing > 0:
            return True, f"JPEG structure appears valid ({trailing} bytes of trailing data after EOI)"
        return True, "JPEG structure appears valid"
    except Exception as e:
        return False, f"Error during JPEG structure check: {str(e)}"


def check_png_structure(file_path):
    """
    Walk the PNG chunk structure.
    Returns (is_valid, message). Data after IEND is accepted and reported.
    """
    try:
        with open(file_path, 'rb') as f:
            data = f.read()

        png_signature = b'\x89PNG\r\n\x1a\n'
        if not data.startswith(png_signature):
            return False, "Invalid PNG signature"

        n = len(data)
        if n < 8 + 12:
            return False, "PNG file too small to contain valid header"

        pos = 8
        seen_ihdr = False
        seen_iend = False
        while pos < n:
            if pos + 8 > n:
                return False, "Truncated chunk header"

            chunk_len = struct.unpack('>I', data[pos:pos + 4])[0]
            chunk_type = data[pos + 4:pos + 8].decode('ascii', errors='replace')

            if pos + chunk_len + 12 > n:
                return False, f"Truncated {chunk_type} chunk"

            if pos == 8 and chunk_type != 'IHDR':
                return False, "First chunk must be IHDR"

            if chunk_type == 'IHDR':
                if chunk_len != 13:
                    return False, "Invalid IHDR chunk length"
                seen_ihdr = True

            pos += chunk_len + 12
            if chunk_type == 'IEND':
                seen_iend = True
                break

        if not seen_ihdr:
            return False, "Missing required IHDR chunk"
        if not seen_iend:
            return False, "Missing IEND chunk at end of file"

        trailing = n - pos
        if trailing > 0:
            return True, f"PNG structure appears valid ({trailing} bytes of data after IEND)"
        return True, "PNG structure appears valid"
    except Exception as e:
        return False, f"Error during PNG structure check: {str(e)}"


def try_external_tools(file_path):
    """
    Try using external tools to validate the image if they're available.
    Returns (is_valid, message). Arguments are passed as a list (no shell) and
    the path is made absolute so it can never be parsed as an option.
    """
    abs_path = os.path.abspath(file_path)
    try:
        validate_subprocess_path(abs_path)
    except ValueError as e:
        logging.warning(f"Skipping external tool validation due to security check: {e}")
        return True, "External tools check skipped (security)"

    checked = False
    try:
        result = subprocess.run(['exiftool', '-m', '-p', '$Error', abs_path],
                                capture_output=True, text=True, timeout=5)
        checked = True
        if result.returncode == 0 and result.stdout.strip():
            return False, f"Exiftool error: {result.stdout.strip()}"
    except (subprocess.SubprocessError, FileNotFoundError):
        pass

    try:
        # "jpeg:" pins the decoder. Without it ImageMagick picks one from the
        # file's content, so a file with a .jpg name could be handed to a
        # riskier parser (SVG, MVG, PostScript via Ghostscript).
        result = subprocess.run(['identify', '-verbose', 'jpeg:' + abs_path],
                                capture_output=True, text=True, timeout=5)
        checked = True
        if result.returncode != 0:
            stderr = (result.stderr or '').lower()
            if any(word in stderr for word in _IDENTIFY_RESOURCE_ERRORS):
                logging.debug(f"identify hit a resource limit on {abs_path}: {result.stderr.strip()}")
            else:
                return False, "ImageMagick identify failed to read the image"
    except (subprocess.SubprocessError, FileNotFoundError):
        pass

    if checked:
        return True, "Passed external tool validation"
    return True, "External tools check skipped"


def try_full_decode_check(file_path):
    """
    Fully decode every frame of the image in memory (no temp file, no format
    conversion, so CMYK / 16-bit / LA images are handled correctly).
    """
    try:
        with _truncated_images(False), _quiet_bomb_warnings():
            with Image.open(file_path) as img:
                _decode_all_frames(img)
        return True, "Full decode test passed"
    except Exception as e:
        return False, f"Full decode test failed: {str(e)}"


def _has_alpha(img):
    return img.mode in ('RGBA', 'LA', 'PA', 'RGBa', 'La') or 'transparency' in img.info


def check_visual_corruption(file_path, block_threshold=0.20, uniform_threshold=10, strict_mode=False):
    """
    Analyze image content to detect visual corruption like large uniform areas.

    Transparent pixels are composited over white before analysis, so
    transparent backgrounds are not mistaken for black/gray corruption.

    Returns:
        (is_visually_corrupt, details)
    """
    try:
        with _quiet_bomb_warnings(), Image.open(file_path) as img:
            width, height = img.size
            sample_step = max(1, min(width, height) // 150)

            if _has_alpha(img):
                rgba = np.asarray(img.convert('RGBA'))[::sample_step, ::sample_step]
                alpha = rgba[..., 3:4].astype(np.float32) / 255.0
                rgb = rgba[..., :3].astype(np.float32) * alpha + 255.0 * (1.0 - alpha)
                pixels = np.rint(rgb).astype(np.int32).reshape(-1, 3)
            else:
                rgb = np.asarray(img.convert('RGB'))[::sample_step, ::sample_step]
                pixels = rgb.astype(np.int32).reshape(-1, 3)

        total_samples = pixels.shape[0]
        if total_samples == 0:
            return False, "Image has no pixels to analyse"

        rounded = pixels // uniform_threshold * uniform_threshold
        colors, counts = np.unique(rounded, axis=0, return_counts=True)
        top = int(counts.argmax())
        most_common_percentage = counts[top] / total_samples
        color_value = tuple(int(c) for c in colors[top])

        if most_common_percentage > block_threshold:
            # Check every large uniform region, not just the most common
            # colour: a gray/black damage band is often not the dominant one.
            for idx in np.flatnonzero(counts / total_samples > block_threshold):
                value = tuple(int(c) for c in colors[idx])
                is_dark = sum(value) < 3 * uniform_threshold
                is_gray = (abs(value[0] - value[1]) < uniform_threshold and
                           abs(value[1] - value[2]) < uniform_threshold and
                           abs(value[0] - value[2]) < uniform_threshold)
                is_mid_gray = is_gray and 30 < sum(value) / 3 < 220
                if is_dark or is_mid_gray:
                    affected_pct = counts[idx] / total_samples * 100
                    return True, f"Visual corruption detected: {affected_pct:.1f}% of image is uniform {value}"
            return False, (f"Large uniform area ({most_common_percentage * 100:.1f}% {color_value}) "
                           "but likely not corruption")

        if strict_mode:
            if len(colors) > total_samples * 0.85 and total_samples > 200:
                return True, f"Excessive color fragmentation detected ({len(colors)} colors in {total_samples} samples)"

            if total_samples > 500 and len(counts) > 5:
                sorted_counts = np.sort(counts)[::-1]
                top5_ratio = sorted_counts[:5].sum() / sorted_counts.sum()
                if top5_ratio < 0.2 and most_common_percentage < 0.1:
                    return True, "Unusual color distribution (possible noise/corruption)"

        return False, "No visual corruption detected"

    except Exception as e:
        return False, f"Error during visual analysis: {str(e)}"


def _visual_params(visual_strictness):
    if visual_strictness == 'low':
        return 0.3, 5
    if visual_strictness == 'high':
        return 0.15, 15
    return 0.20, 10


def validate_image(file_path, thorough=True, sensitivity='medium', ignore_eof=False,
                   check_visual=False, visual_strictness='medium'):
    """
    Validate an image and classify it.

    Returns:
        (status, message) where status is one of:
          'valid'    - passed every check that was run
          'corrupt'  - the file does not decode or its structure is broken
          'suspect'  - decodes fine but the --check-visual heuristic flagged
                       it; this can be a false positive, so it is never deleted
          'skipped'  - not checked (over the pixel limit, no decoder for the
                       format, or the file could not be read); never act on it
    """
    if not has_decoder(file_path):
        ext = os.path.splitext(file_path)[1].lower() or 'this file type'
        hint = " (pip install pillow-heif)" if ext in ('.heic', '.heif') else ""
        return 'skipped', f"No decoder installed for {ext}{hint}; not checked"
    try:
        # ignore_eof: "truncated but viewable" files are accepted, so allow
        # Pillow's truncated loading for this check only.
        with _truncated_images(ignore_eof), _quiet_bomb_warnings():
            with Image.open(file_path) as img:
                img.verify()
            with Image.open(file_path) as img:
                _decode_all_frames(img)
    except Image.DecompressionBombError as e:
        return 'skipped', f"Exceeds pixel limit: {e}"
    except MemoryError:
        return 'skipped', "Ran out of memory while decoding; not checked"
    except OSError as e:
        # Decoder errors from Pillow carry no errno; OS-level failures
        # (permissions, I/O errors, missing file) do, and say nothing about
        # the file's content.
        if e.errno is not None:
            return 'skipped', f"Could not read file: {e}"
        return 'corrupt', f"Decode failed: {e}"
    except Exception as e:
        return 'corrupt', f"Decode failed: {e}"

    if check_visual:
        block_threshold, uniform_threshold = _visual_params(visual_strictness)
        is_visually_corrupt, msg = check_visual_corruption(
            file_path,
            block_threshold=block_threshold,
            uniform_threshold=uniform_threshold,
            strict_mode=(visual_strictness == 'high'),
        )
        if is_visually_corrupt:
            return 'suspect', msg

    if not thorough or sensitivity == 'low':
        return 'valid', "Passed basic validation"

    lower = file_path.lower()
    if lower.endswith(SUPPORTED_FORMATS['JPEG']):
        is_valid, msg = check_jpeg_structure(file_path)
        if not is_valid:
            if ignore_eof and msg == EOI_MISSING_MSG:
                logging.debug(f"Ignoring missing EOI marker for {file_path} as requested")
            else:
                return 'corrupt', f"JPEG structure invalid: {msg}"
        elif msg != "JPEG structure appears valid":
            logging.debug(f"{file_path}: {msg}")

        is_valid, msg = try_external_tools(file_path)
        if not is_valid:
            return 'corrupt', f"External tool validation failed: {msg}"

    elif lower.endswith(SUPPORTED_FORMATS['PNG']):
        is_valid, msg = check_png_structure(file_path)
        if not is_valid:
            return 'corrupt', f"PNG structure invalid: {msg}"

    return 'valid', "Passed thorough validation"


def is_valid_image(file_path, thorough=True, sensitivity='medium', ignore_eof=False, check_visual=False, visual_strictness='medium'):
    """
    Validate image file integrity using multiple methods.

    Returns:
        True if valid, False otherwise (including images skipped for exceeding
        the pixel limit; use validate_image() to tell those apart).
    """
    status, msg = validate_image(file_path, thorough=thorough, sensitivity=sensitivity,
                                 ignore_eof=ignore_eof, check_visual=check_visual,
                                 visual_strictness=visual_strictness)
    if status != 'valid':
        logging.debug(f"Invalid image {file_path} ({status}): {msg}")
    return status == 'valid'


# --------------------------------------------------------------------------- repair

def _backup_file(file_path, backup_dir, scan_root=None):
    """Copy file_path into backup_dir, mirroring its path relative to scan_root.

    Never overwrites an existing backup. Returns the backup path; raises on failure.
    """
    abs_file = os.path.abspath(file_path)
    rel = None
    if scan_root:
        rel = os.path.relpath(abs_file, os.path.abspath(scan_root))
        if rel == os.pardir or rel.startswith(os.pardir + os.sep):
            rel = None
    if rel is None:
        rel = os.path.splitdrive(abs_file)[1].lstrip('/\\')

    dest = unique_destination(safe_join_path(backup_dir, rel + ".bak"))
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.copy2(file_path, dest)
    return dest


def _reencode(file_path):
    """Decode and re-encode the image, preserving metadata.

    Returns (bytes, format, width, height, partial). ``partial`` is True when
    the original could only be decoded with LOAD_TRUNCATED_IMAGES (missing
    data was filled in by Pillow).
    """
    partial = False
    with _truncated_images(False), _quiet_bomb_warnings():
        try:
            with Image.open(file_path) as img:
                _decode_all_frames(img)
        except Image.DecompressionBombError:
            raise
        except Exception:
            partial = True

    with _truncated_images(partial), _quiet_bomb_warnings():
        with Image.open(file_path) as img:
            fmt = img.format
            if fmt not in REPAIRABLE_FORMATS:
                raise ValueError(f"Format {fmt} not supported for repair")
            width, height = img.size
            meta = {}
            if img.info.get('exif'):
                meta['exif'] = img.info['exif']
            if img.info.get('icc_profile'):
                meta['icc_profile'] = img.info['icc_profile']

            buf = io.BytesIO()
            if fmt == 'JPEG':
                img.load()
                if img.info.get('progressive'):
                    meta['progressive'] = True
                try:
                    img.save(buf, format='JPEG', quality='keep', subsampling='keep', **meta)
                except Exception as e:
                    logging.debug(f"quality='keep' not possible for {file_path} ({e}); using 95")
                    buf = io.BytesIO()
                    img.save(buf, format='JPEG', quality=95, **meta)
            elif fmt == 'PNG':
                img.load()
                text = getattr(img, 'text', None) or {}
                if text:
                    pnginfo = PngImagePlugin.PngInfo()
                    for key, value in text.items():
                        pnginfo.add_text(key, str(value))
                    meta['pnginfo'] = pnginfo
                if 'transparency' in img.info:
                    meta['transparency'] = img.info['transparency']
                img.save(buf, format='PNG', **meta)
            else:  # GIF: keep every decodable frame
                frames, durations = [], []
                for frame in ImageSequence.Iterator(img):
                    try:
                        frame.load()
                    except Exception:
                        partial = True
                        break
                    frames.append(frame.copy())
                    durations.append(frame.info.get('duration', 100))
                if not frames:
                    raise ValueError("No decodable frames")
                save_kwargs = {'loop': img.info.get('loop', 0)}
                if len(frames) > 1:
                    save_kwargs.update(save_all=True, append_images=frames[1:], duration=durations)
                elif 'duration' in img.info:
                    save_kwargs['duration'] = durations[0]
                frames[0].save(buf, format='GIF', **save_kwargs)

    return buf.getvalue(), fmt, width, height, partial


def repair_image(file_path, backup_dir=None, scan_root=None, dry_run=False, validate_kwargs=None):
    """
    Attempt to repair a corrupt image safely.

    - symlinks are never repaired (writing would modify the link target)
    - if backup_dir is given and the backup fails, the original is untouched
    - the new data is written to a temp file, validated, then os.replace()d
    - dry_run performs no writes at all

    Returns: (status, message, width, height) with status one of
    'repaired', 'recovered_partial', 'repair_failed', 'would_repair'.
    """
    file_ext = os.path.splitext(file_path)[1].lower()
    if not any(file_ext in SUPPORTED_FORMATS[fmt] for fmt in REPAIRABLE_FORMATS):
        return 'repair_failed', f"Format not supported for repair ({file_ext})", None, None

    if os.path.islink(file_path):
        return 'repair_failed', "Not repaired: file is a symbolic link", None, None

    if dry_run:
        return 'would_repair', "Dry run: repair not attempted", None, None

    issue_type, details = diagnose_image_issue(file_path)
    logging.debug(f"Diagnosis for {file_path}: {issue_type} - {details}")

    try:
        data, fmt, width, height, partial = _reencode(file_path)
    except Exception as e:
        logging.debug(f"Repair attempt failed for {file_path}: {e}")
        return 'repair_failed', f"Repair failed: {e}", None, None

    if backup_dir:
        try:
            backup_path = _backup_file(file_path, backup_dir, scan_root)
            logging.debug(f"Created backup at {backup_path}")
        except Exception as e:
            return 'repair_failed', f"Backup failed ({e}); original left untouched", None, None

    abs_path = os.path.abspath(file_path)
    fd, tmp_path = tempfile.mkstemp(prefix='.2pac-repair-', suffix=file_ext,
                                    dir=os.path.dirname(abs_path))
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        shutil.copymode(abs_path, tmp_path)

        kwargs = {'thorough': True}
        kwargs.update(validate_kwargs or {})
        kwargs['ignore_eof'] = False
        status, msg = validate_image(tmp_path, **kwargs)
        if status != 'valid':
            os.unlink(tmp_path)
            return 'repair_failed', f"Re-encoded {issue_type} image still invalid ({msg}); original left untouched", None, None

        os.replace(tmp_path, abs_path)
    except Exception as e:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        return 'repair_failed', f"Repair error: {e}", None, None

    if partial:
        return ('recovered_partial',
                f"Recovered (partial) {issue_type} issue: missing image data was filled in, "
                f"original content is not fully restored", width, height)
    return 'repaired', f"Repaired {issue_type} issue", width, height


def attempt_repair(file_path, backup_dir=None, scan_root=None, dry_run=False):
    """
    Backwards-compatible wrapper around repair_image().
    Returns: (success, message, fixed_width, fixed_height)
    """
    status, msg, width, height = repair_image(file_path, backup_dir=backup_dir,
                                              scan_root=scan_root, dry_run=dry_run)
    return status in ('repaired', 'recovered_partial'), msg, width, height
