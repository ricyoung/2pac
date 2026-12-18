"""Unit tests for LSB steganography engine."""

import os
import tempfile
import pytest
from PIL import Image
import numpy as np

import stego_payload
from steg_embedder import StegEmbedder


@pytest.fixture
def embedder():
    return StegEmbedder()


@pytest.fixture
def rgb_image():
    """Create a small 16x16 RGB test image."""
    arr = np.random.randint(0, 256, (16, 16, 3), dtype=np.uint8)
    return Image.fromarray(arr, 'RGB')


@pytest.fixture
def rgba_image():
    """Create a small 16x16 RGBA test image."""
    arr = np.random.randint(0, 256, (16, 16, 4), dtype=np.uint8)
    return Image.fromarray(arr, 'RGBA')


@pytest.fixture
def large_rgb_image():
    """Create a 64x64 RGB image for larger payloads."""
    arr = np.random.randint(0, 256, (64, 64, 3), dtype=np.uint8)
    return Image.fromarray(arr, 'RGB')


@pytest.fixture
def temp_png_path(rgb_image):
    """Create a temporary PNG file for testing."""
    with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as f:
        rgb_image.save(f.name, 'PNG')
        path = f.name
    yield path
    if os.path.exists(path):
        os.unlink(path)


@pytest.fixture
def temp_large_png_path():
    """64x64 RGB cover: room for the 48-byte AES-GCM envelope."""
    arr = np.random.randint(0, 256, (64, 64, 3), dtype=np.uint8)
    with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as f:
        Image.fromarray(arr, 'RGB').save(f.name, 'PNG')
        path = f.name
    yield path
    if os.path.exists(path):
        os.unlink(path)


@pytest.fixture
def temp_output_path():
    """Create a temporary output file path."""
    with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as f:
        path = f.name
    yield path
    if os.path.exists(path):
        os.unlink(path)


class TestCapacity:
    def test_rgb_capacity_basic(self, embedder, rgb_image):
        cap = embedder.calculate_capacity(rgb_image, bits_per_channel=1)
        # 16x16x3 = 768 bits, minus 17-byte header (136 bits) = 632 bits / 8 = 79 bytes
        assert cap == 79

    def test_rgba_capacity(self, embedder, rgba_image):
        cap = embedder.calculate_capacity(rgba_image, bits_per_channel=1)
        # 16x16x4 = 1024 bits, minus 136 header = 888 / 8 = 111 bytes
        assert cap == 111

    def test_capacity_scales_with_bits(self, embedder, rgb_image):
        cap1 = embedder.calculate_capacity(rgb_image, bits_per_channel=1)
        cap2 = embedder.calculate_capacity(rgb_image, bits_per_channel=2)
        # 2 bits should give roughly 2x capacity
        assert cap2 == 175

    def test_capacity_scales_with_size(self, embedder, rgb_image, large_rgb_image):
        cap_small = embedder.calculate_capacity(rgb_image, bits_per_channel=1)
        cap_large = embedder.calculate_capacity(large_rgb_image, bits_per_channel=1)
        assert cap_large > cap_small
        # 64*64 vs 16*16 = 4096/256 = 16x pixels -> roughly 16x capacity
        assert cap_large == 1519

    def test_unsupported_mode_raises(self, embedder):
        img = Image.new('P', (10, 10))  # Palette
        with pytest.raises(ValueError, match='Unsupported image mode'):
            embedder.calculate_capacity(img)

    def test_greyscale_has_one_channel_of_room(self, embedder):
        img = Image.new('L', (100, 100))
        assert embedder.calculate_capacity(img) == (100 * 100 - 17 * 8) // 8

    def test_max_bits_per_channel(self, embedder, rgb_image):
        cap = embedder.calculate_capacity(rgb_image, bits_per_channel=4)
        assert cap == 367

    def test_last_capacity_updated(self, embedder, rgb_image):
        embedder.calculate_capacity(rgb_image)
        assert embedder.last_capacity == 79


