"""RAT Finder: known-tool signatures and the 2PAC DCT lattice detector."""

import os

import numpy as np
import pytest
from PIL import Image
from scipy.ndimage import gaussian_filter

import rat_finder
import stego_payload as sp
from dct_steg import DctStegEmbedder
from rdh_embedder import RdhEmbedder
from steg_embedder import StegEmbedder

TEXT = 'meet me at the usual place at noon'


def _photo_like(seed, size=(256, 320)):
    """Smooth structure plus sensor-like noise, the way a camera image looks."""
    rng = np.random.default_rng(seed)
    base = gaussian_filter(rng.normal(0, 1, size + (3,)), sigma=(6, 6, 0)) * 400 + 128
    return np.clip(base + rng.normal(0, 2.5, size + (3,)), 0, 255).astype(np.uint8)


@pytest.fixture(scope='module')
def cover(tmp_path_factory):
    path = str(tmp_path_factory.mktemp('sig') / 'cover.png')
    Image.fromarray(_photo_like(11)).save(path)
    return path


def _signatures(path):
    suspicious, confidence, details = rat_finder.check_tool_signatures(path)
    assert 'error' not in details, details
    return suspicious, details['signatures']


class TestTwoPacMarkers:
    def test_clean_cover_has_no_signature(self, cover):
        assert _signatures(cover) == (False, [])

    @pytest.mark.parametrize('bits', [1, 2, 3, 4])
    @pytest.mark.parametrize('scatter', [False, True])
    def test_lsb_payload_without_password_is_identified(self, cover, tmp_path, bits, scatter):
        out = str(tmp_path / 'out.png')
        assert StegEmbedder().embed_data(cover, TEXT, out, bits_per_channel=bits, scatter=scatter)[0]
        found, names = _signatures(out)
        assert found
        assert len(names) == 1 and f'{bits} bit(s)/channel' in names[0]
        assert ('scattered' in names[0]) == scatter
        assert f'unencrypted text, {len(TEXT)} bytes' in names[0]

    def test_rgba_payload_is_identified(self, tmp_path):
        rgba = np.dstack([_photo_like(3), np.full((256, 320), 255, np.uint8)])
        src, out = str(tmp_path / 'a.png'), str(tmp_path / 'b.png')
        Image.fromarray(rgba, 'RGBA').save(src)
        assert StegEmbedder().embed_data(src, TEXT, out)[0]
        assert _signatures(out)[0]

    @pytest.mark.parametrize('bits,scatter,matching', [(1, False, False), (1, True, False),
                                                       (3, False, False), (1, False, True)])
    def test_password_protected_lsb_payload_has_no_signature(self, cover, tmp_path, bits, scatter, matching):
        out = str(tmp_path / 'out.png')
        assert StegEmbedder().embed_data(cover, TEXT, out, password='pw', bits_per_channel=bits,
                                         scatter=scatter, matching=matching)[0]
        assert _signatures(out) == (False, [])

    def test_legacy_xor_payload_is_identified(self, cover, tmp_path):
        from tests.test_steg_embedder import _legacy_embed
        out = str(tmp_path / 'old.png')
        _legacy_embed(cover, out, 'legacy secret', 'pw')
        found, names = _signatures(out)
        assert found and 'legacy XOR' in names[0]

    def test_file_payload_is_identified(self, cover, tmp_path):
        out = str(tmp_path / 'out.png')
        payload = sp.Payload(sp.KIND_FILE, os.urandom(100), 'a.bin')
        assert StegEmbedder().embed_data(cover, payload, out)[0]
        assert 'unencrypted file' in _signatures(out)[1][0]

    def test_dct_payload_without_password_is_identified(self, cover, tmp_path):
        out = str(tmp_path / 'out.png')
        assert DctStegEmbedder().embed_data(cover, TEXT, out)[0]
        found, names = _signatures(out)
        assert found and names[0].startswith('2PAC DCT payload: unencrypted text')

    def test_rdh_image_is_identified_even_with_password(self, cover, tmp_path):
        out = str(tmp_path / 'out.png')
        assert RdhEmbedder().embed_data(cover, TEXT, out, password='pw')[0]
        found, names = _signatures(out)
        assert found and 'reversible' in names[0]

    def test_scatter_probe_is_skipped_on_large_images(self, cover, tmp_path, monkeypatch):
        out = str(tmp_path / 'out.png')
        assert StegEmbedder().embed_data(cover, TEXT, out, scatter=True)[0]
        monkeypatch.setattr(rat_finder, 'MAX_SCATTER_PROBE_VALUES', 1000)
        suspicious, _, details = rat_finder.check_tool_signatures(out)
        assert not suspicious and 'skipped' in details['note']


