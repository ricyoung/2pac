"""Unit tests for DCT (QIM) steganography engine."""

import os
import tempfile
import pytest
from PIL import Image
import numpy as np

from dct_steg import DctStegEmbedder, _dct2d, _idct2d


@pytest.fixture
def embedder():
    return DctStegEmbedder(quality=95)


@pytest.fixture
def temp_png_path():
    arr = np.random.randint(0, 256, (256, 256, 3), dtype=np.uint8)
    img = Image.fromarray(arr, 'RGB')
    with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as f:
        img.save(f.name, 'PNG')
        path = f.name
    yield path
    if os.path.exists(path):
        os.unlink(path)


@pytest.fixture
def temp_output_path():
    with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as f:
        path = f.name
    yield path
    if os.path.exists(path):
        os.unlink(path)


class TestDCTTransforms:
    def test_dct_idct_roundtrip(self):
        block = np.random.randn(8, 8).astype(np.float32)
        dct = _dct2d(block)
        restored = _idct2d(dct)
        assert np.allclose(block, restored, atol=1e-5)

    def test_dct_energy_compaction(self):
        block = np.ones((8, 8), dtype=np.float32) * 128
        dct = _dct2d(block)
        assert abs(dct[0, 0]) > 1000
        assert all(abs(dct[0, c]) < 0.01 for c in range(1, 8))


class TestCapacity:
    def test_capacity_positive(self, embedder, temp_png_path):
        img = Image.open(temp_png_path)
        cap = embedder.calculate_capacity(img)
        assert cap > 0

    def test_small_image_no_capacity(self, embedder):
        img = Image.new('RGB', (4, 4))
        assert embedder.calculate_capacity(img) == 0

    def test_bigger_image_more_capacity(self, embedder):
        small = Image.new('RGB', (16, 16))
        large = Image.new('RGB', (128, 128))
        assert embedder.calculate_capacity(large) > embedder.calculate_capacity(small)


class TestEmbedExtract:
    def test_basic_roundtrip(self, embedder, temp_png_path, temp_output_path):
        message = "Hello DCT Stego!"
        success, msg, stats = embedder.embed_data(
            temp_png_path, message, temp_output_path
        )
        assert success, f"Embed failed: {msg}"
        assert stats['data_size'] == len(message.encode('utf-8'))

        success2, msg2, extracted = embedder.extract_data(temp_output_path)
        assert success2, f"Extract failed: {msg2}"
        assert extracted == message

    def test_roundtrip_with_password(self, embedder, temp_png_path, temp_output_path):
        message = "Encrypted DCT secret"
        password = "dct-pass-123"
        success, _, stats = embedder.embed_data(
            temp_png_path, message, temp_output_path, password=password
        )
        assert success
        assert stats['encrypted']

        success2, _, extracted = embedder.extract_data(
            temp_output_path, password=password
        )
        assert success2
        assert extracted == message

    def test_wrong_password_rejected(self, embedder, temp_png_path, temp_output_path):
        message = "Secret DCT data"
        embedder.embed_data(temp_png_path, message, temp_output_path, password="correct")
        success, msg, extracted = embedder.extract_data(temp_output_path, password="wrong")
        assert not success
        assert "password" in msg.lower()

    def test_no_data_in_clean_image(self, embedder, temp_png_path):
        success, msg, extracted = embedder.extract_data(temp_png_path)
        assert not success
        assert "no hidden data" in msg.lower()

    def test_missing_password_for_encrypted(self, embedder, temp_png_path, temp_output_path):
        embedder.embed_data(temp_png_path, "secret", temp_output_path, password="key")
        success, msg, _ = embedder.extract_data(temp_output_path)
        # A protected payload has no marker: without the password it is invisible
        assert not success
        assert "no hidden data" in msg.lower() and "password" in msg.lower()

    def test_output_is_valid_png(self, embedder, temp_png_path, temp_output_path):
        embedder.embed_data(temp_png_path, "test", temp_output_path)
        img = Image.open(temp_output_path)
        assert img.format == 'PNG'

    def test_empty_message(self, embedder, temp_png_path, temp_output_path):
        success, _, _ = embedder.embed_data(temp_png_path, "", temp_output_path)
        assert success
        success2, _, extracted = embedder.extract_data(temp_output_path)
        assert success2
        assert extracted == ""

    def test_unicode_text(self, embedder, temp_png_path, temp_output_path):
        message = "日本語 Test ™ DCT"
        success, _, _ = embedder.embed_data(temp_png_path, message, temp_output_path)
        assert success
        success2, _, extracted = embedder.extract_data(temp_output_path)
        assert success2
        assert extracted == message

    def test_larger_message(self, embedder, temp_png_path, temp_output_path):
        message = "DCT steganography is more resilient! " * 9
        success, _, _ = embedder.embed_data(temp_png_path, message, temp_output_path)
        assert success
        success2, _, extracted = embedder.extract_data(temp_output_path)
        assert success2
        assert extracted == message

    def test_long_message(self, embedder, temp_png_path, temp_output_path):
        message = "The quick brown fox jumps over the lazy dog. " * 8
        success, _, _ = embedder.embed_data(temp_png_path, message, temp_output_path)
        assert success
        success2, _, extracted = embedder.extract_data(temp_output_path)
        assert success2
        assert extracted == message