class TestEmbedExtractRoundTrip:
    def test_basic_round_trip(self, embedder, temp_png_path, temp_output_path):
        message = "Hello, World!"
        success, msg, stats = embedder.embed_data(
            temp_png_path, message, temp_output_path, bits_per_channel=1
        )
        assert success
        assert stats['data_size'] == len(message.encode('utf-8'))
        assert not stats['encrypted']

        success2, msg2, extracted = embedder.extract_data(
            temp_output_path, bits_per_channel=1
        )
        assert success2
        assert extracted == message

    def test_round_trip_with_password(self, embedder, temp_large_png_path, temp_output_path):
        message = "Secret message with 🔒 encryption"
        password = "my-secret-key"
        success, msg, stats = embedder.embed_data(
            temp_large_png_path, message, temp_output_path,
            password=password, bits_per_channel=1
        )
        assert success
        assert stats['encrypted']

        success2, msg2, extracted = embedder.extract_data(
            temp_output_path, password=password, bits_per_channel=1
        )
        assert success2
        assert extracted == message

    def test_round_trip_unicode(self, embedder, temp_png_path, temp_output_path):
        message = "日本語 Español Français 🌍 Emoji test ✓"
        success, msg, stats = embedder.embed_data(
            temp_png_path, message, temp_output_path, bits_per_channel=1
        )
        assert success

        success2, msg2, extracted = embedder.extract_data(
            temp_output_path, bits_per_channel=1
        )
        assert success2
        assert extracted == message

    def test_round_trip_bits2(self, embedder, temp_png_path, temp_output_path):
        message = "Using 2 bits per channel"
        success, _, _ = embedder.embed_data(
            temp_png_path, message, temp_output_path, bits_per_channel=2
        )
        assert success

        success2, _, extracted = embedder.extract_data(
            temp_output_path, bits_per_channel=2
        )
        assert success2
        assert extracted == message

    def test_round_trip_bits4(self, embedder, temp_png_path, temp_output_path):
        message = "Maximum 4 bits per channel"
        success, _, _ = embedder.embed_data(
            temp_png_path, message, temp_output_path, bits_per_channel=4
        )
        assert success

        success2, _, extracted = embedder.extract_data(
            temp_output_path, bits_per_channel=4
        )
        assert success2
        assert extracted == message

    def test_round_trip_empty_message(self, embedder, temp_png_path, temp_output_path):
        message = ""
        success, msg, stats = embedder.embed_data(
            temp_png_path, message, temp_output_path, bits_per_channel=1
        )
        assert success
        assert stats['data_size'] == 0

        success2, _, extracted = embedder.extract_data(
            temp_output_path, bits_per_channel=1
        )
        assert success2
        assert extracted == ""

    def test_round_trip_long_message(self, embedder, temp_png_path, temp_output_path):
        # 16x16x3 with 1 bit = 80 byte capacity, so 60 chars should fit
        message = "A" * 60
        success, _, _ = embedder.embed_data(
            temp_png_path, message, temp_output_path, bits_per_channel=1
        )
        assert success

        success2, _, extracted = embedder.extract_data(
            temp_output_path, bits_per_channel=1
        )
        assert success2
        assert extracted == message

    def test_rgba_round_trip(self, embedder, temp_output_path):
        arr = np.random.randint(0, 256, (16, 16, 4), dtype=np.uint8)
        rgba_img = Image.fromarray(arr, 'RGBA')
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as f:
            rgba_img.save(f.name, 'PNG')
            rgba_path = f.name

        try:
            message = "RGBA stego test"
            success, _, _ = embedder.embed_data(
                rgba_path, message, temp_output_path, bits_per_channel=1
            )
            assert success

            success2, _, extracted = embedder.extract_data(
                temp_output_path, bits_per_channel=1
            )
            assert success2
            assert extracted == message
        finally:
            if os.path.exists(rgba_path):
                os.unlink(rgba_path)

    def test_large_image_round_trip(self, embedder, temp_output_path):
        arr = np.random.randint(0, 256, (64, 64, 3), dtype=np.uint8)
        big_img = Image.fromarray(arr, 'RGB')
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as f:
            big_img.save(f.name, 'PNG')
            big_path = f.name

        try:
            message = "A longer message that would exceed smaller image capacity " * 10
            success, _, _ = embedder.embed_data(
                big_path, message, temp_output_path, bits_per_channel=2
            )
            assert success

            success2, _, extracted = embedder.extract_data(
                temp_output_path, bits_per_channel=2
            )
            assert success2
            assert extracted == message
        finally:
            if os.path.exists(big_path):
                os.unlink(big_path)