def _write_lsb(path, message, bitorder='big', channels=(0, 1, 2), seed=5):
    rgb = _photo_like(seed)
    bits = np.unpackbits(np.frombuffer(message, dtype=np.uint8), bitorder=bitorder)
    plane = rgb[..., list(channels)].reshape(-1)
    plane[:bits.size] = (plane[:bits.size] & 0xFE) | bits
    rgb[..., list(channels)] = plane.reshape(rgb.shape[0], rgb.shape[1], len(channels))
    Image.fromarray(rgb).save(path)


class TestNaiveLsbText:
    @pytest.mark.parametrize('bitorder', ['big', 'little'])
    @pytest.mark.parametrize('channels', [(0, 1, 2), (2, 1, 0), (0,), (2,)])
    def test_plain_text_in_lsb_plane(self, tmp_path, bitorder, channels):
        path = str(tmp_path / 'n.png')
        _write_lsb(path, b'The vault code is 4417, do not share it.\x00', bitorder, channels)
        suspicious, _, details = rat_finder.check_tool_signatures(path)
        assert suspicious
        assert details['lsb_text_preview'] == 'The vault code is 4417, do not share it.'

    def test_short_length_prefixed_message(self, tmp_path):
        path = str(tmp_path / 'n.png')
        _write_lsb(path, b'11:hello world')
        suspicious, _, details = rat_finder.check_tool_signatures(path)
        assert suspicious and details['lsb_text_preview'].startswith('11:hello world')

    def test_preview_has_no_control_characters(self, tmp_path):
        path = str(tmp_path / 'n.png')
        _write_lsb(path, b'line one\r\nline two\ttabbed and some more text\x00')
        preview = rat_finder.check_tool_signatures(path)[2]['lsb_text_preview']
        assert preview == 'line one line two tabbed and some more text'

    def test_short_text_alone_is_not_enough(self, tmp_path):
        path = str(tmp_path / 'n.png')
        _write_lsb(path, b'hello world\x00')
        assert not rat_finder.check_tool_signatures(path)[0]

    @pytest.mark.parametrize('pattern', ['flat', 'checker', 'stripes', 'ramp'])
    def test_synthetic_patterns_are_not_text(self, tmp_path, pattern):
        y, x = np.mgrid[0:128, 0:256]
        plane = {'flat': np.full((128, 256), 85), 'checker': (x + y) % 2 * 255,
                 'stripes': x % 8 * 30, 'ramp': x}[pattern]
        path = str(tmp_path / 'p.png')
        Image.fromarray(np.dstack([plane] * 3).astype(np.uint8)).save(path)
        suspicious, _, details = rat_finder.check_tool_signatures(path)
        assert not suspicious, details
        assert not rat_finder.check_dct_lattice(path)[0]

    def test_repeating_printable_bytes_are_not_text(self, tmp_path):
        # 01010101 in every LSB byte reads as 'UUUU...': printable, not text.
        path = str(tmp_path / 'u.png')
        _write_lsb(path, b'U' * 96)
        assert not rat_finder.check_tool_signatures(path)[0]