def _photo_like(h=256, w=256, seed=0):
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w]
    base = np.stack([80 + 0.3 * xx, 60 + 0.4 * yy, 120 + 0.1 * (xx + yy)], -1)
    return np.clip(base + rng.normal(0, 3, base.shape), 0, 255).astype(np.uint8)


class TestRobustness:
    def test_full_capacity_roundtrip(self, embedder, temp_png_path, temp_output_path):
        cap = embedder.calculate_capacity(Image.open(temp_png_path))
        message = "q" * cap
        assert embedder.embed_data(temp_png_path, message, temp_output_path)[0]
        assert embedder.extract_data(temp_output_path)[2] == message

    def test_over_capacity_rejected(self, embedder, temp_png_path, temp_output_path):
        cap = embedder.calculate_capacity(Image.open(temp_png_path))
        ok, msg, _ = embedder.embed_data(temp_png_path, "q" * (cap + 1), temp_output_path)
        assert not ok and "large" in msg.lower()

    def test_saturated_image(self, embedder, temp_output_path, tmp_path):
        arr = np.zeros((128, 128, 3), dtype=np.uint8)
        arr[:, 64:] = 255
        cover = str(tmp_path / 'sat.png')
        Image.fromarray(arr).save(cover)
        message = "black and white"
        assert embedder.embed_data(cover, message, temp_output_path)[0]
        assert embedder.extract_data(temp_output_path)[2] == message

    def test_non_multiple_of_eight_and_rgba(self, embedder, temp_output_path, tmp_path):
        arr = np.dstack([_photo_like(101, 75), np.full((101, 75), 200, np.uint8)])
        cover = str(tmp_path / 'odd.png')
        Image.fromarray(arr, 'RGBA').save(cover)
        assert embedder.embed_data(cover, "odd size", temp_output_path)[0]
        out = Image.open(temp_output_path)
        assert out.mode == 'RGBA' and out.size == (75, 101)
        assert embedder.extract_data(temp_output_path)[2] == "odd size"

    def test_quality_is_high(self, embedder, temp_output_path, tmp_path):
        cover = str(tmp_path / 'photo.png')
        Image.fromarray(_photo_like()).save(cover)
        _, _, stats = embedder.embed_data(cover, "x" * 300, temp_output_path)
        assert stats['psnr_db'] > 40

    def test_survives_jpeg_q95(self, embedder, temp_output_path, tmp_path):
        """The point of DCT mode: data survives JPEG re-compression."""
        cover = str(tmp_path / 'photo.png')
        Image.fromarray(_photo_like()).save(cover)
        message = "survives jpeg"
        assert embedder.embed_data(cover, message, temp_output_path)[0]
        jpeg = str(tmp_path / 'recompressed.jpg')
        Image.open(temp_output_path).convert('RGB').save(jpeg, 'JPEG', quality=95)
        ok, msg, out = embedder.extract_data(jpeg)
        assert ok, msg
        assert out == message