class TestExtractErrors:
    def test_wrong_password(self, embedder, temp_png_path, temp_output_path):
        message = "Secret"
        password = "correct"
        embedder.embed_data(
            temp_png_path, message, temp_output_path,
            password=password, bits_per_channel=1
        )

        success, msg, extracted = embedder.extract_data(
            temp_output_path, password="wrong", bits_per_channel=1
        )
        # AES-GCM authenticates the ciphertext: a wrong password is detected
        assert not success
        assert "password" in msg.lower()
        assert extracted == ""

    def test_missing_password_for_encrypted(self, embedder, temp_png_path, temp_output_path):
        message = "Secret"
        embedder.embed_data(
            temp_png_path, message, temp_output_path,
            password="key", bits_per_channel=1
        )

        success, msg, extracted = embedder.extract_data(
            temp_output_path, bits_per_channel=1
        )
        # A protected payload has no marker: without the password it is invisible
        assert not success
        assert "no hidden data" in msg.lower() and "password" in msg.lower()

    def test_no_data_in_image(self, embedder, temp_png_path):
        success, msg, extracted = embedder.extract_data(
            temp_png_path, bits_per_channel=1
        )
        assert not success
        assert "no hidden data" in msg.lower()


class TestEmbedErrors:
    def test_data_too_large(self, embedder, temp_png_path, temp_output_path):
        message = "X" * 100  # More than 80 byte capacity
        success, msg, stats = embedder.embed_data(
            temp_png_path, message, temp_output_path, bits_per_channel=1
        )
        assert not success
        assert "large" in msg.lower()
        assert stats == {}

    def test_nonexistent_input(self, embedder, temp_output_path):
        success, msg, _ = embedder.embed_data(
            "/nonexistent/file.png", "test", temp_output_path
        )
        assert not success


class TestEncryption:
    def test_encryption_decryption(self, embedder):
        original = "Test data for encryption"
        password = "test-key"
        encrypted = embedder._encrypt_data(original, password)
        assert encrypted != original.encode('utf-8')

        decrypted = embedder._decrypt_data(encrypted, password)
        assert decrypted == original

    def test_different_keys_produce_different_output(self, embedder):
        data = "test data"
        enc1 = embedder._encrypt_data(data, "key1")
        enc2 = embedder._encrypt_data(data, "key2")
        assert enc1 != enc2

    def test_empty_data_encryption(self, embedder):
        encrypted = embedder._encrypt_data("", "key")
        assert len(encrypted) == stego_payload.AEAD_OVERHEAD
        decrypted = embedder._decrypt_data(encrypted, "key")
        assert decrypted == ""


class TestBitConversion:
    def test_string_to_bits_round_trip(self, embedder):
        original = "Hello"
        bits = embedder._string_to_bits(original)
        result = embedder._bits_to_string(bits)
        assert result == original

    def test_bits_format(self, embedder):
        bits = embedder._string_to_bits("A")  # 'A' = 65 = 01000001
        assert bits == "01000001"

    def test_unicode_bit_conversion(self, embedder):
        original = "ñ"
        bits = embedder._string_to_bits(original)
        result = embedder._bits_to_string(bits)
        assert result == original


class TestHeaderIntegrity:
    def test_magic_number_present(self, embedder):
        assert embedder.MAGIC_NUMBER == b'2PAC'

    def test_header_size(self, embedder):
        assert embedder.HEADER_SIZE == 12

    def test_output_image_is_valid_png(self, embedder, temp_png_path, temp_output_path):
        embedder.embed_data(temp_png_path, "test", temp_output_path)
        img = Image.open(temp_output_path)
        assert img.format == 'PNG'
        assert img.size == (16, 16)

    def test_embedded_image_looks_similar(self, embedder, temp_png_path, temp_output_path):
        embedder.embed_data(temp_png_path, "test", temp_output_path, bits_per_channel=1)
        original = np.array(Image.open(temp_png_path))
        embedded = np.array(Image.open(temp_output_path))

        # With 1 LSB, max difference should be 1 per pixel
        diff = np.abs(original.astype(int) - embedded.astype(int))
        assert np.max(diff) <= 1


