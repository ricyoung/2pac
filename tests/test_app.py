"""Tests for the web app's input limits and output escaping."""

import os
import sys

import numpy as np
import pytest
from PIL import Image

pytest.importorskip('gradio')

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

_PILLOW_LIMIT = Image.MAX_IMAGE_PIXELS
import app  # noqa: E402  (lowers Pillow's global pixel limit for the app process)
_APP_LIMIT = Image.MAX_IMAGE_PIXELS
Image.MAX_IMAGE_PIXELS = _PILLOW_LIMIT   # do not leak into other test modules


@pytest.fixture(autouse=True)
def app_pixel_limit(monkeypatch):
    monkeypatch.setattr(Image, 'MAX_IMAGE_PIXELS', _APP_LIMIT)


@pytest.fixture
def small_png(tmp_path):
    path = str(tmp_path / 'small.png')
    rng = np.random.default_rng(0)
    Image.fromarray(rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)).save(path)
    return path


@pytest.fixture
def oversized_png(tmp_path, monkeypatch):
    """Tiny on disk, over the pixel limit once decoded."""
    monkeypatch.setattr(app, 'MAX_PIXELS', 10_000)
    monkeypatch.setattr(Image, 'MAX_IMAGE_PIXELS', 5_000)
    path = str(tmp_path / 'flat.png')
    Image.new('RGB', (200, 200), (7, 7, 7)).save(path)
    return path


class TestUploadLimits:
    def test_small_image_passes(self, small_png):
        assert app._upload_problem(small_png) is None

    def test_every_file_handler_refuses_oversized_image(self, oversized_png):
        assert 'TOO LARGE' in app._upload_problem(oversized_png)
        assert 'TOO LARGE' in app.extract_data(oversized_png, 'pw', 1, 'LSB', True)
        assert 'TOO LARGE' in app.extract_data(oversized_png, '', 1, 'DCT')
        assert 'TOO LARGE' in app.detect_stego(oversized_png, 5)[2]
        assert 'TOO LARGE' in app.validate_image(oversized_png, 5, True)
        rows, _ = app.batch_validate([oversized_png], 5, False)
        assert rows[0][1] == 'Skipped'

    def test_array_handlers_refuse_oversized_image(self, monkeypatch):
        monkeypatch.setattr(app, 'MAX_PIXELS', 10_000)
        big = np.zeros((200, 200, 3), dtype=np.uint8)
        assert 'TOO LARGE' in app.hide_lsb(big, 'x', '', 1)[2]
        assert 'TOO LARGE' in app.hide_dct(big, 'x', '')[2]
        assert 'TOO LARGE' in app.visualize_bit_layers(big, 'Green')[1]

    def test_file_size_limit(self, small_png, monkeypatch):
        monkeypatch.setattr(app, 'MAX_FILE_MB', 0)
        assert 'TOO LARGE' in app._upload_problem(small_png)

    def test_batch_file_count_limit(self, small_png):
        rows, summary = app.batch_validate([small_png] * (app.MAX_BATCH_FILES + 1), 5, False)
        assert rows == [] and 'Too many files' in summary

    def test_bit_planes_are_downsampled(self):
        grid, info = app.visualize_bit_layers(np.zeros((2000, 3000, 3), dtype=np.uint8), 'Green')
        assert grid.shape[0] * grid.shape[1] <= 8 * 1_100_000
        assert 'showing every' in info


class TestOutputEscaping:
    HOSTILE = 'hi\n```\n![x](https://attacker.example/beacon.png) [Click](https://attacker.example)\n````text'

    def test_fence_is_longer_than_any_backtick_run(self):
        block = app._fenced(self.HOSTILE)
        fence = block.split('text\n', 1)[0]
        assert set(fence) == {'`'} and len(fence) == 5
        assert block.endswith('\n' + fence)
        # nothing inside can close it
        assert fence not in block[len(fence):-len(fence)]

    def test_extracted_payload_cannot_escape_code_block(self, small_png, tmp_path):
        out = str(tmp_path / 'hostile.png')
        assert app.lsb.embed_data(small_png, self.HOSTILE, out)[0]
        result = app.extract_data(out, '', 1, 'LSB')
        assert 'EXTRACTED' in result
        assert result.rstrip().endswith('`' * 5)

    def test_forged_plain_payload_not_shown_as_protected(self, small_png, tmp_path):
        out = str(tmp_path / 'forged.png')
        assert app.lsb.embed_data(small_png, 'forged', out)[0]
        result = app.extract_data(out, 'shared-secret', 1, 'LSB')
        assert 'NOT EXTRACTED' in result and 'NOT encrypted' in result


def test_sample_dir_is_private():
    assert os.stat(app.SAMPLE_DIR).st_mode & 0o077 == 0
