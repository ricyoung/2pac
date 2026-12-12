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
        assert 'TOO LARGE' in app.extract_data(oversized_png, 'pw', 1, 'LSB', True)[0]
        assert 'TOO LARGE' in app.extract_data(oversized_png, '', 1, 'DCT')[0]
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
        result, download = app.extract_data(out, '', 1, 'LSB')
        assert download is None
        assert 'EXTRACTED' in result
        assert result.rstrip().endswith('`' * 5)

    def test_forged_plain_payload_not_shown_as_protected(self, small_png, tmp_path):
        out = str(tmp_path / 'forged.png')
        assert app.lsb.embed_data(small_png, 'forged', out)[0]
        result, _ = app.extract_data(out, 'shared-secret', 1, 'LSB')
        assert 'NOT EXTRACTED' in result and 'NOT encrypted' in result


class TestFilePayloads:
    def _cover(self, tmp_path):
        rng = np.random.default_rng(3)
        return rng.integers(0, 256, (256, 256, 3), dtype=np.uint8)

    def test_hide_and_download_a_file(self, tmp_path):
        secret = tmp_path / 'plan.bin'
        secret.write_bytes(os.urandom(700))
        _, stego, info = app.hide_lsb(self._cover(tmp_path), '', 'pw', 1, file_obj=str(secret))
        assert 'file' in info and 'Readable by others:** No' in info
        out = str(tmp_path / 'stego.png')
        Image.fromarray(np.asarray(stego)).save(out)

        result, download = app.extract_data(out, 'pw', 1, 'LSB')
        assert 'EXTRACTED' in result and 'plan.bin' in result
        assert os.path.basename(download) == 'plan.bin'
        assert os.path.dirname(os.path.dirname(download)) == app.EXTRACT_DIR
        assert open(download, 'rb').read() == secret.read_bytes()

    def test_embedded_file_name_cannot_leave_the_download_dir(self, small_png, tmp_path):
        payload = app.stego_payload.Payload(app.stego_payload.KIND_FILE, b'x', '../../../etc/cron.d/evil')
        out = str(tmp_path / 'named.png')
        assert app.lsb.embed_data(small_png, payload, out)[0]
        result, download = app.extract_data(out, '', 1, 'LSB')
        assert 'EXTRACTED' in result
        assert os.path.realpath(download).startswith(os.path.realpath(app.EXTRACT_DIR) + os.sep)
        assert os.path.basename(download) == 'evil'

    def test_hostile_file_name_stays_in_code_block(self, small_png, tmp_path):
        name = '`![x](https://attacker.example/b.png)`.txt'
        payload = app.stego_payload.Payload(app.stego_payload.KIND_FILE, b'x', name)
        out = str(tmp_path / 'named.png')
        assert app.lsb.embed_data(small_png, payload, out)[0]
        result, _ = app.extract_data(out, '', 1, 'LSB')
        assert result.rstrip().endswith('``')

    def test_long_text_is_truncated_and_offered_as_download(self, tmp_path, monkeypatch):
        monkeypatch.setattr(app, 'MAX_TEXT_SHOWN', 50)
        _, stego, _ = app.hide_lsb(self._cover(tmp_path), 'word ' * 100, '', 1)
        out = str(tmp_path / 'stego.png')
        Image.fromarray(np.asarray(stego)).save(out)
        result, download = app.extract_data(out, '', 1, 'LSB')
        assert 'first 50 of 500' in result
        assert open(download).read() == 'word ' * 100

    def test_nothing_to_hide(self, tmp_path):
        assert 'choose a file' in app.hide_lsb(self._cover(tmp_path), ' ', '', 1)[2]
        assert 'choose a file' in app.hide_dct(self._cover(tmp_path), '', '')[2]

    def test_no_password_is_called_out(self, tmp_path):
        info = app.hide_lsb(self._cover(tmp_path), 'hello', '', 1)[2]
        assert 'Readable by others:** Yes' in info

    def test_download_dir_is_private(self):
        assert os.stat(app.EXTRACT_DIR).st_mode & 0o077 == 0


class TestDetectorReport:
    def test_signature_is_named_in_the_report(self, small_png, tmp_path):
        rng = np.random.default_rng(4)
        cover = str(tmp_path / 'cover.png')
        Image.fromarray(rng.integers(0, 256, (96, 96, 3), dtype=np.uint8)).save(cover)
        out = str(tmp_path / 'out.png')
        assert app.lsb.embed_data(cover, 'hi', out)[0]
        report = app.detect_stego(out, 5)[2]
        assert 'HIDDEN DATA LIKELY' in report
        assert 'Known tool signatures' in report and '2PAC LSB payload' in report

    def test_recovered_text_cannot_inject_markdown(self, tmp_path):
        rng = np.random.default_rng(5)
        rgb = rng.integers(0, 256, (96, 96, 3), dtype=np.uint8)
        hostile = b'``` ![x](https://attacker.example/b.png) [click](https://attacker.example)'
        bits = np.unpackbits(np.frombuffer(hostile, dtype=np.uint8))
        flat = rgb.reshape(-1)
        flat[:bits.size] = (flat[:bits.size] & 0xFE) | bits
        path = str(tmp_path / 'n.png')
        Image.fromarray(rgb).save(path)
        report = app.detect_stego(path, 5)[2]
        assert 'Text recovered' in report
        tail = report.split('**Text recovered from the lowest bit plane:**')[1].strip()
        assert tail.startswith('````text') and tail.endswith('````')


def test_sample_dir_is_private():
    assert os.stat(app.SAMPLE_DIR).st_mode & 0o077 == 0