class TestEdgeCases:
    def test_single_char_message(self, embedder, temp_png_path, temp_output_path):
        success, _, _ = embedder.embed_data(
            temp_png_path, "X", temp_output_path, bits_per_channel=1
        )
        assert success
        success2, _, extracted = embedder.extract_data(
            temp_output_path, bits_per_channel=1
        )
        assert extracted == "X"

    def test_special_chars(self, embedder, temp_png_path, temp_output_path):
        message = "\n\t\r\x00\x01"
        success, _, _ = embedder.embed_data(
            temp_png_path, message, temp_output_path, bits_per_channel=1
        )
        assert success
        success2, _, extracted = embedder.extract_data(
            temp_output_path, bits_per_channel=1
        )
        assert extracted == message

    def test_password_with_special_chars(self, embedder, temp_png_path, temp_output_path):
        message = "secret"
        password = "!@#$%^&*()_+-=[]{}|;:',.<>?/~`"
        embedder.embed_data(
            temp_png_path, message, temp_output_path,
            password=password, bits_per_channel=1
        )
        success, _, extracted = embedder.extract_data(
            temp_output_path, password=password, bits_per_channel=1
        )
        assert success
        assert extracted == message

    def test_image_mode_converted_from_rgba(self, embedder, temp_output_path):
        arr = np.random.randint(0, 256, (16, 16, 4), dtype=np.uint8)
        rgba_img = Image.fromarray(arr, 'RGBA')
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as f:
            rgba_img.save(f.name, 'PNG')
            rgba_path = f.name

        try:
            message = "RGBA auto-convert test"
            success, msg, stats = embedder.embed_data(
                rgba_path, message, temp_output_path, bits_per_channel=1
            )
            assert success
            assert stats['encrypted'] is False

            success2, _, extracted = embedder.extract_data(
                temp_output_path, bits_per_channel=1
            )
            assert extracted == message
        finally:
            if os.path.exists(rgba_path):
                os.unlink(rgba_path)


class TestPixelScattering:
    def test_scatter_round_trip(self, embedder, temp_png_path, temp_output_path):
        message = "Scattered secret message"
        password = "scatter-key"
        success, _, stats = embedder.embed_data(
            temp_png_path, message, temp_output_path,
            password=password, bits_per_channel=1, scatter=True
        )
        assert success
        assert stats['scatter'] is True

        success2, _, extracted = embedder.extract_data(
            temp_output_path, password=password,
            bits_per_channel=1, scatter=True
        )
        assert success2
        assert extracted == message

    def test_scatter_without_password(self, embedder, temp_png_path, temp_output_path):
        message = "Scatter no password"
        success, _, _ = embedder.embed_data(
            temp_png_path, message, temp_output_path,
            bits_per_channel=1, scatter=True
        )
        assert success

        success2, _, extracted = embedder.extract_data(
            temp_output_path, bits_per_channel=1, scatter=True
        )
        assert success2
        assert extracted == message

    def test_scatter_wrong_password_fails(self, embedder, temp_png_path, temp_output_path):
        message = "Secret"
        embedder.embed_data(
            temp_png_path, message, temp_output_path,
            password="correct", bits_per_channel=1, scatter=True
        )
        # Wrong password → different permutation → can't find header
        success, msg, _ = embedder.extract_data(
            temp_output_path, password="wrong",
            bits_per_channel=1, scatter=True
        )
        assert not success

    def test_scatter_mismatch_fails(self, embedder, temp_png_path, temp_output_path):
        message = "Scatter mismatch test"
        embedder.embed_data(
            temp_png_path, message, temp_output_path,
            password="key", bits_per_channel=1, scatter=True
        )
        # Extract without scatter → sequential read of scattered data → fail
        success, _, _ = embedder.extract_data(
            temp_output_path, password="key",
            bits_per_channel=1, scatter=False
        )
        assert not success

    def test_scatter_bits2_round_trip(self, embedder, temp_png_path, temp_output_path):
        message = "Scatter with 2 bits"
        success, _, _ = embedder.embed_data(
            temp_png_path, message, temp_output_path,
            password="key", bits_per_channel=2, scatter=True
        )
        assert success

        success2, _, extracted = embedder.extract_data(
            temp_output_path, password="key",
            bits_per_channel=2, scatter=True
        )
        assert success2
        assert extracted == message

    def test_scatter_deterministic(self, embedder):
        """Same password produces the same permutation; different ones don't."""
        a = embedder._pixel_order(1000, "same", True)
        b = embedder._pixel_order(1000, "same", True)
        c = embedder._pixel_order(1000, "other", True)
        assert np.array_equal(a, b)
        assert not np.array_equal(a, c)


