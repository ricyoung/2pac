"""Tests for the find_bad_images corruption scanner and ratfinder scan/check."""

import os
import pickle
import subprocess
import sys

import numpy as np
import pytest
from PIL import Image, ImageFile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import find_bad_images as fbi  # noqa: E402
from find_bad_images import (  # noqa: E402
    check_jpeg_structure, diagnose_image_issue, is_valid_image, process_file,
    process_images, repair_image, validate_image,
)


# --------------------------------------------------------------------------- helpers

def _noise(size=(128, 128), seed=0):
    rng = np.random.default_rng(seed)
    return Image.fromarray(rng.integers(0, 256, (size[1], size[0], 3), dtype=np.uint8))


def _truncate(path, fraction=0.5):
    data = open(path, 'rb').read()
    with open(path, 'wb') as f:
        f.write(data[:int(len(data) * fraction)])


def make_good_png(path):
    _noise().save(path)
    return str(path)


def make_good_jpeg(path, **kw):
    _noise().save(path, quality=90, **kw)
    return str(path)


def make_trunc_jpeg(path):
    make_good_jpeg(path)
    _truncate(path)
    return str(path)


def make_trunc_png(path):
    make_good_png(path)
    _truncate(path)
    return str(path)


def _scan_args(path):
    return (str(path), False, None, False, 'medium', False, False, 'medium', False, {})


def run_ratfinder(*args, cwd=REPO):
    return subprocess.run([sys.executable, os.path.join(REPO, 'ratfinder.py'), *args],
                          capture_output=True, text=True, cwd=cwd, timeout=120)


@pytest.fixture
def progress_dir(tmp_path):
    d = tmp_path / 'progress'
    d.mkdir()
    return str(d)


# --------------------------------------------------------------------------- CLI end-to-end

class TestScanCli:
    def test_clean_dir_exits_0(self, tmp_path, progress_dir):
        d = tmp_path / 'imgs'
        d.mkdir()
        make_good_png(d / 'good.png')
        make_good_jpeg(d / 'good.jpg')
        r = run_ratfinder('scan', str(d), '--no-color', '--progress-dir', progress_dir)
        assert r.returncode == 0, r.stderr
        assert 'unrecognized arguments' not in r.stderr

    def test_bad_files_exit_1_and_flags_after_subcommand(self, tmp_path, progress_dir):
        d = tmp_path / 'imgs'
        d.mkdir()
        make_good_png(d / 'good.png')
        make_trunc_jpeg(d / 'trunc.jpg')
        make_trunc_png(d / 'trunc.png')
        out = tmp_path / 'bad.txt'
        r = run_ratfinder('scan', str(d), '--no-color', '--verbose', '--formats', 'jpeg', 'png',
                          '--progress-dir', progress_dir, '--output', str(out))
        assert r.returncode == 1, r.stderr
        listed = sorted(os.path.basename(p) for p in out.read_text().split())
        assert listed == ['trunc.jpg', 'trunc.png']
        # default mode is report-only
        assert (d / 'trunc.jpg').exists()

    def test_global_flags_before_subcommand_still_work(self, tmp_path, progress_dir):
        d = tmp_path / 'imgs'
        d.mkdir()
        make_good_png(d / 'good.png')
        r = run_ratfinder('--no-color', 'scan', str(d), '--progress-dir', progress_dir)
        assert r.returncode == 0, r.stderr

    def test_delete_removes_only_bad(self, tmp_path, progress_dir):
        d = tmp_path / 'imgs'
        d.mkdir()
        make_good_png(d / 'good.png')
        make_trunc_jpeg(d / 'trunc.jpg')
        r = run_ratfinder('scan', str(d), '--no-color', '--delete', '--progress-dir', progress_dir)
        assert r.returncode == 1, r.stderr
        assert (d / 'good.png').exists()
        assert not (d / 'trunc.jpg').exists()

    def test_main_accepts_argv_and_lowercase_formats(self, tmp_path, progress_dir):
        d = tmp_path / 'imgs'
        d.mkdir()
        make_trunc_jpeg(d / 'trunc.jpg')
        assert fbi.main([str(d), '--no-color', '--formats', 'jpeg',
                         '--progress-dir', progress_dir, '--workers', '1']) == 1

    def test_invalid_resume_id_rejected(self, tmp_path, progress_dir):
        with pytest.raises(SystemExit) as exc:
            fbi.main([str(tmp_path), '--resume', '../../etc/x', '--progress-dir', progress_dir])
        assert exc.value.code == 2


