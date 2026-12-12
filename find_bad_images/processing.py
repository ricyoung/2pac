import os
import re
import time
import concurrent.futures
import multiprocessing
import hashlib
import json
import shutil
import logging
import tempfile
from datetime import datetime
from pathlib import Path

import colorama
import humanize
import tqdm.auto as tqdm_auto

from find_bad_images.config import (VERSION, SUPPORTED_FORMATS, DEFAULT_PROGRESS_DIR,
                                    MAX_FILE_SIZE, MAX_IMAGE_PIXELS, SESSION_ID_PATTERN)
from find_bad_images.validation import validate_image, repair_image
from find_bad_images.security import (validate_file_security, safe_join_path, unique_destination,
                                      check_pixel_limit, pillow_pixel_limit, SecurityLimitExceeded)

_SESSION_ID_RE = re.compile(SESSION_ID_PATTERN)

REPAIRED_STATUSES = ("repaired", "recovered_partial")


def validate_session_id(session_id):
    """Raise ValueError unless session_id looks like one we generated."""
    if not isinstance(session_id, str) or not _SESSION_ID_RE.fullmatch(session_id):
        raise ValueError(f"Invalid session ID {session_id!r} (expected 16 lowercase hex characters)")
    return session_id


def process_file(args):
    """Process a single image file.

    ``args`` is the legacy 9-tuple (file_path, repair_mode, repair_dir,
    thorough_check, sensitivity, ignore_eof, check_visual, visual_strictness,
    enable_security_checks), optionally followed by an options dict with
    keys scan_root, dry_run, max_file_size, max_pixels.

    Returns (file_path, is_valid, size, status, message, dimensions) where
    status is one of: not_repaired, repaired, recovered_partial,
    repair_failed, would_repair, skipped, suspect. For 'skipped', is_valid is
    None and the file must not be deleted/moved/repaired. 'suspect' files
    decode fine but failed the visual heuristic: they may be moved, never
    deleted or repaired.
    """
    (file_path, repair_mode, repair_dir, thorough_check, sensitivity, ignore_eof,
     check_visual, visual_strictness, enable_security_checks) = args[:9]
    opts = args[9] if len(args) > 9 and args[9] else {}
    max_pixels = opts.get('max_pixels', MAX_IMAGE_PIXELS)
    max_file_size = opts.get('max_file_size', MAX_FILE_SIZE)

    with pillow_pixel_limit(max_pixels):
        try:
            if enable_security_checks:
                _, warnings_list = validate_file_security(
                    file_path, check_size=True, check_dimensions=True,
                    max_file_size=max_file_size, max_pixels=max_pixels)
                for warning in warnings_list:
                    logging.warning(f"Security warning for {file_path}: {warning}")
            else:
                check_pixel_limit(file_path, max_pixels)
        except SecurityLimitExceeded as e:
            return file_path, None, 0, "skipped", str(e), None
        except (ValueError, OSError) as e:
            # Unreadable/unidentifiable: let validation classify it as corrupt.
            logging.debug(f"Security validation for {file_path}: {e}")

        validate_kwargs = dict(thorough=thorough_check, sensitivity=sensitivity,
                               ignore_eof=ignore_eof, check_visual=check_visual,
                               visual_strictness=visual_strictness)
        status, msg = validate_image(file_path, **validate_kwargs)

        if status == 'skipped':
            return file_path, None, 0, "skipped", msg, None
        if status == 'valid':
            return file_path, True, 0, "not_repaired", None, None
        if status == 'suspect':
            size = os.path.getsize(file_path) if os.path.lexists(file_path) else 0
            return file_path, False, size, "suspect", msg, None

        if repair_mode:
            repair_status, repair_msg, width, height = repair_image(
                file_path, backup_dir=repair_dir, scan_root=opts.get('scan_root'),
                dry_run=opts.get('dry_run', False),
                validate_kwargs={k: v for k, v in validate_kwargs.items() if k != 'thorough'})
            if repair_status in REPAIRED_STATUSES:
                return file_path, True, 0, repair_status, repair_msg, (width, height)
            size = os.path.getsize(file_path) if os.path.lexists(file_path) else 0
            return file_path, False, size, repair_status, repair_msg, None

        size = os.path.getsize(file_path) if os.path.lexists(file_path) else 0
        return file_path, False, size, "not_repaired", msg, None


