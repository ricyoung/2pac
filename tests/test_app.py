"""Tests for the web app's input limits and output escaping."""

import os
import sys
import tempfile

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
        assert 'Too large' in app._upload_problem(oversized_png)
        assert 'Too large' in app.extract_data(oversized_png, 'pw', 1, 'LSB', True)[0]
        assert 'Too large' in app.extract_data(oversized_png, '', 1, 'DCT')[0]
        assert 'Too large' in app.detect_stego(oversized_png, 5)[2]
        assert 'Too large' in app.validate_image(oversized_png, 5, True)
        rows, _ = app.batch_validate([oversized_png], 5, False)
        assert rows[0][1] == 'Skipped'

    def test_array_handlers_refuse_oversized_image(self, monkeypatch):
        monkeypatch.setattr(app, 'MAX_PIXELS', 10_000)
        big = np.zeros((200, 200, 3), dtype=np.uint8)
        assert 'Too large' in app.hide_lsb(big, 'x', '', 1)[2]
        assert 'Too large' in app.hide_dct(big, 'x', '')[2]
        assert 'Too large' in app.visualize_bit_layers(big, 'Green')[1]

    def test_file_size_limit(self, small_png, monkeypatch):
        monkeypatch.setattr(app, 'MAX_FILE_MB', 0)
        assert 'Too large' in app._upload_problem(small_png)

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
        assert '>Extracted<' in result
        assert result.rstrip().endswith('`' * 5)

    def test_forged_plain_payload_not_shown_as_protected(self, small_png, tmp_path):
        out = str(tmp_path / 'forged.png')
        assert app.lsb.embed_data(small_png, 'forged', out)[0]
        result, _ = app.extract_data(out, 'shared-secret', 1, 'LSB')
        assert 'Nothing extracted' in result and 'NOT encrypted' in result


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
        assert '>Extracted<' in result and 'plan.bin' in result
        assert os.path.basename(download) == 'plan.bin'
        assert os.path.dirname(os.path.dirname(download)) == app.EXTRACT_DIR
        assert open(download, 'rb').read() == secret.read_bytes()

    def test_embedded_file_name_cannot_leave_the_download_dir(self, small_png, tmp_path):
        payload = app.stego_payload.Payload(app.stego_payload.KIND_FILE, b'x', '../../../etc/cron.d/evil')
        out = str(tmp_path / 'named.png')
        assert app.lsb.embed_data(small_png, payload, out)[0]
        result, download = app.extract_data(out, '', 1, 'LSB')
        assert '>Extracted<' in result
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
        assert 'Hidden data likely' in report
        assert 'Known tool signatures' in report and '2PAC LSB payload' in report

    def test_learned_detector_runs_only_when_ticked(self):
        path = app.sample_clean_file()
        plain = app.detect_stego(path, 5)[2]
        assert 'Learned detector' not in plain and 'off unless you tick it' in plain
        report = app.detect_stego(path, 5, True)[2]
        assert 'Learned detector (±1 noise)' in report and 'About the learned detector' in report
        assert 'score ' in report and 'limit ' in report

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
        block = tail.split('\n\n| Test')[0]
        assert block.startswith('````text') and block.endswith('````')
        assert block.count('````') == 2


class TestAdaptiveInApp:
    def _cover(self, seed=7, size=(256, 256)):
        return np.random.default_rng(seed).integers(0, 256, (*size, 3), dtype=np.uint8)

    def _save(self, image, tmp_path, name='stego.png'):
        out = str(tmp_path / name)
        Image.fromarray(np.asarray(image)).save(out)
        return out

    def test_round_trip_through_the_router(self, tmp_path):
        stego, plate, info = app.hide_router('Adaptive', self._cover(), 'the eagle lands at noon',
                                             'pw', 1, False, None)
        assert 'Hidden with adaptive embedding' in info and 'What changed' in info
        assert plate.shape == (256, 256, 3)
        out = self._save(stego, tmp_path)
        result, _ = app.extract_data(out, 'pw', 1, 'Adaptive')
        assert '>Extracted<' in result and 'the eagle lands at noon' in result
        assert 'Nothing extracted' in app.extract_data(out, 'wrong', 1, 'Adaptive')[0]

    def test_password_is_required(self):
        _, stego, info = app.hide_adaptive(self._cover(), 'x', '')
        assert stego is None and 'Password needed' in info

    def test_large_images_are_refused(self, monkeypatch):
        monkeypatch.setattr(app, 'MAX_ADAPTIVE_PIXELS', 10_000)
        _, stego, info = app.hide_adaptive(self._cover(), 'x', 'pw')
        assert stego is None and 'Too large' in info

    def test_a_failed_hide_returns_no_images(self):
        stego, plate, info = app.hide_router('Adaptive', self._cover(), 'x', '', 1, False, None)
        assert stego is None and plate is None and 'Password needed' in info

    def test_capacity_note_follows_the_method(self):
        cover = self._cover()
        notes = {m: app.capacity_note(cover, m, 1) for m in app.HIDE_METHODS}
        assert all('room for about' in note for note in notes.values())
        assert notes['LSB'] != notes['Adaptive'] != notes['DCT']
        assert app.capacity_note(None, 'LSB', 1) == ''


