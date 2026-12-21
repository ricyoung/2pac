"""The learned detector: features, the classifier, the shipped models and
how RAT Finder uses it."""
import io

import numpy as np
import pytest
from PIL import Image

import learned_detector as ld
import rat_finder


def _photo(shape=(128, 128), seed=0):
    rng = np.random.default_rng(seed)
    base = np.cumsum(rng.normal(0, 2, shape[:2]), axis=1)
    pixels = np.clip(base - base.min() + rng.normal(0, 3, shape[:2]), 0, 255)
    if len(shape) == 3:
        pixels = np.stack([pixels, pixels * 0.9, pixels * 0.8], axis=2)
    return pixels.astype(np.uint8)


def _was_jpeg(pixels, quality=90):
    buf = io.BytesIO()
    Image.fromarray(pixels).save(buf, format='JPEG', quality=quality)
    return np.asarray(Image.open(io.BytesIO(buf.getvalue())).convert(
        'RGB' if pixels.ndim == 3 else 'L'))


class TestJpegHistory:
    """``was_jpeg``: the 8 x 8 grid a JPEG leaves in the pixels."""

    @pytest.mark.parametrize('shape', [(256, 256), (256, 256, 3)])
    def test_never_a_jpeg(self, shape):
        assert ld.jpeg_grid_score(_photo(shape)) < ld.JPEG_HISTORY_LIMIT / 2
        assert not ld.was_jpeg(_photo(shape))

    @pytest.mark.parametrize('quality', [75, 90, 95])
    def test_was_a_jpeg(self, quality):
        assert ld.was_jpeg(_was_jpeg(_photo((256, 256, 3)), quality))

    def test_found_when_the_grid_is_shifted_by_a_crop(self):
        assert ld.was_jpeg(_was_jpeg(_photo((256, 256, 3)))[3:, 5:])

    def test_still_found_after_data_is_hidden(self):
        pixels = _was_jpeg(_photo((256, 256, 3))).astype(np.int16)
        rng = np.random.default_rng(1)
        pixels += rng.integers(-1, 2, pixels.shape) * (rng.random(pixels.shape) < 0.25)
        assert ld.was_jpeg(np.clip(pixels, 0, 255).astype(np.uint8))

    def test_tiny_image(self):
        assert ld.jpeg_grid_score(_photo((16, 16, 3))) == 0.0


class TestFeatures:
    def test_each_residual_type_is_a_distribution(self):
        f = ld.features(_photo())
        assert f.shape == (ld.DIMENSION,) and f.dtype == np.float32
        blocks = f.reshape(len(ld.SUBMODELS), ld.BINS)
        assert np.allclose(blocks.sum(axis=1), 1, atol=1e-5)

    def test_colour_adds_cross_channel_counts(self):
        f = ld.features(_photo((96, 128, 3)))
        assert f.shape == (ld.COLOUR_DIMENSION,)
        runs, cross = f[:ld.DIMENSION], f[ld.DIMENSION:]
        assert np.allclose(runs.reshape(-1, ld.BINS).sum(axis=1), 1, atol=1e-5)
        assert np.allclose(cross.reshape(-1, ld.CROSS_BINS).sum(axis=1), 1, atol=1e-5)

    def test_independent_channel_noise_moves_the_cross_channel_counts(self):
        clean = _photo((96, 128, 3))
        noisy = np.clip(clean.astype(int) + np.random.default_rng(2).integers(-1, 2, clean.shape),
                        0, 255).astype(np.uint8)
        before, after = ld.features(clean)[ld.DIMENSION:], ld.features(noisy)[ld.DIMENSION:]
        assert np.abs(before - after).sum() > 0.05

    def test_an_alpha_channel_is_ignored(self):
        rgb = _photo((96, 128, 3))
        rgba = np.dstack([rgb, np.full(rgb.shape[:2], 255, np.uint8)])
        assert np.array_equal(ld.features(rgb), ld.features(rgba))

    def test_plus_minus_one_noise_moves_the_features(self):
        clean = _photo()
        noisy = np.clip(clean.astype(int) + np.random.default_rng(1).integers(-1, 2, clean.shape),
                        0, 255).astype(np.uint8)
        assert np.abs(ld.features(clean) - ld.features(noisy)).sum() > 0.05

    def test_large_images_use_a_centre_crop(self, monkeypatch):
        monkeypatch.setattr(ld, 'MAX_VALUES', 64 * 64)
        crop = ld._centre_crop(np.zeros((256, 256), dtype=np.uint8))
        assert crop.shape == (64, 64)

    def test_kind_of(self):
        assert ld.kind_of(np.zeros((8, 8))) == 'grey'
        assert ld.kind_of(np.zeros((8, 8, 3))) == 'colour'
        assert ld.kind_of(np.zeros((8, 8, 4))) == 'colour'