def get_session_id(directory, formats, recursive):
    """Generate a stable session ID based on scan parameters (resolved path)."""
    dir_path = os.path.realpath(str(directory)).encode('utf-8')
    formats_str = ",".join(sorted(f.upper() for f in formats)).encode('utf-8')
    recursive_str = str(recursive).encode('utf-8')

    hash_obj = hashlib.sha256()
    hash_obj.update(dir_path)
    hash_obj.update(formats_str)
    hash_obj.update(recursive_str)

    return hash_obj.hexdigest()[:16]


def _deduplicate(seq):
    """Return a list with duplicates removed while preserving order."""
    return list(dict.fromkeys(seq))


def save_progress(session_id, directory, formats, recursive, processed_files,
                  bad_files, repaired_files, progress_dir=DEFAULT_PROGRESS_DIR,
                  actioned_files=None):
    """Save the current progress to a JSON file (atomically)."""
    os.makedirs(progress_dir, exist_ok=True)

    progress_state = {
        'version': VERSION,
        'timestamp': datetime.now().isoformat(),
        'directory': str(directory),
        'formats': list(formats),
        'recursive': recursive,
        'processed_files': _deduplicate(processed_files),
        'bad_files': _deduplicate(bad_files),
        'repaired_files': _deduplicate(repaired_files),
        'actioned_files': _deduplicate(actioned_files or []),
    }

    progress_file = os.path.join(progress_dir, f"session_{session_id}.progress.json")
    fd, tmp_path = tempfile.mkstemp(prefix='.session_', suffix='.tmp', dir=progress_dir)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(progress_state, f, indent=2)
        os.replace(tmp_path, progress_file)
    except BaseException:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise

    logging.debug(f"Progress saved to {progress_file}")
    return progress_file


def _str_list(value):
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def load_progress(session_id, progress_dir=DEFAULT_PROGRESS_DIR):
    """Load progress from a saved JSON session. Legacy pickle files are not loaded."""
    try:
        validate_session_id(session_id)
    except ValueError as e:
        logging.error(str(e))
        return None

    progress_file = os.path.join(progress_dir, f"session_{session_id}.progress.json")
    legacy_file = os.path.join(progress_dir, f"session_{session_id}.progress")

    if not os.path.exists(progress_file):
        if os.path.exists(legacy_file):
            logging.warning(f"Legacy pickle session file {legacy_file} is no longer supported "
                            f"(unsafe to load). Delete it and start a new scan.")
        return None

    try:
        with open(progress_file, 'r') as f:
            progress_state = json.load(f)
        if not isinstance(progress_state, dict) or not isinstance(progress_state.get('directory'), str):
            raise ValueError("malformed session file")

        for key in ('processed_files', 'bad_files', 'repaired_files', 'actioned_files'):
            progress_state[key] = _deduplicate(_str_list(progress_state.get(key)))
        progress_state['formats'] = _str_list(progress_state.get('formats'))

        if progress_state.get('version', '0.0.0') != VERSION:
            logging.warning("Progress file was created with a different version. Some incompatibilities may exist.")

        logging.info(f"Loaded progress from {progress_file}")
        return progress_state
    except Exception as e:
        logging.error(f"Failed to load progress: {str(e)}")
        return None


