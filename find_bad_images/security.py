import os
import hashlib
import itertools
import logging
import warnings
from contextlib import contextmanager

from PIL import Image, UnidentifiedImageError
import humanize

from find_bad_images.config import SUPPORTED_FORMATS, MAX_FILE_SIZE, MAX_IMAGE_PIXELS


class SecurityLimitExceeded(ValueError):
    """A file exceeds a configured size/pixel limit.

    Such files are *skipped*: they are not known to be corrupt, so they must
    never be deleted, moved or repaired.
    """


@contextmanager
def pillow_pixel_limit(max_pixels=MAX_IMAGE_PIXELS):
    """Temporarily align Pillow's decompression-bomb limit with ``max_pixels``.

    Pillow warns above ``Image.MAX_IMAGE_PIXELS`` and raises above twice that;
    callers check ``width * height > max_pixels`` themselves, so the warning
    is silenced here.
    """
    previous = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = max_pixels
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', Image.DecompressionBombWarning)
            yield
    finally:
        Image.MAX_IMAGE_PIXELS = previous


def check_pixel_limit(file_path, max_pixels=MAX_IMAGE_PIXELS):
    """Raise SecurityLimitExceeded if the image header declares too many pixels.

    Errors other than the limit (unreadable/corrupt files) are ignored here and
    left for validation to classify.
    """
    try:
        with pillow_pixel_limit(max_pixels):
            with Image.open(file_path) as img:
                width, height = img.size
    except Image.DecompressionBombError as e:
        raise SecurityLimitExceeded(f"Image exceeds pixel limit: {e}") from e
    except Exception:
        return None
    if width * height > max_pixels:
        raise SecurityLimitExceeded(
            f"Image dimensions too large ({width}x{height} = {width * height:,} pixels, "
            f"max {max_pixels:,}); skipped")
    return width, height


def validate_subprocess_path(file_path):
    """
    Validate file path before passing to subprocess.

    Callers pass ``os.path.abspath(path)`` so the argument can never be parsed
    as an option (leading '-'); arguments are passed as a list (no shell).

    Raises:
        ValueError: If path is relative, missing, or contains dangerous characters
    """
    if '\x00' in file_path:
        raise ValueError("Null byte detected in path")

    if not os.path.isabs(file_path):
        raise ValueError(f"Path must be absolute: {file_path}")

    if not os.path.exists(file_path):
        raise ValueError(f"File does not exist: {file_path}")

    dangerous_chars = ['`', '$', '&', '|', ';', '>', '<', '\n', '\r', '(', ')']
    for char in dangerous_chars:
        if char in file_path:
            raise ValueError(f"Dangerous character '{char}' found in path: {file_path}")

    return True


def validate_file_security(file_path, check_size=True, check_dimensions=True,
                           max_file_size=None, max_pixels=None):
    """
    Perform security validation on a file before processing.

    Returns:
        (is_safe, warnings) - tuple of boolean and list of warning messages

    Raises:
        SecurityLimitExceeded: file is over the size/pixel limits (skip it)
        ValueError: file cannot be identified/read as an image
    """
    max_file_size = MAX_FILE_SIZE if max_file_size is None else max_file_size
    max_pixels = MAX_IMAGE_PIXELS if max_pixels is None else max_pixels
    warnings_list = []

    if not os.path.exists(file_path):
        raise ValueError(f"File does not exist: {file_path}")

    if check_size:
        file_size = os.path.getsize(file_path)
        if file_size > max_file_size:
            raise SecurityLimitExceeded(
                f"File too large ({file_size} bytes, max {max_file_size}); skipped")

        if file_size > 10 * 1024 * 1024:
            warnings_list.append(f"Large file size: {humanize.naturalsize(file_size)}")

    if check_dimensions:
        try:
            with pillow_pixel_limit(max_pixels):
                with Image.open(file_path) as img:
                    width, height = img.size
                    actual_format = img.format
        except Image.DecompressionBombError as e:
            raise SecurityLimitExceeded(f"Image exceeds pixel limit: {e}") from e
        except UnidentifiedImageError:
            raise ValueError("Cannot identify image format - file may be corrupted or malicious")
        except Exception as e:
            raise ValueError(f"Error validating image: {str(e)}")

        total_pixels = width * height
        if total_pixels > max_pixels:
            raise SecurityLimitExceeded(
                f"Image dimensions too large ({width}x{height} = {total_pixels:,} pixels, "
                f"max {max_pixels:,}); skipped")

        if total_pixels > 10000 * 10000:
            warnings_list.append(f"Large image dimensions: {width}x{height}")

        expected_formats = [fmt for fmt, extensions in SUPPORTED_FORMATS.items()
                            if file_path.lower().endswith(extensions)]
        if actual_format and expected_formats and actual_format not in expected_formats:
            warnings_list.append(f"Format mismatch: file has '{file_path.split('.')[-1]}' extension "
                                 f"but is actually '{actual_format}' format")

    return True, warnings_list


def calculate_file_hash(file_path, algorithm='sha256'):
    """Calculate cryptographic hash of a file."""
    hash_obj = hashlib.new(algorithm)

    with open(file_path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            hash_obj.update(chunk)

    return hash_obj.hexdigest()


def safe_join_path(base_dir, user_path):
    """
    Safely join paths and prevent path traversal attacks.

    Raises:
        ValueError: If path traversal is detected
    """
    base_dir = os.path.abspath(base_dir)

    full_path = os.path.abspath(os.path.normpath(os.path.join(base_dir, user_path)))

    if not full_path.startswith(base_dir + os.sep) and full_path != base_dir:
        raise ValueError(f"Path traversal detected: '{user_path}' resolves outside base directory")

    return full_path


def unique_destination(path):
    """Return ``path`` if nothing exists there, else ``name_1.ext``, ``name_2.ext``, ..."""
    if not os.path.lexists(path):
        return path
    base, ext = os.path.splitext(path)
    for i in itertools.count(1):
        candidate = f"{base}_{i}{ext}"
        if not os.path.lexists(candidate):
            logging.debug(f"Destination {path} exists; using {candidate}")
            return candidate
