"""Tests for the keyed payload format, file payloads and compression."""

import hashlib
import os
import struct
import sys
import zlib

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import stego_payload as sp  # noqa: E402
from dct_steg import DctStegEmbedder  # noqa: E402
from rdh_embedder import RdhEmbedder  # noqa: E402
from steg_embedder import StegEmbedder  # noqa: E402


@pytest.fixture
def cover(tmp_path):
    """A photo-like cover (smooth + noise), big enough for every method."""
    rng = np.random.default_rng(11)
    y, x = np.mgrid[0:384, 0:512]
    base = 110 + 50 * np.sin(x / 80.0) + 30 * np.cos(y / 60.0)
    arr = np.clip(base[..., None] + rng.normal(0, 2, (384, 512, 3)), 0, 255).astype(np.uint8)
    path = str(tmp_path / 'cover.png')
    Image.fromarray(arr).save(path)
    return path


def _lsb_stream(path, n_bytes, k=1):
    flat = np.array(Image.open(path)).reshape(-1)
    return np.packbits(StegEmbedder._read_bits(flat, None, n_bytes * 8, k)).tobytes()


METHODS = [
    ('lsb', StegEmbedder, {}),
    ('lsb-scatter', StegEmbedder, {'scatter': True}),
    ('lsb-3bit', StegEmbedder, {'bits_per_channel': 3}),
    ('lsb-matching', StegEmbedder, {'matching': True}),
    ('dct', DctStegEmbedder, {}),
    ('rdh', RdhEmbedder, {}),
]


def _extract_kwargs(kw):
    return {k: v for k, v in kw.items() if k != 'matching'}


class TestKeyedFormat:
    @pytest.mark.parametrize('name,cls,kw', METHODS, ids=[m[0] for m in METHODS])
    def test_round_trip_and_wrong_password(self, cover, tmp_path, name, cls, kw):
        out = str(tmp_path / 'out.png')
        emb = cls()
        ok, msg, stats = emb.embed_data(cover, 'the eagle lands at dawn', out, password='pw', **kw)
        assert ok, msg
        assert stats['encrypted']
        ex = _extract_kwargs(kw)
        assert emb.extract_data(out, password='pw', **ex) == (True, 'Successfully extracted 23 bytes',
                                                               'the eagle lands at dawn')
        for bad in ('wrong', None):
            ok, msg, text = emb.extract_data(out, password=bad, **ex)
            assert not ok and text == ''
            assert 'no hidden data' in msg.lower()

    @pytest.mark.parametrize('k', [1, 2, 3, 4])
    def test_no_marker_in_protected_lsb_payload(self, cover, tmp_path, k):
        """Without the password nothing identifies the payload: no magic, no length."""
        out = str(tmp_path / 'out.png')
        emb = StegEmbedder()
        assert emb.embed_data(cover, 'secret', out, password='pw', bits_per_channel=k)[0]
        head = _lsb_stream(out, 64, k)
        assert b'2PAC' not in head
        # The open format, by contrast, announces itself
        assert emb.embed_data(cover, 'secret', out, bits_per_channel=k)[0]
        assert _lsb_stream(out, 64, k).startswith(b'2PAC')

    def test_no_marker_in_protected_dct_payload(self, cover, tmp_path):
        out = str(tmp_path / 'out.png')
        emb = DctStegEmbedder()
        assert emb.embed_data(cover, 'secret', out, password='pw')[0]
        ok, msg, _ = emb.extract_data(out)
        assert not ok and 'no hidden data' in msg.lower()

    def test_salt_is_fresh_for_every_image(self, cover, tmp_path):
        a, b = str(tmp_path / 'a.png'), str(tmp_path / 'b.png')
        emb = StegEmbedder()
        emb.embed_data(cover, 'same text', a, password='same pw')
        emb.embed_data(cover, 'same text', b, password='same pw')
        assert _lsb_stream(a, 16) != _lsb_stream(b, 16)
        assert _lsb_stream(a, 80) != _lsb_stream(b, 80)

    def test_scatter_order_is_unique_per_image(self, cover, tmp_path):
        """The old order depended only on the password, so it could be
        precomputed. Now the same password scatters differently every time."""
        emb = StegEmbedder()
        original = np.array(Image.open(cover)).reshape(-1).astype(int)
        touched = []
        for name in ('a.png', 'b.png'):
            out = str(tmp_path / name)
            assert emb.embed_data(cover, 'x' * 400, out, password='same pw', scatter=True)[0]
            changed = np.flatnonzero(np.array(Image.open(out)).reshape(-1).astype(int) != original)
            touched.append(set(changed[changed >= 128].tolist()))
        overlap = len(touched[0] & touched[1]) / max(1, min(map(len, touched)))
        assert overlap < 0.2

    def test_scatter_setting_must_match(self, cover, tmp_path):
        out = str(tmp_path / 'out.png')
        emb = StegEmbedder()
        emb.embed_data(cover, 'secret', out, password='pw', scatter=True)
        assert not emb.extract_data(out, password='pw', scatter=False)[0]
        assert emb.extract_data(out, password='pw', scatter=True)[0]

    def test_payload_is_bound_to_its_method(self):
        """A ciphertext lifted from one method does not open under another."""
        framed = sp.build(b'2PAC', 'secret', 'pw')
        key, _ = sp.keyed_derive('pw', framed.head)
        assert sp.keyed_open_header(b'2PAC', key, framed.tail[:sp.KEYED_HEADER]) > 0
        with pytest.raises(sp.PayloadError):
            sp.keyed_open_header(b'DPAC', key, framed.tail[:sp.KEYED_HEADER])

    def test_tampering_is_detected(self, cover, tmp_path):
        out = str(tmp_path / 'out.png')
        emb = StegEmbedder()
        emb.embed_data(cover, 'pay Alice 10 dollars', out, password='pw')
        arr = np.array(Image.open(out))
        arr.reshape(-1)[128 + 160 + 40] ^= 1      # one bit inside the encrypted body
        Image.fromarray(arr).save(out)
        ok, msg, text = emb.extract_data(out, password='pw')
        assert not ok and text == '' and 'damaged' in msg.lower()

    def test_overhead_constant_matches_reality(self):
        framed = sp.build(b'2PAC', sp.Payload(sp.KIND_FILE, os.urandom(100), 'r'), 'pw')
        packed = len(sp.pack(sp.Payload(sp.KIND_FILE, b'\x00' * 0, 'r'))) + 100
        assert len(framed.stream) == sp.KEYED_OVERHEAD + packed