def _legacy_embed(cover_path, out_path, text, password=None, scatter=False):
    """Reproduce the pre-AES (v1) embedding exactly, to test backward compatibility."""
    import hashlib, struct
    data = text.encode('utf-8')
    flag = b'\x00'
    if password:
        data = stego_payload.xor_legacy(data, password)
        flag = b'\x01'
    framed = b'2PAC' + flag + struct.pack('<I', len(data)) + hashlib.md5(data).digest()[:8] + data
    bits = np.unpackbits(np.frombuffer(framed, dtype=np.uint8))
    arr = np.array(Image.open(cover_path).convert('RGB'))
    flat = arr.reshape(-1)
    order = np.arange(flat.size)
    if scatter:
        order = np.random.default_rng(stego_payload.legacy_scatter_seed(password)).permutation(flat.size)
    idx = order[:bits.size]
    flat[idx] = (flat[idx] & 0xFE) | bits
    Image.fromarray(arr).save(out_path, 'PNG')


class TestRegressions:
    def test_full_capacity_round_trip(self, embedder, temp_png_path, temp_output_path):
        """Filling to the reported capacity must round-trip (was off by one byte)."""
        cap = embedder.calculate_capacity(Image.open(temp_png_path))
        message = "Z" * cap
        ok, msg, _ = embedder.embed_data(temp_png_path, message, temp_output_path)
        assert ok, msg
        ok, msg, out = embedder.extract_data(temp_output_path)
        assert ok, msg
        assert out == message

    def test_over_capacity_by_one_rejected(self, embedder, temp_png_path, temp_output_path):
        cap = embedder.calculate_capacity(Image.open(temp_png_path))
        ok, msg, _ = embedder.embed_data(temp_png_path, "Z" * (cap + 1), temp_output_path)
        assert not ok
        assert "large" in msg.lower()

    def test_password_capacity_accounts_for_envelope(self, embedder, temp_png_path, temp_output_path):
        cap = embedder.calculate_capacity(Image.open(temp_png_path))
        # incompressible text, so its hidden size is predictable
        rng = np.random.default_rng(5)
        text = ''.join(rng.choice(list('0123456789abcdef'), cap).tolist())
        fits = [n for n in range(cap) if stego_payload.encoded_size(text[:n], "pw") <= cap]
        n = max(fits)
        assert stego_payload.encoded_size(text[:n + 1], "pw") > cap
        assert embedder.embed_data(temp_png_path, text[:n], temp_output_path, password="pw")[0]
        assert not embedder.embed_data(temp_png_path, text[:n + 1], temp_output_path, password="pw")[0]
        ok, _, out = embedder.extract_data(temp_output_path, password="pw")
        assert ok and out == text[:n]

    def test_ciphertext_is_salted(self, embedder):
        assert embedder._encrypt_data("same", "pw") != embedder._encrypt_data("same", "pw")

    def test_invalid_length_header_rejected(self, embedder, temp_png_path, temp_output_path):
        """A header claiming more data than the image holds is rejected, not over-read."""
        import struct
        framed = b'2PAC\x00' + struct.pack('<I', 10_000_000) + b'\x00' * 8
        bits = np.unpackbits(np.frombuffer(framed, dtype=np.uint8))
        arr = np.array(Image.open(temp_png_path))
        flat = arr.reshape(-1)
        flat[:bits.size] = (flat[:bits.size] & 0xFE) | bits
        Image.fromarray(arr).save(temp_output_path)
        ok, msg, _ = embedder.extract_data(temp_output_path)
        assert not ok
        assert "length" in msg.lower()


