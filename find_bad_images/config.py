import os

try:
    from find_bad_images.quotes import QUOTES
except ImportError:
    QUOTES = ["All Eyez On Your Images."]

# NOTE: ImageFile.LOAD_TRUNCATED_IMAGES is deliberately *not* set here.
# Setting it globally makes Pillow silently accept truncated files, which
# defeats corruption detection. Repair enables it locally (see validation.py).

SUPPORTED_FORMATS = {
    'JPEG': ('.jpg', '.jpeg', '.jpe', '.jif', '.jfif', '.jfi'),
    'PNG': ('.png',),
    'GIF': ('.gif',),
    'TIFF': ('.tiff', '.tif'),
    'BMP': ('.bmp', '.dib'),
    'WEBP': ('.webp',),
    'ICO': ('.ico',),
    'HEIC': ('.heic',),
}

DEFAULT_FORMATS = list(SUPPORTED_FORMATS.keys())

REPAIRABLE_FORMATS = ['JPEG', 'PNG', 'GIF']

DEFAULT_PROGRESS_DIR = os.path.expanduser("~/.bad_image_finder/progress")

VERSION = "1.5.1"

# Files larger than this are skipped (never deleted) when --security-checks is on.
MAX_FILE_SIZE = 100 * 1024 * 1024

# Images with more pixels than this are skipped (never deleted). The default
# matches Pillow's own DecompressionBombError threshold (~179 MP).
MAX_IMAGE_PIXELS = 178_956_970

# Session IDs are the first 16 hex chars of a SHA-256 digest.
SESSION_ID_PATTERN = r'^[0-9a-f]{16}$'