class TestEnsemble:
    def _data(self, n=200, d=60, shift=0.8, seed=0):
        rng = np.random.default_rng(seed)
        cover = rng.normal(0, 1, (n, d))
        stego = cover + rng.normal(0, 0.3, (n, d))
        stego[:, :10] += shift
        return cover.astype(np.float32), stego.astype(np.float32)

    def test_separates_what_it_was_trained_on(self):
        cover, stego = self._data()
        model = ld.Ensemble.train(cover, stego, members=11, subspace=20, seed=3)
        test_c, test_s = self._data(seed=1)
        assert (model.scores(test_s) > model.scores(test_c)).mean() > 0.9
        assert 0 <= model.votes(test_c).min() and model.votes(test_s).max() <= 1

    def test_save_and_load_give_the_same_scores(self, tmp_path):
        cover, stego = self._data()
        model = ld.Ensemble.train(cover, stego, members=5, subspace=20)
        model.info['limits'] = {'low': 1.0, 'medium': 0.5, 'high': 0.1}
        path = str(tmp_path / 'm.npz')
        model.save(path)
        again = ld.Ensemble.load(path)
        assert np.allclose(model.scores(cover), again.scores(cover), atol=1e-4)
        assert again.info['limits']['medium'] == 0.5


class TestShippedModels:
    @pytest.mark.parametrize('kind', ['grey', 'colour'])
    def test_loads_with_ordered_limits(self, kind):
        model = ld.model(kind)
        assert model is not None, f"learned_detector/model_{kind}.npz is missing"
        assert model.subsets.max() < (ld.DIMENSION if kind == 'grey' else ld.COLOUR_DIMENSION)
        limits = model.info['limits']
        assert limits['high'] <= limits['medium'] <= limits['low']
        assert model.info['kind'] == kind

    @pytest.mark.parametrize('shape', [(96, 128), (96, 128, 3)])
    def test_scores_an_image(self, shape):
        assert np.isfinite(ld.score(_photo(shape)))


class TestInRatFinder:
    def test_off_unless_asked_for(self, tmp_path):
        path = str(tmp_path / 'p.png')
        Image.fromarray(_photo()).save(path)
        assert 'learned_analysis' not in rat_finder.analyze_image(path)[2]
        assert 'learned_analysis' in rat_finder.analyze_image(path, learned=True)[2]

    def test_png_is_scored(self, tmp_path):
        path = str(tmp_path / 'p.png')
        Image.fromarray(_was_jpeg(_photo((128, 128, 3)))).save(path)
        _, confidence, details = rat_finder.check_learned(path)
        assert {'score', 'limit'} <= set(details) and 0 <= confidence <= 99

    def test_colour_photo_that_never_was_a_jpeg_is_skipped(self, tmp_path):
        path = str(tmp_path / 'p.png')
        Image.fromarray(_photo((128, 128, 3))).save(path)
        suspicious, confidence, details = rat_finder.check_learned(path)
        assert not suspicious and confidence == 0
        assert 'never a JPEG' in details['note'] and 'score' not in details

    def test_greyscale_is_scored_without_a_jpeg_history(self, tmp_path):
        # The greyscale model was trained and measured on BOSSbase photos,
        # which never were JPEGs.
        path = str(tmp_path / 'p.png')
        Image.fromarray(_photo()).save(path)
        assert 'score' in rat_finder.check_learned(path)[2]

    def test_jpeg_files_are_skipped(self, tmp_path):
        path = str(tmp_path / 'p.jpg')
        Image.fromarray(_photo((128, 128, 3))).save(path, quality=90)
        suspicious, confidence, details = rat_finder.check_learned(path)
        assert not suspicious and confidence == 0 and 'JPEG' in details['note']

    def test_missing_weights_are_reported(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ld, '_MODELS', {'grey': None, 'colour': None})
        path = str(tmp_path / 'p.png')
        Image.fromarray(_photo()).save(path)
        suspicious, _, details = rat_finder.check_learned(path)
        assert not suspicious and 'not installed' in details['note']

    def test_it_never_decides_alone(self, tmp_path, monkeypatch):
        path = str(tmp_path / 'p.png')
        Image.fromarray(_photo()).save(path)
        verdicts = {}
        for fires in (False, True):
            monkeypatch.setattr(rat_finder, 'check_learned',
                                lambda p, sensitivity='medium', fires=fires:
                                (fires, 99.0 if fires else 0.0, {'score': 0, 'limit': 1}))
            verdicts[fires] = rat_finder.analyze_image(path, learned=True)
        assert verdicts[True][2]['learned_analysis']['suspicious']
        assert verdicts[True][0] == verdicts[False][0]
        assert verdicts[True][1] >= 0.6 * 99 - 0.1