class TestLegacyEnvelope:
    def test_flag2_envelope_still_extracts(self, cover, tmp_path):
        """Images written by pre-release builds (marker + AES-GCM envelope)."""
        body = sp.encrypt('old envelope'.encode(), 'pw')
        framed = b'2PAC' + bytes([sp.FLAG_AEAD]) + struct.pack('<I', len(body)) + hashlib.md5(body).digest()[:8] + body
        arr = np.array(Image.open(cover))
        flat = arr.reshape(-1)
        bits = np.unpackbits(np.frombuffer(framed, dtype=np.uint8))
        flat[:bits.size] = (flat[:bits.size] & 0xFE) | bits
        out = str(tmp_path / 'old.png')
        Image.fromarray(arr).save(out)
        assert StegEmbedder().extract_data(out, password='pw') == (
            True, 'Successfully extracted 12 bytes', 'old envelope')
        assert not StegEmbedder().extract_data(out, password='nope')[0]


class TestFilePayloads:
    @pytest.mark.parametrize('password', [None, 'pw'])
    @pytest.mark.parametrize('name,cls,kw', METHODS, ids=[m[0] for m in METHODS])
    def test_file_round_trip(self, cover, tmp_path, name, cls, kw, password):
        blob = bytes(range(0, 256, 16)) + os.urandom(24)
        src = tmp_path / 'notes.bin'
        src.write_bytes(blob)
        out = str(tmp_path / 'out.png')
        emb = cls()
        ok, msg, stats = emb.embed_data(cover, sp.Payload.from_file(str(src)), out, password=password, **kw)
        assert ok, msg
        assert stats.get('kind', 'file') == 'file'
        ok, msg, payload = emb.extract_payload(out, password=password, **_extract_kwargs(kw))
        assert ok, msg
        assert payload.is_file and payload.data == blob and payload.filename == 'notes.bin'
        assert "file 'notes.bin'" in msg
        # the text-only API reports the file but returns no text
        ok, msg, text = emb.extract_data(out, password=password, **_extract_kwargs(kw))
        assert ok and text == '' and 'notes.bin' in msg

    def test_compressible_data_takes_less_room(self):
        text = 'the same sentence again and again. ' * 200
        assert sp.encoded_size(text, 'pw') < len(text) // 10
        assert sp.unpack(sp.pack(sp.Payload.from_text(text))).text == text

    def test_incompressible_data_is_stored_as_is(self):
        blob = os.urandom(500)
        packed = sp.pack(sp.Payload(sp.KIND_FILE, blob, 'r.bin'))
        assert packed.endswith(blob)
        assert sp.unpack(packed).data == blob

    def test_decompression_bomb_refused(self, monkeypatch):
        monkeypatch.setattr(sp, 'MAX_DECOMPRESSED', 100_000)
        bomb = bytes([sp.KIND_TEXT, 1]) + zlib.compress(b'\x00' * 5_000_000, 9)
        assert len(bomb) < 10_000
        with pytest.raises(sp.PayloadError, match='limit'):
            sp.unpack(bomb)

    @pytest.mark.parametrize('hostile,expected', [
        ('../../etc/passwd', 'passwd'),
        ('..\\..\\windows\\system.ini', 'system.ini'),
        ('/abs/path/x.txt', 'x.txt'),
        ('..', 'extracted.bin'),
        ('', 'extracted.bin'),
        ('a\x00b.txt', 'ab.txt'),
    ])
    def test_embedded_file_name_cannot_carry_a_path(self, hostile, expected):
        assert sp.safe_filename(hostile) == expected
        raw = hostile.encode()
        blob = bytes([sp.KIND_FILE, 0, len(raw)]) + raw + b'data'
        assert sp.unpack(blob).filename == expected

    @pytest.mark.parametrize('blob', [b'', b'\x09\x00x', b'\x00\x07x', b'\x01\x00\x05ab', b'\x00\x01not-zlib'])
    def test_damaged_container_raises_payload_error(self, blob):
        with pytest.raises(sp.PayloadError):
            sp.unpack(blob)

    def test_unencrypted_file_refused_when_password_given(self, cover, tmp_path):
        out = str(tmp_path / 'out.png')
        emb = StegEmbedder()
        emb.embed_data(cover, sp.Payload(sp.KIND_FILE, b'forged', 'f.txt'), out)
        ok, msg, payload = emb.extract_payload(out, password='shared')
        assert not ok and payload is None and 'NOT encrypted' in msg


