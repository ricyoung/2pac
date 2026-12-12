"""Content-adaptive embedding: HILL costs and syndrome-trellis codes."""

import hashlib
import itertools
import os

import numpy as np
import pytest
from PIL import Image
from scipy.ndimage import gaussian_filter

import adaptive_steg as ad
import rat_finder
import stego_payload as sp
import twopac_cli
from adaptive_steg import AdaptiveStegEmbedder
from steg_embedder import StegEmbedder


def _half_smooth_half_textured(seed=0, size=(256, 384)):
    """Left half: a soft gradient with faint noise. Right half: busy texture."""
    rng = np.random.default_rng(seed)
    h, w = size
    smooth = gaussian_filter(rng.normal(0, 1, (h, w, 3)), sigma=(12, 12, 0)) * 300 + 128
    smooth += rng.normal(0, 0.4, (h, w, 3))
    busy = 128 + rng.normal(0, 25, (h, w, 3))
    left = np.arange(w)[None, :, None] < w // 2
    return np.clip(np.where(left, smooth, busy), 0, 255).astype(np.uint8)


@pytest.fixture(scope='module')
def cover(tmp_path_factory):
    path = str(tmp_path_factory.mktemp('adaptive') / 'cover.png')
    Image.fromarray(_half_smooth_half_textured()).save(path)
    return path


class TestTrellisCode:
    @pytest.mark.parametrize('height,width,blocks', [(3, 2, 6), (4, 3, 5), (3, 4, 4)])
    def test_finds_the_cheapest_solution(self, height, width, blocks):
        rng = np.random.default_rng(height * 100 + width)
        length = width * blocks
        for _ in range(8):
            cover_bits = rng.integers(0, 2, (1, length), dtype=np.uint8)
            costs = (rng.random((1, length)) + 0.01).astype(np.float32)
            message = rng.integers(0, 2, (1, blocks), dtype=np.uint8)
            stego = ad.stc_embed(cover_bits, costs, message, width, height)
            assert (ad.stc_extract(stego, width, height) == message).all()

            def cost_of(bits):
                return float(costs[0][np.asarray(bits, dtype=np.uint8) != cover_bits[0]].sum())

            best = min(cost_of(c) for c in itertools.product((0, 1), repeat=length)
                       if (ad.stc_extract(np.array([c], dtype=np.uint8), width, height) == message).all())
            assert cost_of(stego[0]) == pytest.approx(best, abs=1e-4)

    @pytest.mark.parametrize('width', [2, 3, 7, 16, 32])
    def test_round_trip_and_efficiency(self, width):
        rng = np.random.default_rng(width)
        chunks, length = 12, ad.CHUNK_BITS * width
        cover_bits = rng.integers(0, 2, (chunks, length), dtype=np.uint8)
        message = rng.integers(0, 2, (chunks, ad.CHUNK_BITS), dtype=np.uint8)
        stego = ad.stc_embed(cover_bits, np.ones((chunks, length), np.float32), message, width)
        assert (ad.stc_extract(stego, width) == message).all()
        # Writing bits directly changes one value per two bits.
        assert message.size / np.count_nonzero(stego != cover_bits) > 3.5

    def test_avoids_expensive_positions(self):
        rng = np.random.default_rng(1)
        width, length = 4, ad.CHUNK_BITS * 4
        cover_bits = rng.integers(0, 2, (4, length), dtype=np.uint8)
        costs = np.where(np.arange(length) % 2 == 0, 1.0, 1000.0).astype(np.float32)[None].repeat(4, 0)
        message = rng.integers(0, 2, (4, ad.CHUNK_BITS), dtype=np.uint8)
        changed = ad.stc_embed(cover_bits, costs, message, width) != cover_bits
        assert changed[:, 1::2].sum() <= 0.02 * changed.sum()

    def test_code_table_is_frozen(self):
        # These columns define the format. If this fails, old images no
        # longer extract: restore the table instead of updating the hash.
        assert sorted(ad._COLUMNS) == list(range(ad.MIN_WIDTH, ad.MAX_WIDTH + 1))
        assert ad.CONSTRAINT_HEIGHT == 7 and ad.CHUNK_BITS == 256
        table = repr(sorted(ad._COLUMNS.items())).encode()
        assert hashlib.sha256(table).hexdigest() == TABLE_SHA256
        for width, cols in ad._COLUMNS.items():
            assert len(cols) == width
            assert all(c & 1 and c >> 6 == 1 for c in cols)


TABLE_SHA256 = 'd140cd2e80443ea5447b705b472d09e5d1a84e19dd9021948953785efd2ad3ef'


