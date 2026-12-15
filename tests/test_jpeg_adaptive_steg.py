"""JPEG adaptive mode: J-UNIWARD costs and syndrome-trellis codes in JPEG coefficients."""
import os

import numpy as np
import pytest
from PIL import Image

import stego_payload as sp
import twopac_cli
from jpeg_adaptive_steg import JpegAdaptiveStegEmbedder, juniward_costs, _spatial, is_jpeg

jpeglib = pytest.importorskip('jpeglib')


def _photo(size=256, seed=0, colour=False):
    """Smooth sky on top, busy texture below: like the photos the costs are meant for."""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:size, 0:size]
    sky = 150 + 40 * y / size
    texture = 90 + 60 * np.sin(x / 3.0) * np.cos(y / 4.0) + rng.normal(0, 18, (size, size))
    grey = np.where(y < size // 2, sky, texture)
    grey = np.clip(grey, 0, 255).astype(np.uint8)
    if colour:
        return np.stack([grey, np.roll(grey, 7, 1), np.clip(grey.astype(int) + 20, 0, 255).astype(np.uint8)], 2)
    return grey


@pytest.fixture
def embedder():
    return JpegAdaptiveStegEmbedder()


@pytest.fixture
def cover_jpeg(tmp_path):
    path = str(tmp_path / 'cover.jpg')
    Image.fromarray(_photo(colour=True)).save(path, 'JPEG', quality=85)
    return path


class TestCosts:
    def test_smooth_blocks_cost_more_than_texture(self, cover_jpeg):
        jpeg = jpeglib.read_dct(cover_jpeg)
        costs = juniward_costs(np.array(jpeg.Y), jpeg.qt[0].astype(float))
        by = costs.shape[0]
        sky = costs[:by // 2 - 1].mean()
        texture = costs[by // 2 + 1:].mean()
        assert sky > 5 * texture

    def test_spatial_matches_the_decoder(self, cover_jpeg):
        jpeg = jpeglib.read_dct(cover_jpeg)
        mine = _spatial(np.array(jpeg.Y), jpeg.qt[0].astype(float))
        with Image.open(cover_jpeg) as img:
            decoded = np.asarray(img.convert('YCbCr'))[:, :, 0].astype(float)
        # Integer IDCT and clipping in the decoder: close, not equal.
        assert np.mean(np.abs(np.clip(mine, 0, 255) - decoded)) < 1.0

    def test_costs_are_positive_and_bounded(self, cover_jpeg):
        jpeg = jpeglib.read_dct(cover_jpeg)
        costs = juniward_costs(np.array(jpeg.Y), jpeg.qt[0].astype(float))
        assert costs.shape == jpeg.Y.shape
        assert costs.min() >= 1.0 and np.isfinite(costs).all()


class TestRoundTrip:
    def test_text(self, embedder, cover_jpeg, tmp_path):
        out = str(tmp_path / 'out.jpg')
        ok, msg, stats = embedder.embed_data(cover_jpeg, 'meet at noon', out, password='pw')
        assert ok, msg
        assert is_jpeg(out) and not stats['converted_to_jpeg']
        assert embedder.extract_data(out, password='pw') == (True, sp.success_message(sp.as_payload('meet at noon')), 'meet at noon')

    def test_file_near_half_capacity(self, embedder, cover_jpeg, tmp_path):
        out = str(tmp_path / 'out.jpg')
        data = np.random.default_rng(1).integers(0, 256, embedder.calculate_capacity(cover_jpeg) // 2,
                                                 dtype=np.uint8).tobytes()
        payload = sp.Payload(sp.KIND_FILE, data, 'notes.bin')
        ok, msg, stats = embedder.embed_data(cover_jpeg, payload, out, password='pw')
        assert ok, msg
        ok, _, back = embedder.extract_payload(out, password='pw')
        assert ok and back.data == data and back.filename == 'notes.bin'
        # The code beats one change per hidden bit pair, as plain ±1 embedding gets.
        assert stats['bits_per_change'] > 2.0

    def test_png_input_becomes_a_jpeg(self, embedder, tmp_path):
        src = str(tmp_path / 'in.png')
        Image.fromarray(_photo(colour=True)).save(src)
        out = str(tmp_path / 'out.jpg')
        ok, _, stats = embedder.embed_data(src, 'from png', out, password='pw', quality=80)
        assert ok and stats['converted_to_jpeg'] and stats['quality'] == 80
        assert embedder.extract_data(out, password='pw')[2] == 'from png'

    def test_greyscale_jpeg(self, embedder, tmp_path):
        src = str(tmp_path / 'grey.jpg')
        Image.fromarray(_photo()).save(src, 'JPEG', quality=75)
        out = str(tmp_path / 'out.jpg')
        assert embedder.embed_data(src, 'grey', out, password='pw')[0]
        assert embedder.extract_data(out, password='pw')[2] == 'grey'


class TestWhatItTouches:
    def test_only_brightness_coefficients_change(self, embedder, cover_jpeg, tmp_path):
        out = str(tmp_path / 'out.jpg')
        assert embedder.embed_data(cover_jpeg, 'x' * 400, out, password='pw')[0]
        before, after = jpeglib.read_dct(cover_jpeg), jpeglib.read_dct(out)
        assert np.array_equal(before.qt, after.qt)
        assert np.array_equal(before.Cb, after.Cb) and np.array_equal(before.Cr, after.Cr)
        diff = after.Y.astype(int) - before.Y.astype(int)
        assert np.abs(diff).max() == 1 and np.count_nonzero(diff) > 0

    def test_changes_avoid_the_smooth_half(self, embedder, cover_jpeg, tmp_path):
        out = str(tmp_path / 'out.jpg')
        data = sp.Payload(sp.KIND_FILE, os.urandom(1500), 'r.bin')
        assert embedder.embed_data(cover_jpeg, data, out, password='pw')[0]
        diff = np.abs(jpeglib.read_dct(out).Y.astype(int) - jpeglib.read_dct(cover_jpeg).Y.astype(int))
        by = diff.shape[0]
        # The salt sits in the first two blocks, in plain order; skip that row.
        sky = diff[1:by // 2].sum()
        texture = diff[by // 2:].sum()
        assert sky < 0.2 * texture


class TestRefusals:
    def test_needs_a_password(self, embedder, cover_jpeg, tmp_path):
        ok, msg, _ = embedder.embed_data(cover_jpeg, 'x', str(tmp_path / 'o.jpg'))
        assert not ok and 'password' in msg

    def test_wrong_password_finds_nothing(self, embedder, cover_jpeg, tmp_path):
        out = str(tmp_path / 'out.jpg')
        embedder.embed_data(cover_jpeg, 'secret', out, password='right')
        ok, msg, _ = embedder.extract_payload(out, password='wrong')
        assert not ok and 'No hidden data' in msg

    def test_too_large(self, embedder, cover_jpeg, tmp_path):
        big = os.urandom(embedder.calculate_capacity(cover_jpeg) + 100)
        ok, msg, _ = embedder.embed_data(cover_jpeg, sp.Payload(sp.KIND_FILE, big, 'b'),
                                         str(tmp_path / 'o.jpg'), password='pw')
        assert not ok and 'too large' in msg.lower()

    def test_png_is_not_searched(self, embedder, tmp_path):
        path = str(tmp_path / 'x.png')
        Image.fromarray(_photo()).save(path)
        ok, msg, _ = embedder.extract_payload(path, password='pw')
        assert not ok and 'not a JPEG' in msg

    def test_recompression_destroys_it(self, embedder, cover_jpeg, tmp_path):
        out = str(tmp_path / 'out.jpg')
        embedder.embed_data(cover_jpeg, 'fragile', out, password='pw')
        again = str(tmp_path / 'again.jpg')
        with Image.open(out) as img:
            img.save(again, 'JPEG', quality=85)
        assert not embedder.extract_payload(again, password='pw')[0]


class TestCli:
    def test_round_trip(self, cover_jpeg, tmp_path, monkeypatch, capsys):
        out = str(tmp_path / 'cli.jpg')
        monkeypatch.setenv('TWOPAC_PASSWORD', 'pw')
        assert twopac_cli.main(['hide', '--image', cover_jpeg, '--data', 'jpeg cli',
                                '--jpeg-adaptive', '--password', '--output', out]) == 0
        capsys.readouterr()
        assert twopac_cli.main(['extract', '--image', out, '--jpeg-adaptive', '--password']) == 0
        assert 'jpeg cli' in capsys.readouterr().out

    def test_default_output_is_a_jpeg(self, cover_jpeg, monkeypatch):
        monkeypatch.setenv('TWOPAC_PASSWORD', 'pw')
        assert twopac_cli.main(['hide', '--image', cover_jpeg, '--data', 'x',
                                '--jpeg-adaptive', '--password']) == 0
        assert os.path.exists(os.path.splitext(cover_jpeg)[0] + '_stego.jpg')

    def test_refuses_mismatched_output_names(self, cover_jpeg, tmp_path, monkeypatch):
        monkeypatch.setenv('TWOPAC_PASSWORD', 'pw')
        assert twopac_cli.main(['hide', '--image', cover_jpeg, '--data', 'x', '--jpeg-adaptive',
                                '--password', '--output', str(tmp_path / 'o.png')]) == 1
        # A PNG method saved under a .jpg name would lose its data the first time it is re-saved.
        assert twopac_cli.main(['hide', '--image', cover_jpeg, '--data', 'x',
                                '--output', str(tmp_path / 'o.jpg')]) == 1

    def test_one_method_at_a_time(self, cover_jpeg):
        with pytest.raises(SystemExit):
            twopac_cli.main(['hide', '--image', cover_jpeg, '--data', 'x', '--jpeg-adaptive', '--adaptive'])