class TestAdaptiveJpegInApp:
    def _photo(self, size=(256, 256)):
        """Smooth on the left, busy on the right, like the JPEG module's tests."""
        rng = np.random.default_rng(5)
        h, w = size
        left = np.tile(np.linspace(60, 120, w // 2), (h, 1))
        right = rng.normal(128, 40, (h, w - w // 2))
        grey = np.clip(np.hstack([left, right]), 0, 255)
        return np.repeat(grey[..., None], 3, axis=2).astype(np.uint8)

    def test_round_trip_through_the_page(self, tmp_path):
        shown, plate, info, download = app.hide_for_page(
            'Adaptive JPEG', self._photo(), 'meet at the north gate', 'pw', 1, False, None)
        assert "Hidden with adaptive JPEG" in info and "Download the .jpg" in info
        assert download['visible'] and download['value'].endswith('.jpg')
        # The preview must not offer a download: it is a re-encoded copy.
        assert 'download' not in shown['buttons']
        assert plate.shape == (256, 256, 3)
        result, _ = app.extract_data(download['value'], 'pw', 1, 'Adaptive JPEG')
        assert '>Extracted<' in result and 'meet at the north gate' in result
        found, _ = app.extract_data(download['value'], 'pw', 1, 'Auto')
        assert 'meet at the north gate' in found and 'adaptive JPEG' in found

    def test_the_router_keeps_three_outputs(self):
        out = app.hide_router('Adaptive JPEG', self._photo(), 'x', 'pw', 1, False, None)
        assert len(out) == 3 and out[0] is not None

    def test_png_methods_hide_the_download(self):
        shown, _, _, download = app.hide_for_page('LSB', self._photo(), 'x', '', 1, False, None)
        assert download['visible'] is False and 'download' in shown['buttons']

    def test_password_is_required(self):
        _, _, info, path = app.hide_jpeg_adaptive(self._photo(), 'x', '')
        assert path is None and 'Password needed' in info

    def test_large_images_are_refused(self, monkeypatch):
        monkeypatch.setattr(app, 'MAX_ADAPTIVE_PIXELS', 10_000)
        _, _, info, path = app.hide_jpeg_adaptive(self._photo(), 'x', 'pw')
        assert path is None and 'Too large' in info

    def test_a_png_is_not_mistaken_for_jpeg_data(self, tmp_path):
        path = str(tmp_path / 'plain.png')
        Image.fromarray(self._photo()).save(path)
        result, _ = app.extract_data(path, 'pw', 1, 'Adaptive JPEG')
        assert 'Nothing extracted' in result

    def test_capacity_note_and_command(self):
        assert 'room for about' in app.capacity_note(self._photo(), 'Adaptive JPEG', 1)
        command = app._build_stego_cmd('hide', 'a.png', 'x', 'b.jpg', False, 'Adaptive JPEG')
        assert '--jpeg-adaptive' in command and '--password' in command


class TestFindItForMe:
    """Extract with method 'Auto' tries every method and setting."""

    def _cover(self, tmp_path, size=(256, 320)):
        path = str(tmp_path / 'cover.png')
        rng = np.random.default_rng(11)
        Image.fromarray(rng.integers(0, 256, (*size, 3), dtype=np.uint8)).save(path)
        return path

    @pytest.mark.parametrize('password', ['', 'pw'])
    def test_finds_scattered_two_bit_lsb(self, tmp_path, password):
        out = str(tmp_path / 'out.png')
        assert app.lsb.embed_data(self._cover(tmp_path), 'needle', out, password=password or None,
                                  bits_per_channel=2, scatter=True)[0]
        result, _ = app.extract_data(out, password, 1, 'Auto')
        assert '>Extracted<' in result and 'needle' in result
        assert 'Found with LSB, 2 bits per channel, scattered.' in result

    def test_finds_dct_and_adaptive(self, tmp_path):
        cover, out = self._cover(tmp_path), str(tmp_path / 'out.png')
        assert app.dct.embed_data(cover, 'needle', out, password='pw')[0]
        assert 'Found with DCT.' in app.extract_data(out, 'pw', 1, 'Auto')[0]
        assert app.adaptive.embed_data(cover, 'needle', out, password='pw')[0]
        assert 'Found with adaptive embedding.' in app.extract_data(out, 'pw', 1, 'Auto')[0]

    def test_nothing_hidden(self, small_png):
        result, download = app.extract_data(small_png, 'pw', 1, 'Auto')
        assert 'Nothing extracted' in result and 'the password is wrong' in result
        assert download is None
        assert 'Nothing extracted' in app.extract_data(small_png, '', 1, 'Auto')[0]

    def test_keeps_the_message_that_explains_the_failure(self, small_png, tmp_path):
        out = str(tmp_path / 'open.png')
        assert app.lsb.embed_data(small_png, 'not protected', out)[0]
        result, _ = app.extract_data(out, 'a-password', 1, 'Auto')
        assert 'Nothing extracted' in result and 'NOT encrypted' in result

    def test_a_file_name_with_a_warning_in_it_is_not_markup(self, small_png, tmp_path):
        name = 'WARNING [x](https://attacker.example).txt'
        payload = app.stego_payload.Payload(app.stego_payload.KIND_FILE, b'x', name)
        out = str(tmp_path / 'named.png')
        assert app.lsb.embed_data(small_png, payload, out)[0]
        result, _ = app.extract_data(out, '', 1, 'Auto')
        before_block = result.split('```')[0]
        assert 'attacker.example' not in before_block


class TestChangePlate:
    def test_identical_images_change_nothing(self):
        image = app.sample_clean_image()
        plate, changed, total = app.change_plate(image, image)
        assert changed == 0 and total == image.size
        assert plate.shape == image.shape and plate.dtype == np.uint8

    def test_counts_every_changed_value(self):
        image = app.sample_clean_image()
        other = image.copy()
        other[10, 20, 0] ^= 1
        other[10, 20, 2] ^= 1
        other[200, 300, 1] ^= 1
        plate, changed, _ = app.change_plate(image, other)
        assert changed == 3
        # A changed pixel is marked in white; an untouched corner is not.
        assert plate[10, 20].min() > 240 and plate[-1, -1].max() < 200

    def test_accepts_other_modes_and_shrinks_large_plates(self):
        grey = np.zeros((40, 2400), dtype=np.uint8)
        rgba = Image.fromarray(np.zeros((40, 2400, 4), dtype=np.uint8), 'RGBA')
        plate, changed, total = app.change_plate(grey, rgba)
        assert changed == 0 and total == 40 * 2400 * 3
        assert max(plate.shape) <= 1600


class TestFrontPage:
    @pytest.mark.parametrize('placement', app.DEMO_PLACEMENTS)
    def test_demo_hides_and_reads_back(self, placement):
        original, stego, plate, text = app.start_here_demo('hello from the test', placement)
        assert original.shape == stego.shape == plate.shape
        assert 'hello from the test' in text and 'colour values changed' in text
        assert np.abs(original.astype(int) - stego.astype(int)).max() == 1

    def test_demo_text_cannot_break_out_of_its_block(self):
        text = app.start_here_demo('``` [x](https://attacker.example)')[3]
        assert text.rstrip().endswith('````')

    def test_the_page_opens_with_the_demo_already_run(self):
        assert all(part is not None for part in app._HERO)
        assert app.DEMO_SECRET in app._HERO[3]

    def test_sample_photo_is_stable_and_read_only(self):
        first, second = app.sample_clean_image(), app.sample_clean_image()
        assert np.array_equal(first, second) and first.shape == (320, 480, 3)
        first[:] = 0                                    # a caller's copy
        assert app.sample_clean_image().any()

    def test_samples_get_the_verdicts_their_buttons_promise(self):
        assert 'No hidden data detected' in app.detect_stego(app.sample_clean_file(), 5)[2]
        assert 'Hidden data likely' in app.detect_stego(app.sample_lsb_stego_file(), 5)[2]
        assert 'Hidden data likely' in app.detect_stego(app.sample_appended_data_file(), 5)[2]
        assert 'This file is intact' in app.validate_image(app.sample_clean_file(), 5, True)
        assert 'Looks damaged' in app.validate_image(app.sample_damaged_file(), 5, True)
        assert 'This file is damaged' in app.validate_image(app.sample_truncated_jpeg_file(), 5, True)


class TestCheckFiles:
    def test_one_file_gets_a_report_and_several_get_a_table(self):
        report, table = app.check_files([app.sample_clean_file()], 5, True)
        assert 'This file is intact' in report and table['visible'] is False
        summary, table = app.check_files(
            [app.sample_clean_file(), app.sample_damaged_file(), app.sample_truncated_jpeg_file()], 5, True)
        assert '**3** files' in summary and '**1** intact' in summary
        assert [row[1] for row in table['value']] == ['Intact', 'Looks damaged', 'Damaged']

    def test_nothing_chosen(self):
        report, table = app.check_files(None, 5, True)
        assert 'Choose' in report and table['visible'] is False

    def test_decoder_messages_are_escaped(self):
        assert '&lt;b&gt;' in app._verdict('x', 'red', note='<b>bold</b>')


class TestCommandBuilder:
    def _args(self, command):
        import shlex
        return shlex.split(command.replace('\\\n', ' '))

    def test_values_are_quoted_for_the_shell(self):
        nasty = "it's here; rm -rf ~ $(whoami)"
        command = app._build_stego_cmd('hide', 'my photo.png', nasty, 'out.png', False)
        args = self._args(command)
        assert args[:3] == ['python', '2pac.py', 'hide']
        assert args[args.index('--data') + 1] == nasty
        assert args[args.index('--image') + 1] == 'my photo.png'

    def test_password_is_prompted_for_never_written(self):
        command = app._build_stego_cmd('hide', 'a.png', 'x', 'b.png', True, 'LSB', 2, True)
        args = self._args(command)
        assert '--password' in args and '--scatter' in args
        assert args[args.index('--bits') + 1] == '2'
        following = args[args.index('--password') + 1]
        assert following.startswith('--')              # nothing typed after --password

    def test_each_method_gets_its_switch(self):
        build = app._build_stego_cmd
        assert '--matching' in build('hide', 'a.png', 'x', '', False, 'LSB matching', 3, False)
        assert '--bits' not in build('hide', 'a.png', 'x', '', False, 'LSB matching', 3, False)
        assert '--matching' not in build('extract', 'a.png', '', '', False, 'LSB matching')
        assert build('hide', 'a.png', 'x', '', False, 'DCT', 4, True).endswith('--dct')
        adaptive = self._args(build('hide', 'a.png', 'x', '', False, 'Adaptive'))
        assert '--adaptive' in adaptive and '--password' in adaptive
        assert '--rdh' in build('extract', 'a.png', '', '', False, 'RDH')

    def test_file_and_save_paths(self):
        hide = self._args(app._build_stego_cmd('hide', 'a.png', 'ignored', 'b.png', False,
                                               file_path='my report.pdf'))
        assert hide[hide.index('--file') + 1] == 'my report.pdf' and '--data' not in hide
        extract = self._args(app._build_stego_cmd('extract', 'b.png', '', '', False,
                                                  save_path='out dir/r.pdf'))
        assert extract[extract.index('--save') + 1] == 'out dir/r.pdf'

    def test_built_commands_are_accepted_by_the_real_parser(self, monkeypatch, capsys):
        import twopac_cli
        for command in (
                app._build_stego_cmd('hide', 'missing.png', "it's", 'o.png', False, 'LSB', 2, True),
                app._build_stego_cmd('extract', 'missing.png', '', '', False, 'DCT', save_path='x')):
            monkeypatch.setattr(sys, 'argv', ['2pac'] + self._args(command)[2:])
            # A missing image is a runtime error (exit 1), not a usage error (exit 2).
            try:
                code = twopac_cli.main()
            except SystemExit as stop:
                code = stop.code
            assert code == 1, command

    def test_ratfinder_paths_are_quoted(self):
        command = app._build_ratfinder_cmd('scan', "my photos; ls", 'high', False, 4, False, '',
                                           True, True, False, '', 'bad files', False, ['JPEG'],
                                           '', '')
        args = self._args(command)
        assert args[:4] == ['python', 'ratfinder.py', 'scan', 'my photos; ls']
        assert args[args.index('--move-to') + 1] == 'bad files'


def test_sample_dir_is_private():
    assert os.stat(app.SAMPLE_DIR).st_mode & 0o077 == 0


class TestCompare:
    """The Compare tab: one payload, every method, measured."""

    def test_large_payload_separates_the_methods(self):
        gallery, md = app.compare_methods(None, '', app.COMPARE_AMOUNTS[2])
        rows = {line.split('|')[1].strip(): line for line in md.splitlines()
                if line.startswith('| ') and not line.startswith('| Method')}
        assert set(rows) == set(app.HIDE_METHODS)
        # Plain LSB at this size is caught by the deciding tests; the +-1
        # methods only by the learned detector (the sample photo was a JPEG
        # once, so its colour model judges it, and judges it clean).
        assert 'Found' in rows['LSB'] and 'Not found' not in rows['LSB']
        for name in ('LSB matching', 'Adaptive'):
            assert 'Suspected' in rows[name] and 'Found' not in rows[name]
        # DCT holds far less: it says so instead of failing.
        assert 'does not fit' in rows['DCT']
        assert len(gallery) == 3
        changed = {name: int(rows[name].split('|')[2].split('(')[0].replace(',', ''))
                   for name in ('LSB', 'LSB matching', 'Adaptive')}
        assert changed['Adaptive'] < 0.6 * changed['LSB matching']

    def test_learned_detector_is_left_out_when_the_original_trips_it(self, monkeypatch):
        monkeypatch.setattr(app.rat_finder, 'check_learned',
                            lambda path, sensitivity='medium': (True, 80.0, {'score': 3, 'limit': 1}))
        _, md = app.compare_methods(None, 'a short note', app.COMPARE_AMOUNTS[0])
        assert 'reacts to your original photo too' in md and 'Suspected' not in md.split('|---')[1]

    def test_small_message_and_jpeg_survival_are_measured(self):
        gallery, md = app.compare_methods(None, 'a short note', app.COMPARE_AMOUNTS[0])
        rows = {line.split('|')[1].strip(): line.split('|') for line in md.splitlines()
                if line.startswith('| ') and not line.startswith('| Method')}
        assert len(gallery) == 4
        # Only DCT survives the quality-95 JPEG round trip, and the test reads it back to know.
        assert rows['DCT'][5].strip() == 'yes'
        for name in ('LSB', 'LSB matching', 'Adaptive'):
            assert rows[name][5].strip() == 'no'
        assert '12 bytes' in md

    def test_adaptive_keeps_out_of_smooth_areas(self):
        cover = app.sample_clean_image()
        payload, _ = app._compare_payload(cover, '', app.COMPARE_AMOUNTS[1])
        with tempfile.TemporaryDirectory() as d:
            cover_path = os.path.join(d, 'c.png')
            Image.fromarray(cover).save(cover_path)
            shares = {}
            for method in ('LSB matching', 'Adaptive'):
                out = os.path.join(d, method + '.png')
                assert app._embed_for_compare(method, cover_path, payload, out)[0]
                with Image.open(out) as img:
                    shares[method] = app._smooth_share(cover, np.asarray(img.convert('RGB')))
        assert shares['Adaptive'] < 0.4 < shares['LSB matching']

    def test_page_shows_one_frame_per_method(self):
        out = app.compare_for_page(None, '', app.COMPARE_AMOUNTS[2])
        assert len(out) == len(app.HIDE_METHODS) + 1
        labels = [frame['label'] for frame in out[:-1]]
        assert labels[0].startswith('LSB: ') and labels[3] == 'DCT: did not fit'
        assert out[3]['value'] is None and out[2]['value'] is not None

    def test_large_photos_are_scaled_down(self, monkeypatch):
        monkeypatch.setattr(app, 'COMPARE_PIXELS', 40_000)
        gallery, md = app.compare_methods(app.sample_clean_image(), 'hi', app.COMPARE_AMOUNTS[0])
        assert 'scaled down to' in md
        assert gallery and gallery[0][0].shape[0] * gallery[0][0].shape[1] <= 40_000