def list_saved_sessions(progress_dir=DEFAULT_PROGRESS_DIR):
    """List all saved (JSON) sessions with their details."""
    if not os.path.exists(progress_dir):
        return []

    sessions = []
    for filename in os.listdir(progress_dir):
        filepath = os.path.join(progress_dir, filename)
        if filename.endswith('.progress'):
            logging.warning(f"Ignoring legacy pickle session file {filepath} (unsupported; delete it)")
            continue
        if not (filename.startswith('session_') and filename.endswith('.progress.json')):
            continue
        try:
            with open(filepath, 'r') as f:
                progress_state = json.load(f)
            if not isinstance(progress_state, dict):
                raise ValueError("malformed session file")

            session_id = filename[len('session_'):-len('.progress.json')]
            sessions.append({
                'id': session_id,
                'timestamp': str(progress_state.get('timestamp', 'Unknown')),
                'directory': str(progress_state.get('directory', 'Unknown')),
                'formats': _str_list(progress_state.get('formats', [])),
                'processed_count': len(_str_list(progress_state.get('processed_files', []))),
                'bad_count': len(_str_list(progress_state.get('bad_files', []))),
                'repaired_count': len(_str_list(progress_state.get('repaired_files', []))),
                'filepath': filepath,
                'format': 'JSON',
            })
        except Exception as e:
            logging.debug(f"Failed to load session from {filename}: {str(e)}")

    sessions.sort(key=lambda x: x['timestamp'], reverse=True)
    return sessions


def get_extensions_for_formats(formats):
    """Get all file extensions for the specified formats."""
    extensions = []
    for fmt in formats:
        fmt = fmt.upper()
        if fmt in SUPPORTED_FORMATS:
            extensions.extend(SUPPORTED_FORMATS[fmt])
    return tuple(extensions)


def find_image_files(directory, formats, recursive=True, exclude_dirs=None):
    """Find all image files of specified formats in a directory.

    Directories in ``exclude_dirs`` (e.g. the --move-to / --backup-dir
    targets) are not scanned.
    """
    image_files = []
    extensions = get_extensions_for_formats(formats)

    if not extensions:
        logging.warning("No valid image formats specified!")
        return []

    excluded = {os.path.realpath(d) for d in (exclude_dirs or []) if d}

    format_names = ", ".join(formats)
    if recursive:
        logging.info(f"Recursively scanning for {format_names} files...")
        for root, dirs, files in os.walk(directory):
            dirs[:] = sorted(d for d in dirs if os.path.realpath(os.path.join(root, d)) not in excluded)
            for file in sorted(files):
                if file.lower().endswith(extensions):
                    image_files.append(os.path.join(root, file))
    else:
        logging.info(f"Scanning for {format_names} files in {directory} (non-recursive)...")
        for file in sorted(os.listdir(directory)):
            path = os.path.join(directory, file)
            if os.path.isfile(path) and file.lower().endswith(extensions):
                image_files.append(path)

    logging.info(f"Found {len(image_files)} image files")
    return image_files


def _move_bad_file(file_path, directory, move_to):
    """Move file_path under move_to, mirroring its path relative to directory.

    Never overwrites an existing file. Returns the destination path.
    """
    rel_path = os.path.relpath(file_path, str(directory))
    if rel_path == os.pardir or rel_path.startswith(os.pardir + os.sep):
        rel_path = os.path.basename(file_path)

    dest_path = unique_destination(safe_join_path(move_to, rel_path))
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    shutil.move(file_path, dest_path)
    return dest_path


def _mp_context():
    """forkserver where available (fork is unsafe in multi-threaded parents), else spawn."""
    methods = multiprocessing.get_all_start_methods()
    return multiprocessing.get_context('forkserver' if 'forkserver' in methods else 'spawn')