class TestLegacyCompatibility:
    def test_legacy_plain(self, embedder, temp_png_path, temp_output_path):
        _legacy_embed(temp_png_path, temp_output_path, "old image")
        assert embedder.extract_data(temp_output_path) == (True, "Successfully extracted 9 bytes", "old image")

    def test_legacy_xor_password(self, embedder, temp_png_path, temp_output_path):
        _legacy_embed(temp_png_path, temp_output_path, "old secret", password="pw")
        ok, _, out = embedder.extract_data(temp_output_path, password="pw")
        assert ok and out == "old secret"

    def test_legacy_scatter_password(self, embedder, temp_png_path, temp_output_path):
        _legacy_embed(temp_png_path, temp_output_path, "old scatter", password="pw", scatter=True)
        ok, _, out = embedder.extract_data(temp_output_path, password="pw", scatter=True)
        assert ok and out == "old scatter"


class TestLsbMatching:
    def test_round_trip(self, embedder, temp_large_png_path, temp_output_path):
        ok, msg, stats = embedder.embed_data(temp_large_png_path, "matching!", temp_output_path, matching=True)
        assert ok, msg
        assert stats['matching'] is True
        ok, _, out = embedder.extract_data(temp_output_path)
        assert ok and out == "matching!"

    def test_changes_are_plus_minus_one(self, embedder, temp_large_png_path, temp_output_path):
        embedder.embed_data(temp_large_png_path, "x" * 200, temp_output_path, matching=True)
        a = np.array(Image.open(temp_large_png_path)).astype(int)
        b = np.array(Image.open(temp_output_path)).astype(int)
        assert np.abs(a - b).max() == 1

    def test_saturated_pixels_stay_in_range(self, embedder, temp_output_path):
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as f:
            arr = np.zeros((32, 32, 3), dtype=np.uint8)
            arr[16:] = 255
            Image.fromarray(arr).save(f.name)
            cover = f.name
        try:
            ok, _, _ = embedder.embed_data(cover, "edge" * 20, temp_output_path, matching=True)
            assert ok
            assert embedder.extract_data(temp_output_path)[2] == "edge" * 20
        finally:
            os.unlink(cover)

    def test_matching_requires_one_bit(self, embedder, temp_large_png_path, temp_output_path):
        ok, msg, _ = embedder.embed_data(temp_large_png_path, "x", temp_output_path,
                                         bits_per_channel=2, matching=True)
        assert not ok


class TestReviewFixes:
    def test_huge_kdf_parameters_rejected(self):
        blob = bytearray(stego_payload.encrypt(b'secret', 'pw'))
        assert stego_payload.decrypt(bytes(blob), 'pw') == b'secret'
        for index, value in ((1, 10), (2, 20), (3, 16)):  # t_cost, log2(m), lanes
            crafted = bytearray(blob)
            crafted[index] = value
            with pytest.raises(stego_payload.PayloadError, match='key-derivation'):
                stego_payload.decrypt(bytes(crafted), 'pw')

    def test_tiny_image_gives_clear_error(self, tmp_path):
        src = tmp_path / 'tiny.png'
        Image.new('RGB', (5, 5), (100, 100, 100)).save(src)
        ok, msg, _ = StegEmbedder().embed_data(str(src), '', str(tmp_path / 'out.png'))
        assert not ok and 'too small' in msg


class TestSecurityHardening:
    def test_unencrypted_payload_rejected_when_password_given(self, temp_png_path, tmp_path):
        """A forged plain payload must not pass as password-protected."""
        out = str(tmp_path / 'forged.png')
        emb = StegEmbedder()
        assert emb.embed_data(temp_png_path, 'Wire the money to account 12345', out)[0]
        ok, msg, text = emb.extract_data(out, password='shared-secret')
        assert not ok and text == '' and 'NOT encrypted' in msg
        # still readable the honest way
        assert emb.extract_data(out)[2] == 'Wire the money to account 12345'

    def test_legacy_xor_payload_is_flagged_unauthenticated(self):
        text = stego_payload.Payload.from_text('hello')
        assert 'WARNING' in stego_payload.success_message(text, stego_payload.FLAG_XOR_LEGACY)
        assert 'WARNING' not in stego_payload.success_message(text, stego_payload.FLAG_AEAD)
        assert 'WARNING' not in stego_payload.success_message(text)

    def test_sequential_order_allocates_no_index_array(self):
        # An index per pixel cost gigabytes on large (highly compressible) images.
        assert StegEmbedder()._pixel_order(10 ** 9, None, scatter=False) is None