class TestHillCosts:
    def test_texture_is_cheap_and_smooth_is_expensive(self):
        costs = ad.hill_costs(_half_smooth_half_textured())
        w = costs.shape[1]
        assert np.median(costs[:, :w // 2 - 16]) > 10 * np.median(costs[:, w // 2 + 16:])
        assert costs.max() <= ad.WET_COST and costs.min() > 0

    def test_flat_image_costs_are_finite(self):
        costs = ad.hill_costs(np.full((32, 32, 3), 200, np.uint8))
        assert np.isfinite(costs).all() and (costs == ad.WET_COST).all()


class TestAdaptiveEmbedder:
    def test_text_round_trip(self, cover, tmp_path):
        out = str(tmp_path / 'out.png')
        ok, msg, stats = AdaptiveStegEmbedder().embed_data(cover, 'meet at noon ☕', out, password='pw')
        assert ok, msg
        assert stats['encrypted'] and stats['values_changed'] > 0
        assert AdaptiveStegEmbedder().extract_data(out, 'pw') == (True, 'Successfully extracted 16 bytes',
                                                                 'meet at noon ☕')

    @pytest.mark.parametrize('fraction', [0.01, 0.2, 1.0])
    def test_file_round_trip_up_to_capacity(self, cover, tmp_path, fraction):
        emb = AdaptiveStegEmbedder()
        capacity = emb.calculate_capacity(Image.open(cover))
        overhead = sp.encoded_size(sp.Payload(sp.KIND_FILE, b'', 'a.bin'), 'pw')
        blob = os.urandom(max(1, int((capacity - overhead) * fraction)))
        out = str(tmp_path / 'out.png')
        ok, msg, _ = emb.embed_data(cover, sp.Payload(sp.KIND_FILE, blob, 'a.bin'), out, password='pw')
        assert ok, msg
        ok, msg, payload = emb.extract_payload(out, 'pw')
        assert ok, msg
        assert payload.data == blob and payload.filename == 'a.bin'

    def test_one_byte_over_capacity_is_refused(self, cover, tmp_path):
        emb = AdaptiveStegEmbedder()
        capacity = emb.calculate_capacity(Image.open(cover))
        overhead = sp.encoded_size(sp.Payload(sp.KIND_FILE, b'', 'a.bin'), 'pw')
        blob = sp.Payload(sp.KIND_FILE, os.urandom(capacity - overhead + 1), 'a.bin')
        ok, msg, _ = emb.embed_data(cover, blob, str(tmp_path / 'out.png'), password='pw')
        assert not ok and 'too large' in msg
        assert not os.path.exists(tmp_path / 'out.png')

    def test_password_is_required(self, cover, tmp_path):
        ok, msg, _ = AdaptiveStegEmbedder().embed_data(cover, 'x', str(tmp_path / 'o.png'))
        assert not ok and 'needs a password' in msg
        assert not AdaptiveStegEmbedder().extract_payload(cover)[0]

    def test_wrong_password_and_clean_image_look_the_same(self, cover, tmp_path):
        out = str(tmp_path / 'out.png')
        assert AdaptiveStegEmbedder().embed_data(cover, 'secret', out, password='right')[0]
        wrong = AdaptiveStegEmbedder().extract_payload(out, 'wrong')
        clean = AdaptiveStegEmbedder().extract_payload(cover, 'right')
        assert not wrong[0] and not clean[0]
        assert wrong[1] == clean[1] == sp.not_found_message('x')

    def test_other_methods_cannot_read_it(self, cover, tmp_path):
        out = str(tmp_path / 'out.png')
        assert AdaptiveStegEmbedder().embed_data(cover, 'secret', out, password='pw')[0]
        for scatter in (False, True):
            assert not StegEmbedder().extract_payload(out, 'pw', scatter=scatter)[0]

    def test_tampering_is_detected(self, cover, tmp_path):
        out = str(tmp_path / 'out.png')
        assert AdaptiveStegEmbedder().embed_data(cover, 'x' * 3000, out, password='pw')[0]
        pixels = np.array(Image.open(out))
        pixels[40:200, 200:360] ^= 1
        Image.fromarray(pixels).save(out)
        ok, msg, _ = AdaptiveStegEmbedder().extract_payload(out, 'pw')
        assert not ok and ('damaged' in msg or 'No hidden data' in msg)

    def test_changes_are_plus_or_minus_one_and_avoid_smooth_areas(self, cover, tmp_path):
        emb = AdaptiveStegEmbedder()
        blob = sp.Payload(sp.KIND_FILE, os.urandom(3000), 'a.bin')
        out = str(tmp_path / 'out.png')
        ok, _, stats = emb.embed_data(cover, blob, out, password='pw')
        assert ok
        before = np.asarray(Image.open(cover)).astype(int)
        diff = np.asarray(Image.open(out)).astype(int) - before
        assert set(np.unique(diff)) <= {-1, 0, 1}
        changed = diff != 0
        assert changed.sum() == stats['values_changed']
        smooth_half = changed[:, :changed.shape[1] // 2].sum()
        assert smooth_half <= 0.05 * changed.sum()

    def test_fewer_changes_than_lsb_matching(self, cover, tmp_path):
        blob = sp.Payload(sp.KIND_FILE, os.urandom(3000), 'a.bin')
        a, m = str(tmp_path / 'a.png'), str(tmp_path / 'm.png')
        ok, _, stats = AdaptiveStegEmbedder().embed_data(cover, blob, a, password='pw')
        assert ok and StegEmbedder().embed_data(cover, blob, m, password='pw', matching=True)[0]
        before = np.asarray(Image.open(cover))
        matching_changes = np.count_nonzero(np.asarray(Image.open(m)) != before)
        assert stats['values_changed'] < 0.6 * matching_changes

    def test_two_runs_differ(self, cover, tmp_path):
        a, b = str(tmp_path / 'a.png'), str(tmp_path / 'b.png')
        assert AdaptiveStegEmbedder().embed_data(cover, 'same', a, password='pw')[0]
        assert AdaptiveStegEmbedder().embed_data(cover, 'same', b, password='pw')[0]
        assert open(a, 'rb').read() != open(b, 'rb').read()

    def test_rgba_and_flat_images(self, tmp_path):
        rgba = np.dstack([_half_smooth_half_textured(2, (96, 128)), np.full((96, 128), 255, np.uint8)])
        for name, array, mode in (('rgba', rgba, 'RGBA'), ('flat', np.full((96, 96, 3), 255, np.uint8), 'RGB')):
            src, out = str(tmp_path / f'{name}.png'), str(tmp_path / f'{name}_out.png')
            Image.fromarray(array, mode).save(src)
            ok, msg, _ = AdaptiveStegEmbedder().embed_data(src, 'edge case', out, password='pw')
            assert ok, msg
            assert AdaptiveStegEmbedder().extract_data(out, 'pw')[2] == 'edge case'
            assert Image.open(out).mode == mode

    def test_tiny_image(self, tmp_path):
        src = str(tmp_path / 't.png')
        Image.new('RGB', (8, 8)).save(src)
        ok, msg, _ = AdaptiveStegEmbedder().embed_data(src, 'x', str(tmp_path / 'o.png'), password='pw')
        assert not ok and 'too large' in msg
        assert not AdaptiveStegEmbedder().extract_payload(src, 'pw')[0]

    def test_structural_detectors_do_not_see_it(self, tmp_path):
        rng = np.random.default_rng(42)
        yy, xx = np.mgrid[0:256, 0:320]
        base = np.stack([80 + 0.3 * xx, 60 + 0.4 * yy, 120 + 0.1 * (xx + yy)], -1)
        src, out = str(tmp_path / 'c.png'), str(tmp_path / 'o.png')
        Image.fromarray(np.clip(base + rng.normal(0, 3, base.shape), 0, 255).astype(np.uint8)).save(src)
        emb = AdaptiveStegEmbedder()
        blob = sp.Payload(sp.KIND_FILE, os.urandom(emb.calculate_capacity(Image.open(src)) // 2), 'a.bin')
        assert emb.embed_data(src, blob, out, password='pw')[0]
        suspicious, _, results = rat_finder.analyze_image(out, 'medium')
        assert not suspicious, {k: v['suspicious'] for k, v in results.items()}


class TestCli:
    def test_hide_and_extract(self, cover, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv('TWOPAC_PASSWORD', 'pw')
        out = str(tmp_path / 'out.png')
        assert twopac_cli.main(['hide', '--image', cover, '--data', 'adaptive cli', '--adaptive',
                                '--password', '--output', out]) == 0
        capsys.readouterr()
        assert twopac_cli.main(['extract', '--image', out, '--adaptive', '--password']) == 0
        assert capsys.readouterr().out.strip() == 'adaptive cli'

    def test_needs_a_password(self, cover, tmp_path, capsys):
        out = str(tmp_path / 'out.png')
        assert twopac_cli.main(['hide', '--image', cover, '--data', 'x', '--adaptive', '--output', out]) == 1
        assert 'needs a password' in capsys.readouterr().out

    @pytest.mark.parametrize('extra', [['--scatter'], ['--matching'], ['--bits', '2'], ['--dct']])
    def test_method_switches_do_not_mix(self, cover, tmp_path, extra, capsys):
        with pytest.raises(SystemExit) as err:
            twopac_cli.main(['hide', '--image', cover, '--data', 'x', '--adaptive', '--password', 'pw',
                             '--output', str(tmp_path / 'o.png')] + extra)
        assert err.value.code == 2
        assert 'adaptive' in capsys.readouterr().err