def process_images(directory, formats, dry_run=True, repair=False,
                   max_workers=None, recursive=True, move_to=None, repair_dir=None,
                   save_progress_interval=5, resume_session=None, progress_dir=DEFAULT_PROGRESS_DIR,
                   thorough_check=False, sensitivity='medium', ignore_eof=False, check_visual=False,
                   visual_strictness='medium', enable_security_checks=False,
                   max_file_size=MAX_FILE_SIZE, max_pixels=MAX_IMAGE_PIXELS, no_write=False):
    """Find corrupt image files and optionally repair, delete, or move them.

    dry_run: do not delete/move. no_write: do not modify anything at all
    (implies dry_run and turns repair into a preview).

    Returns (bad_files, repaired_files, total_size_saved).
    """
    start_time = time.time()
    if no_write:
        dry_run = True

    directory = Path(os.path.realpath(str(directory)))
    formats = [f.upper() for f in formats]
    session_id = get_session_id(directory, formats, recursive)
    processed_files = []
    bad_files = []
    repaired_files = []
    actioned_files = []
    last_progress_save = time.time()

    if resume_session:
        progress = load_progress(resume_session, progress_dir)
        if (progress
                and os.path.realpath(progress['directory']) == str(directory)
                and sorted(f.upper() for f in progress['formats']) == sorted(formats)
                and progress.get('recursive', True) == recursive):
            actioned_files = progress['actioned_files']
            repaired_files = progress['repaired_files']
            # Earlier verdicts may come from other settings (or a dry run)
            # and the files may have changed since, so never act on them:
            # re-check every bad file that was not already handled.
            handled = set(actioned_files)
            recheck = {f for f in progress['bad_files'] if f not in handled}
            processed_files = [f for f in progress['processed_files'] if f not in recheck]
            logging.info(f"Resuming session: {len(processed_files)} files already processed"
                         + (f", re-checking {len(recheck)} previously flagged" if recheck else ""))
        elif progress:
            logging.warning("Session parameters don't match current parameters. Starting fresh scan.")
        else:
            logging.warning(f"Couldn't load session {resume_session}. Starting fresh scan.")

    def _save():
        return save_progress(session_id, directory, formats, recursive, processed_files,
                             bad_files, repaired_files, progress_dir, actioned_files=actioned_files)

    image_files = find_image_files(directory, formats, recursive, exclude_dirs=[move_to, repair_dir])
    if not image_files and not bad_files:
        logging.warning("No image files found!")
        return [], [], 0

    if processed_files:
        already = set(processed_files)
        remaining_files = [f for f in image_files if f not in already]
        logging.info(f"Skipping {len(image_files) - len(remaining_files)} already processed files")
        image_files = remaining_files

    suspect_files = set()
    results = []
    if not image_files:
        logging.info("All files have already been processed in the previous session!")
    else:
        if repair and repair_dir and not no_write:
            os.makedirs(repair_dir, exist_ok=True)

        opts = {'scan_root': str(directory), 'dry_run': no_write,
                'max_file_size': max_file_size, 'max_pixels': max_pixels}
        input_args = [(file_path, repair, repair_dir, thorough_check, sensitivity, ignore_eof,
                       check_visual, visual_strictness, enable_security_checks, opts)
                      for file_path in image_files]

        logging.info("Processing files in parallel...")

        class ProgressSavingBar(tqdm_auto.tqdm):
            def update(self, n=1):
                nonlocal last_progress_save
                result = super().update(n)
                current_time = time.time()
                if save_progress_interval > 0 and current_time - last_progress_save >= save_progress_interval * 60:
                    _save()
                    last_progress_save = current_time
                    logging.debug(f"Progress saved at {self.n} / {len(image_files)} files")
                return result

        try:
            with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers, mp_context=_mp_context()) as executor:
                futures = {executor.submit(process_file, arg): arg[0] for arg in input_args}

                with ProgressSavingBar(
                    total=len(image_files),
                    desc=f"{colorama.Fore.BLUE}Checking image files{colorama.Style.RESET_ALL}",
                    unit="file",
                    bar_format="{desc}: {percentage:3.0f}%|{bar:30}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}, {rate_fmt}]",
                    colour="blue"
                ) as pbar:
                    for future in concurrent.futures.as_completed(futures):
                        file_path = futures[future]
                        try:
                            result = future.result()
                        except Exception as e:
                            logging.error(f"Error processing {file_path}: {str(e)}")
                            pbar.update(1)
                            continue

                        results.append(result)
                        processed_files.append(file_path)
                        _, is_valid, _, status, _, _ = result
                        if status in REPAIRED_STATUSES:
                            repaired_files.append(file_path)
                        elif status == "suspect":
                            suspect_files.add(file_path)
                            bad_files.append(file_path)
                        elif status != "skipped" and not is_valid:
                            bad_files.append(file_path)
                        pbar.update(1)
        except KeyboardInterrupt:
            logging.warning("Process interrupted by user. Saving progress...")
            _save()
            logging.info(f"Progress saved. You can resume with --resume {session_id}")
            raise

    sizes = {}
    skipped_count = 0
    for file_path, is_valid, size, status, msg, dimensions in results:
        sizes[file_path] = size
        if status == "repaired":
            width, height = dimensions
            logging.info(f"Repaired: {file_path} ({width}x{height}) - {msg}")
        elif status == "recovered_partial":
            width, height = dimensions
            logging.warning(f"Recovered (partial): {file_path} ({width}x{height}) - {msg}")
        elif status == "skipped":
            skipped_count += 1
            logging.warning(f"Skipped (not deleted): {file_path} - {msg}")
        elif status == "suspect":
            logging.warning(f"Visually suspect: {file_path} - {msg}")
        elif status == "repair_failed":
            logging.warning(f"Repair failed: {file_path} ({humanize.naturalsize(size)}) - {msg}")
        elif status == "would_repair":
            logging.info(f"Would attempt repair: {file_path}")

    # Act on every bad file found in this run (a resumed session re-checks
    # earlier finds above, so stale verdicts are never acted on).
    bad_files = _deduplicate(bad_files)
    already_actioned = set(actioned_files)
    total_size_saved = 0
    if move_to and not dry_run:
        os.makedirs(move_to, exist_ok=True)

    for file_path in bad_files:
        if file_path in already_actioned:
            continue
        if not os.path.lexists(file_path):
            logging.debug(f"Bad file no longer present: {file_path}")
            continue
        if file_path in suspect_files and not move_to:
            verb = "Would keep" if dry_run else "Not deleted"
            logging.warning(f"{verb} (visual heuristic only, may be a false positive; "
                            f"use --move-to to quarantine): {file_path}")
            continue
        size = sizes.get(file_path)
        if size is None:
            size = os.path.getsize(file_path) if os.path.exists(file_path) else 0
        total_size_saved += size
        size_str = humanize.naturalsize(size)

        if dry_run:
            if move_to:
                logging.info(f"Would move: {file_path} ({size_str})")
            else:
                logging.info(f"Would delete: {file_path} ({size_str})")
        elif move_to:
            try:
                dest_path = _move_bad_file(file_path, directory, move_to)
                actioned_files.append(file_path)
                arrow = f"{colorama.Fore.CYAN}→{colorama.Style.RESET_ALL}"
                logging.info(f"Moved: {file_path} {arrow} {dest_path} ({size_str})")
            except Exception as e:
                logging.error(f"Failed to move {file_path}: {e}")
        else:
            try:
                os.remove(file_path)
                actioned_files.append(file_path)
                logging.info(f"Deleted: {file_path} ({size_str})")
            except Exception as e:
                logging.error(f"Failed to delete {file_path}: {e}")

    if skipped_count:
        logging.warning(f"{skipped_count} file(s) skipped (not checked); they were not modified")

    _save()

    elapsed = time.time() - start_time
    logging.info(f"Processed {len(processed_files)} files in {elapsed:.2f} seconds")
    logging.info(f"Session ID: {session_id} (use --resume {session_id} to resume if needed)")

    return bad_files, repaired_files, total_size_saved