class TestCheckCli:
    def test_check_valid_and_truncated(self, tmp_path):
        good = make_good_png(tmp_path / 'good.png')
        bad = make_trunc_jpeg(tmp_path / 'trunc.jpg')
        r = run_ratfinder('check', good)
        assert r.returncode == 0 and 'VALID' in r.stdout
        r = run_ratfinder('check', bad)
        assert r.returncode == 1
        assert '- truncated: File is truncated' in r.stdout
        assert "('" not in r.stdout  # no raw tuple


# --------------------------------------------------------------------------- detection

class TestDetection:
    def test_truncated_images_global_not_enabled(self):
        assert ImageFile.LOAD_TRUNCATED_IMAGES is False

    def test_truncated_jpeg_detected_without_thorough(self, tmp_path):
        p = make_trunc_jpeg(tmp_path / 'trunc.jpg')
        assert is_valid_image(p, thorough=False) is False
        assert diagnose_image_issue(p)[0] == 'truncated'

    def test_truncated_png_detected(self, tmp_path):
        assert is_valid_image(make_trunc_png(tmp_path / 't.png'), thorough=False) is False

    def test_truncated_animated_gif_detected(self, tmp_path):
        p = tmp_path / 'anim.gif'
        frames = [_noise((64, 64), seed=i).convert('P') for i in range(5)]
        frames[0].save(p, save_all=True, append_images=frames[1:], duration=100, loop=0)
        data = p.read_bytes()
        p.write_bytes(data[:-200])
        assert is_valid_image(str(p), thorough=True) is False

    def test_ignore_eof_accepts_truncated_jpeg(self, tmp_path):
        p = make_trunc_jpeg(tmp_path / 'trunc.jpg')
        assert is_valid_image(p, thorough=True, ignore_eof=True) is True

    @pytest.mark.parametrize('name,maker', [
        ('cmyk.jpg', lambda p: _noise().convert('CMYK').save(p)),
        ('gray16.png', lambda p: Image.new('I;16', (64, 64), 1000).save(p)),
        ('la.png', lambda p: _noise().convert('LA').save(p)),
        ('rgba.png', lambda p: _noise().convert('RGBA').save(p)),
    ])
    def test_unusual_modes_are_valid_thorough(self, tmp_path, name, maker):
        p = tmp_path / name
        maker(p)
        assert is_valid_image(str(p), thorough=True, sensitivity='high') is True

    def test_jpeg_with_trailing_bytes_is_valid(self, tmp_path):
        p = make_good_jpeg(tmp_path / 'trailing.jpg')
        with open(p, 'ab') as f:
            f.write(b'\x00' * 64 + b'APPENDED DATA')
        ok, msg = check_jpeg_structure(p)
        assert ok and 'trailing' in msg
        assert is_valid_image(p, thorough=True, sensitivity='high') is True

    def test_png_with_trailing_bytes_is_valid(self, tmp_path):
        p = make_good_png(tmp_path / 'trailing.png')
        with open(p, 'ab') as f:
            f.write(b'junk')
        assert is_valid_image(p, thorough=True) is True

    def test_eoi_inside_app_segment_not_mistaken_for_real_eoi(self, tmp_path):
        good = make_good_jpeg(tmp_path / 'src.jpg')
        data = open(good, 'rb').read()
        payload = b'Exif\x00\x00\xff\xd8thumbnail\xff\xd9'
        app1 = b'\xff\xe1' + (len(payload) + 2).to_bytes(2, 'big') + payload
        data = data[:2] + app1 + data[2:]
        p = tmp_path / 'thumb_trunc.jpg'
        p.write_bytes(data[:len(data) // 2])
        ok, msg = check_jpeg_structure(str(p))
        assert not ok and 'EOI' in msg

    def test_alpha_logo_not_visually_corrupt(self, tmp_path):
        rgba = np.zeros((128, 128, 4), dtype=np.uint8)  # fully transparent (0,0,0,0)
        rgba[40:80, 40:80] = (200, 30, 30, 255)
        p = tmp_path / 'logo.png'
        Image.fromarray(rgba, 'RGBA').save(p)
        assert is_valid_image(str(p), thorough=False, check_visual=True) is True

    def test_gray_block_still_visually_corrupt(self, tmp_path):
        arr = np.asarray(_noise((128, 128))).copy()
        arr[64:, :] = 128
        p = tmp_path / 'gray.png'
        Image.fromarray(arr).save(p)
        assert is_valid_image(str(p), thorough=False, check_visual=True) is False


class TestVisualSuspect:
    @staticmethod
    def _gray_band(path):
        arr = np.asarray(_noise((128, 128))).copy()
        arr[64:, :] = 128
        Image.fromarray(arr).save(path)
        return str(path)

    def test_visual_only_flag_is_suspect(self, tmp_path):
        p = self._gray_band(tmp_path / 'gray.png')
        assert validate_image(p, thorough=False, check_visual=True)[0] == 'suspect'

    def test_visually_suspect_never_deleted(self, tmp_path, progress_dir):
        d = tmp_path / 'imgs'
        d.mkdir()
        p = self._gray_band(d / 'gray.png')
        bad, _, _ = process_images(d, ['PNG'], dry_run=False, check_visual=True,
                                   max_workers=1, progress_dir=progress_dir)
        assert len(bad) == 1 and os.path.exists(p)

    def test_visually_suspect_can_be_quarantined(self, tmp_path, progress_dir):
        d = tmp_path / 'imgs'
        d.mkdir()
        p = self._gray_band(d / 'gray.png')
        dest = tmp_path / 'quarantine'
        process_images(d, ['PNG'], dry_run=False, check_visual=True, move_to=str(dest),
                       max_workers=1, progress_dir=progress_dir)
        assert not os.path.exists(p) and (dest / 'gray.png').exists()


# --------------------------------------------------------------------------- limits / skipped

class TestSkipped:
    def test_over_pixel_limit_is_skipped_not_corrupt(self, tmp_path):
        p = make_good_png(tmp_path / 'big.png')
        args = _scan_args(p)[:9] + ({'max_pixels': 100},)
        result = process_file(args)
        assert result[3] == 'skipped' and result[1] is None

    def test_oversize_with_security_checks_is_skipped(self, tmp_path):
        p = make_good_png(tmp_path / 'big.png')
        args = (p, False, None, False, 'medium', False, False, 'medium', True, {'max_file_size': 10})
        assert process_file(args)[3] == 'skipped'

    def test_legacy_nine_tuple_still_works(self, tmp_path):
        p = make_good_jpeg(tmp_path / 'ok.jpg')
        assert process_file(_scan_args(p)[:9])[1] is True

    def test_skipped_files_never_deleted(self, tmp_path, progress_dir):
        d = tmp_path / 'imgs'
        d.mkdir()
        p = make_good_png(d / 'big.png')
        bad, _, _ = process_images(d, ['PNG'], dry_run=False, max_workers=1,
                                   progress_dir=progress_dir, max_pixels=100)
        assert bad == [] and os.path.exists(p)

    @pytest.mark.skipif('.heic' in Image.registered_extensions(), reason='HEIC decoder installed')
    def test_format_without_decoder_is_skipped_not_deleted(self, tmp_path, progress_dir):
        d = tmp_path / 'imgs'
        d.mkdir()
        p = d / 'photo.heic'
        p.write_bytes(b'\x00\x00\x00\x18ftypheic' + b'\x00' * 64)
        assert validate_image(str(p))[0] == 'skipped'
        bad, _, _ = process_images(d, ['HEIC'], dry_run=False, max_workers=1,
                                   progress_dir=progress_dir)
        assert bad == [] and p.exists()

    @pytest.mark.parametrize('exc', [PermissionError(13, 'Permission denied'),
                                     OSError(5, 'Input/output error'), MemoryError()])
    def test_read_errors_are_skipped_not_corrupt(self, tmp_path, monkeypatch, exc):
        p = make_good_png(tmp_path / 'x.png')

        def boom(*a, **kw):
            raise exc
        monkeypatch.setattr(fbi.validation.Image, 'open', boom)
        assert validate_image(p, thorough=False)[0] == 'skipped'

    def test_decoder_errors_are_still_corrupt(self, tmp_path):
        p = tmp_path / 'junk.png'
        p.write_bytes(b'not an image at all')
        assert validate_image(str(p), thorough=False)[0] == 'corrupt'

    def test_identify_resource_limit_is_not_corruption(self, tmp_path, monkeypatch):
        p = make_good_jpeg(tmp_path / 'wide.jpg')

        def fake_run(cmd, **kw):
            if cmd[0] == 'identify':
                return subprocess.CompletedProcess(cmd, 1, stdout='', stderr=(
                    'identify: width or height exceeds limit `wide.jpg\' @ error/cache.c/OpenPixelCache'))
            raise FileNotFoundError
        monkeypatch.setattr(fbi.validation.subprocess, 'run', fake_run)
        assert fbi.try_external_tools(p)[0] is True

    def test_decompression_bomb_validate_status(self, tmp_path, monkeypatch):
        p = make_good_png(tmp_path / 'x.png')
        monkeypatch.setattr(Image, 'MAX_IMAGE_PIXELS', 100)
        assert validate_image(p, thorough=False)[0] == 'skipped'


# --------------------------------------------------------------------------- move / resume / sessions

class TestMoveResume:
    def test_move_does_not_overwrite_existing(self, tmp_path, progress_dir):
        d = tmp_path / 'imgs'
        (d / 'sub').mkdir(parents=True)
        make_trunc_jpeg(d / 'sub' / 'photo.jpg')
        dest = tmp_path / 'quarantine'
        (dest / 'sub').mkdir(parents=True)
        (dest / 'sub' / 'photo.jpg').write_bytes(b'earlier quarantined file')

        bad, _, _ = process_images(d, ['JPEG'], dry_run=False, move_to=str(dest),
                                   max_workers=1, progress_dir=progress_dir)
        assert len(bad) == 1
        assert (dest / 'sub' / 'photo.jpg').read_bytes() == b'earlier quarantined file'
        assert (dest / 'sub' / 'photo_1.jpg').exists()
        assert not (d / 'sub' / 'photo.jpg').exists()

    def test_resume_acts_on_previously_found_bad_files(self, tmp_path, progress_dir):
        d = tmp_path / 'imgs'
        d.mkdir()
        good = make_good_png(d / 'good.png')
        old_bad = make_trunc_jpeg(d / 'old_bad.jpg')
        new_bad = make_trunc_png(d / 'new_bad.png')
        real = os.path.realpath(d)
        formats = ['JPEG', 'PNG']
        sid = fbi.get_session_id(real, formats, True)
        old_bad_real = os.path.join(real, 'old_bad.jpg')
        fbi.save_progress(sid, real, formats, True, [old_bad_real], [old_bad_real], [], progress_dir)

        bad, _, _ = process_images(d, formats, dry_run=False, resume_session=sid,
                                   max_workers=1, progress_dir=progress_dir)
        assert not os.path.exists(old_bad)
        assert not os.path.exists(new_bad)
        assert os.path.exists(good)
        assert len(bad) == 2

    def test_resume_rechecks_stale_verdicts(self, tmp_path, progress_dir):
        # A preview flagged a file that has since been replaced by a good
        # copy (or was flagged under other settings). Resuming with --delete
        # must re-check it, not delete it on the old verdict.
        d = tmp_path / 'imgs'
        d.mkdir()
        photo = make_good_png(d / 'photo.png')
        real = os.path.realpath(d)
        sid = fbi.get_session_id(real, ['PNG'], True)
        photo_real = os.path.join(real, 'photo.png')
        fbi.save_progress(sid, real, ['PNG'], True, [photo_real], [photo_real], [], progress_dir)

        bad, _, _ = process_images(d, ['PNG'], dry_run=False, resume_session=sid,
                                   max_workers=1, progress_dir=progress_dir)
        assert bad == [] and os.path.exists(photo)

    def test_resume_ignores_paths_outside_scan_dir(self, tmp_path, progress_dir):
        d = tmp_path / 'imgs'
        d.mkdir()
        outside = make_trunc_jpeg(tmp_path / 'elsewhere.jpg')
        real = os.path.realpath(d)
        sid = fbi.get_session_id(real, ['JPEG'], True)
        fbi.save_progress(sid, real, ['JPEG'], True, [outside], [outside], [], progress_dir)

        process_images(d, ['JPEG'], dry_run=False, resume_session=sid,
                       max_workers=1, progress_dir=progress_dir)
        assert os.path.exists(outside)

    def test_session_id_uses_resolved_path(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert fbi.get_session_id('.', ['PNG'], True) == fbi.get_session_id(str(tmp_path), ['png'], True)

    def test_pickle_progress_never_loaded(self, tmp_path, progress_dir):
        marker = tmp_path / 'pwned'

        class Evil:
            def __reduce__(self):
                return (open, (str(marker), 'w'))

        sid = 'a' * 16
        with open(os.path.join(progress_dir, f'session_{sid}.progress'), 'wb') as f:
            pickle.dump(Evil(), f)
        assert fbi.load_progress(sid, progress_dir) is None
        assert fbi.list_saved_sessions(progress_dir) == []
        assert not marker.exists()

    def test_invalid_session_id_not_loaded(self, progress_dir):
        assert fbi.load_progress('../../etc/passwd', progress_dir) is None


# --------------------------------------------------------------------------- repair

class TestRepair:
    def test_backup_paths_do_not_collide(self, tmp_path):
        root = tmp_path / 'root'
        for sub in ('a', 'b'):
            (root / sub).mkdir(parents=True)
            make_trunc_jpeg(root / sub / 'photo.jpg')
        originals = {sub: (root / sub / 'photo.jpg').read_bytes() for sub in ('a', 'b')}
        backup = tmp_path / 'backup'
        for sub in ('a', 'b'):
            status, msg, _, _ = repair_image(str(root / sub / 'photo.jpg'), backup_dir=str(backup),
                                             scan_root=str(root))
            assert status == 'recovered_partial', msg
        for sub in ('a', 'b'):
            assert (backup / sub / 'photo.jpg.bak').read_bytes() == originals[sub]

    def test_repair_aborts_if_backup_fails(self, tmp_path):
        p = make_trunc_jpeg(tmp_path / 'photo.jpg')
        original = open(p, 'rb').read()
        not_a_dir = tmp_path / 'file'
        not_a_dir.write_text('x')
        status, msg, _, _ = repair_image(p, backup_dir=str(not_a_dir), scan_root=str(tmp_path))
        assert status == 'repair_failed' and 'Backup failed' in msg
        assert open(p, 'rb').read() == original

    def test_dry_run_writes_nothing(self, tmp_path):
        p = make_trunc_jpeg(tmp_path / 'photo.jpg')
        original = open(p, 'rb').read()
        assert repair_image(p, dry_run=True)[0] == 'would_repair'
        assert open(p, 'rb').read() == original
        assert os.listdir(tmp_path) == ['photo.jpg']

    def test_symlink_not_repaired(self, tmp_path):
        target = make_trunc_jpeg(tmp_path / 'target.jpg')
        original = open(target, 'rb').read()
        link = tmp_path / 'link.jpg'
        link.symlink_to(target)
        assert repair_image(str(link))[0] == 'repair_failed'
        assert open(target, 'rb').read() == original

    def test_repair_preserves_exif_and_gif_frames(self, tmp_path):
        exif = Image.Exif()
        exif[0x010F] = 'TestCam'
        p = tmp_path / 'photo.jpg'
        _noise().save(p, quality=90, exif=exif.tobytes())
        _truncate(p, 0.7)
        status, _, _, _ = repair_image(str(p))
        assert status == 'recovered_partial'
        with Image.open(p) as img:
            assert img.getexif().get(0x010F) == 'TestCam'

        g = tmp_path / 'anim.gif'
        frames = [_noise((64, 64), seed=i).convert('P') for i in range(4)]
        frames[0].save(g, save_all=True, append_images=frames[1:], duration=100, loop=0)
        # re-encoding an animated GIF must keep every frame (save_all)
        status, msg, _, _ = repair_image(str(g))
        assert status == 'repaired', msg
        with Image.open(g) as img:
            assert img.n_frames == 4

    def test_scan_with_repair_reports_partial_and_keeps_file(self, tmp_path, progress_dir):
        d = tmp_path / 'imgs'
        d.mkdir()
        p = make_trunc_jpeg(d / 'trunc.jpg')
        bad, repaired, _ = process_images(d, ['JPEG'], repair=True, dry_run=False,
                                          repair_dir=str(tmp_path / 'bak'), max_workers=1,
                                          progress_dir=progress_dir)
        assert bad == [] and len(repaired) == 1
        assert is_valid_image(p, thorough=True)
        assert (tmp_path / 'bak' / 'trunc.jpg.bak').exists()

    def test_no_write_mode_leaves_files_untouched(self, tmp_path, progress_dir):
        d = tmp_path / 'imgs'
        d.mkdir()
        p = make_trunc_jpeg(d / 'trunc.jpg')
        original = open(p, 'rb').read()
        bad, repaired, _ = process_images(d, ['JPEG'], repair=True, dry_run=False, no_write=True,
                                          max_workers=1, progress_dir=progress_dir)
        assert len(bad) == 1 and repaired == []
        assert open(p, 'rb').read() == original


def test_external_tools_accepts_relative_and_dotdot_paths(tmp_path, monkeypatch):
    sub = tmp_path / 'dir'
    sub.mkdir()
    make_good_jpeg(sub / 'photo..jpg')
    monkeypatch.chdir(sub)
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout='', stderr='')

    monkeypatch.setattr(fbi.validation.subprocess, 'run', fake_run)
    ok, msg = fbi.try_external_tools('photo..jpg')
    assert ok and 'skipped' not in msg
    assert all(os.path.isabs(c[-1].removeprefix('jpeg:')) for c in calls)
    # ImageMagick must be told the decoder, not left to sniff the content
    assert [c[-1].startswith('jpeg:') for c in calls if c[0] == 'identify'] == [True]


class TestSecurityHelpers:
    """Path and hash helpers (previously only exercised by standalone demo scripts)."""

    def test_safe_join_path_stays_inside_base(self, tmp_path):
        base = str(tmp_path)
        assert fbi.safe_join_path(base, 'a/b.jpg') == os.path.join(base, 'a', 'b.jpg')
        assert fbi.safe_join_path(base, '.') == base
        for escape in ('../outside.jpg', 'a/../../outside.jpg', '/etc/passwd',
                       os.path.join(base + '-sibling', 'x.jpg')):
            with pytest.raises(ValueError):
                fbi.safe_join_path(base, escape)

    def test_validate_subprocess_path(self, tmp_path):
        good = tmp_path / 'photo one.jpg'
        good.write_bytes(b'x')
        assert fbi.validate_subprocess_path(str(good)) is True
        with pytest.raises(ValueError):
            fbi.validate_subprocess_path('relative.jpg')
        with pytest.raises(ValueError):
            fbi.validate_subprocess_path(str(tmp_path / 'missing.jpg'))
        with pytest.raises(ValueError):
            fbi.validate_subprocess_path(str(good) + '\x00.png')
        for char in '`$&|;><()':
            bad = tmp_path / f'a{char}b.jpg'
            bad.write_bytes(b'x')
            with pytest.raises(ValueError):
                fbi.validate_subprocess_path(str(bad))

    def test_file_hash_is_sha256_by_default(self, tmp_path):
        import hashlib
        path = tmp_path / 'f.bin'
        path.write_bytes(b'2pac' * 50000)
        assert fbi.calculate_file_hash(str(path)) == hashlib.sha256(b'2pac' * 50000).hexdigest()