class TestCli:
    """The 2pac command: files, --save, overwrite protection, upgrade."""

    @pytest.fixture
    def cli(self, monkeypatch):
        import twopac_cli
        monkeypatch.setenv('TWOPAC_PASSWORD', 'hunter2')
        return twopac_cli.main

    def test_hide_and_save_file(self, cli, cover, tmp_path, capsys):
        src = tmp_path / 'report.bin'
        src.write_bytes(os.urandom(300))
        out, back = str(tmp_path / 'out.png'), str(tmp_path / 'back.bin')
        assert cli(['hide', '--image', cover, '--file', str(src), '--password', '--output', out]) == 0
        # a file is never dumped to the terminal
        assert cli(['extract', '--image', out, '--password']) == 1
        assert '--save' in capsys.readouterr().err
        assert cli(['extract', '--image', out, '--password', '--save', back]) == 0
        assert open(back, 'rb').read() == src.read_bytes()

    def test_refuses_to_overwrite_without_force(self, cli, cover, tmp_path):
        out = tmp_path / 'out.png'
        out.write_bytes(b'precious')
        assert cli(['hide', '--image', cover, '--data', 'x', '--output', str(out)]) == 1
        assert out.read_bytes() == b'precious'
        assert cli(['hide', '--image', cover, '--data', 'x', '--output', str(out), '--force']) == 0
        saved = tmp_path / 'saved.txt'
        saved.write_bytes(b'precious')
        assert cli(['extract', '--image', str(out), '--save', str(saved)]) == 1
        assert saved.read_bytes() == b'precious'

    def test_extracted_text_goes_to_stdout_status_to_stderr(self, cli, cover, tmp_path, capsys):
        out = str(tmp_path / 'out.png')
        assert cli(['hide', '--image', cover, '--data', 'just the text', '--output', out]) == 0
        capsys.readouterr()
        assert cli(['extract', '--image', out]) == 0
        captured = capsys.readouterr()
        assert captured.out == 'just the text\n'
        assert 'Successfully extracted' in captured.err

    @pytest.mark.parametrize('scatter', [False, True])
    def test_upgrade_replaces_and_scrubs_legacy_payload(self, cli, cover, tmp_path, scatter, capsys):
        from tests.test_steg_embedder import _legacy_embed
        old, new = str(tmp_path / 'old.png'), str(tmp_path / 'new.png')
        _legacy_embed(cover, old, 'old xor secret ' * 20, password='hunter2', scatter=scatter)
        flags = ['--scatter'] if scatter else []
        assert cli(['upgrade', '--image', old, '--password', '--output', new] + flags) == 0
        capsys.readouterr()
        assert cli(['extract', '--image', new, '--password'] + flags) == 0
        captured = capsys.readouterr()
        assert captured.out == 'old xor secret ' * 20 + '\n'
        assert 'WARNING' not in captured.err
        # the old payload must be gone: its marker no longer parses in the old order
        emb = StegEmbedder()
        flat = np.array(Image.open(new)).reshape(-1)
        order = emb._pixel_order(flat.size, 'hunter2', scatter)
        header = np.packbits(emb._read_bits(flat, order, sp.HEADER_BITS, 1)).tobytes()
        assert not header.startswith(b'2PAC')