class TestDctLattice:
    def test_clean_cover(self, cover):
        suspicious, confidence, details = rat_finder.check_dct_lattice(cover)
        assert not suspicious and confidence == 0 and 'error' not in details

    @pytest.mark.parametrize('password', [None, 'pw'])
    @pytest.mark.parametrize('size', [40, 300])
    def test_dct_payload_is_detected_with_or_without_password(self, cover, tmp_path, password, size):
        out = str(tmp_path / 'out.png')
        payload = sp.Payload(sp.KIND_FILE, os.urandom(size), 'a.bin')
        ok, _, stats = DctStegEmbedder().embed_data(cover, payload, out, password=password)
        assert ok
        suspicious, confidence, details = rat_finder.check_dct_lattice(out)
        assert suspicious and confidence >= 90
        # The estimate brackets the true size (the run can spill a little
        # past the end, and the last bits can miss the tolerance).
        assert 0.8 * stats['blocks_used'] <= details['payload_blocks'] <= 1.6 * stats['blocks_used']

    def test_detected_after_jpeg_resave(self, cover, tmp_path):
        out, jpg = str(tmp_path / 'out.png'), str(tmp_path / 'out.jpg')
        assert DctStegEmbedder().embed_data(cover, 'x' * 400, out, password='pw')[0]
        Image.open(out).save(jpg, quality=95)
        assert rat_finder.check_dct_lattice(jpg)[0]

    @pytest.mark.parametrize('quality', [30, 50, 55, 57, 59, 62, 75, 86, 90, 95, 100])
    def test_clean_jpeg_is_not_flagged(self, tmp_path, quality):
        # Qualities around 55-62 quantise these coefficients with steps of
        # 11-14, the nearest a standard JPEG gets to the lattice.
        for seed in (1, 2):
            jpg = str(tmp_path / f'{seed}.jpg')
            Image.fromarray(_photo_like(seed)).save(jpg, quality=quality)
            assert not rat_finder.check_dct_lattice(jpg)[0]
            png = str(tmp_path / f'{seed}.png')
            Image.open(jpg).save(png)
            assert not rat_finder.check_dct_lattice(png)[0]
            twice = str(tmp_path / f'{seed}b.jpg')
            Image.open(jpg).save(twice, quality=95)
            assert not rat_finder.check_dct_lattice(twice)[0]

    def test_lattice_without_data_is_not_flagged(self, tmp_path):
        # Every coefficient on the lattice but nearly all bits zero, as a
        # smooth image quantised with step 12 everywhere would be.
        import dct_steg
        rgb = np.full((128, 128, 3), 128.0)
        basis = DctStegEmbedder._basis()
        rng = np.random.default_rng(0)
        for by in range(16):
            for bx in range(16):
                k = np.where(rng.random(3) < 0.2, 2, 0) * rng.choice([-1, 1], 3)
                rgb[by * 8:by * 8 + 8, bx * 8:bx * 8 + 8] += np.einsum('p,pij->ij', k * dct_steg._HALF, basis)[..., None]
        path = str(tmp_path / 'q12.png')
        Image.fromarray(np.clip(np.round(rgb), 0, 255).astype(np.uint8)).save(path)
        suspicious, _, details = rat_finder.check_dct_lattice(path)
        assert not suspicious and 'do not look like data' in details['note']

    def test_tiny_image(self, tmp_path):
        path = str(tmp_path / 't.png')
        Image.new('RGB', (5, 5)).save(path)
        assert not rat_finder.check_dct_lattice(path)[0]
        assert not rat_finder.check_tool_signatures(path)[0]

    def test_non_rgb_modes_do_not_error(self, tmp_path):
        for mode in ('L', 'P', 'LA', 'CMYK', 'I;16'):
            path = str(tmp_path / f"{mode.replace(';', '')}.{'tif' if mode in ('CMYK', 'I;16') else 'png'}")
            Image.new(mode, (64, 64)).save(path)
            for check in (rat_finder.check_tool_signatures, rat_finder.check_dct_lattice):
                suspicious, _, details = check(path)
                assert not suspicious and 'error' not in details, (mode, details)


class TestVerdict:
    def test_signature_alone_makes_the_verdict(self, cover, tmp_path):
        # A dozen bytes is far below what the statistical tests can see.
        out = str(tmp_path / 'out.png')
        assert StegEmbedder().embed_data(cover, 'hi', out)[0]
        suspicious, confidence, results = rat_finder.analyze_image(out, 'low')
        assert suspicious and confidence >= 95
        assert results['tool_signature_analysis']['suspicious']
        assert not results['weighted_stego_analysis']['suspicious']

    def test_dct_payload_with_password_makes_the_verdict(self, cover, tmp_path):
        out = str(tmp_path / 'out.png')
        assert DctStegEmbedder().embed_data(cover, TEXT, out, password='pw')[0]
        suspicious, _, results = rat_finder.analyze_image(out, 'low')
        assert suspicious and results['dct_lattice_analysis']['suspicious']
        assert not results['tool_signature_analysis']['suspicious']

    def test_clean_cover_verdict_unchanged(self, cover):
        suspicious, _, results = rat_finder.analyze_image(cover, 'high')
        assert not results['tool_signature_analysis']['suspicious']
        assert not results['dct_lattice_analysis']['suspicious']


class TestGreyscale:
    """Greyscale photos stay greyscale, and the signature check still reads them."""

    @pytest.fixture
    def grey(self, tmp_path):
        rng = np.random.default_rng(3)
        g = (np.add.outer(np.arange(128), np.arange(128)) + rng.integers(0, 24, (128, 128)))
        path = str(tmp_path / 'grey.png')
        Image.fromarray(np.clip(g, 0, 255).astype(np.uint8), 'L').save(path)
        return path

    def test_open_payload_found_in_greyscale(self, grey, tmp_path):
        out = str(tmp_path / 'out.png')
        assert StegEmbedder().embed_data(grey, 'grey message', out)[0]
        with Image.open(out) as img:
            assert img.mode == 'L'
        suspicious, _, details = rat_finder.check_tool_signatures(out)
        assert suspicious and any('2PAC LSB payload' in s for s in details['signatures'])

    def test_adaptive_round_trip_in_greyscale(self, grey, tmp_path):
        from adaptive_steg import AdaptiveStegEmbedder
        out = str(tmp_path / 'out.png')
        emb = AdaptiveStegEmbedder()
        assert emb.embed_data(grey, 'grey adaptive', out, password='pw')[0]
        with Image.open(out) as img:
            assert img.mode == 'L'
        ok, _, text = emb.extract_data(out, password='pw')
        assert ok and text == 'grey adaptive'
        assert not rat_finder.check_tool_signatures(out)[0]
