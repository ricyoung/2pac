import sys
import os
import random
import argparse
import logging
from datetime import datetime
from pathlib import Path

import shlex

import colorama
import humanize
from PIL import Image

from twopac_utils import setup_logging
from find_bad_images.config import VERSION, SUPPORTED_FORMATS, DEFAULT_FORMATS, REPAIRABLE_FORMATS, DEFAULT_PROGRESS_DIR, MAX_FILE_SIZE, MAX_IMAGE_PIXELS, QUOTES
from find_bad_images.validation import check_jpeg_structure, check_png_structure, try_full_decode_check, try_external_tools, check_visual_corruption, is_valid_image
from find_bad_images.processing import process_images, load_progress, list_saved_sessions, validate_session_id

colorama.init()


def print_banner():
    """Print 2PAC-themed ASCII art banner"""
    banner = r"""
    ░▒▓███████▓▒░░▒▓███████▓▒░ ░▒▓██████▓▒░ ░▒▓██████▓▒░
           ░▒▓█▓▒░▒▓█▓▒░░▒▓█▓▒░▒▓█▓▒░░▒▓█▓▒░▒▓█▓▒░░▒▓█▓▒░
           ░▒▓█▓▒░▒▓█▓▒░░▒▓█▓▒░▒▓█▓▒░░▒▓█▓▒░▒▓█▓▒░
     ░▒▓██████▓▒░░▒▓███████▓▒░░▒▓████████▓▒░▒▓█▓▒░
     ░▒▓█▓▒░      ░▒▓█▓▒░      ░▒▓█▓▒░░▒▓█▓▒░▒▓█▓▒░
     ░▒▓█▓▒░      ░▒▓█▓▒░      ░▒▓█▓▒░░▒▓█▓▒░▒▓█▓▒░░▒▓█▓▒░
     ░▒▓████████▓▒░▒▓█▓▒░      ░▒▓█▓▒░░▒▓█▓▒░░▒▓██████▓▒░
     ╔═════════════════════════════════════════════════════════╗
     ║ The Picture Analyzer & Corruption killer                ║
     ║ In memory of Jeff Young - Bringing people together      ║
     ╚═════════════════════════════════════════════════════════╝
     """

    if 'colorama' in sys.modules:
        banner_lines = banner.strip().split('\n')
        colored_banner = []

        for i, line in enumerate(banner_lines):
            if i < 7:
                part1 = line[:11]
                part2 = line[11:24]
                part3 = line[24:38]
                part4 = line[38:]

                colored_line = f"{colorama.Fore.WHITE}{part1}" + \
                               f"{colorama.Fore.RED}{part2}" + \
                               f"{colorama.Fore.GREEN}{part3}" + \
                               f"{colorama.Fore.BLUE}{part4}{colorama.Style.RESET_ALL}"

                colored_banner.append(colored_line)
            elif i >= 7 and i <= 10:
                if i == 8:
                    parts = line.split("Picture Analyzer & Corruption")
                    if len(parts) == 2:
                        prefix = parts[0]
                        suffix = parts[1]
                        colored_title = f"{colorama.Fore.YELLOW}{prefix}" + \
                                       f"{colorama.Fore.RED}Picture " + \
                                       f"{colorama.Fore.GREEN}Analyzer " + \
                                       f"{colorama.Fore.WHITE}& " + \
                                       f"{colorama.Fore.BLUE}Corruption" + \
                                       f"{colorama.Fore.YELLOW}{suffix}{colorama.Style.RESET_ALL}"
                        colored_banner.append(colored_title)
                    else:
                        colored_banner.append(f"{colorama.Fore.YELLOW}{line}{colorama.Style.RESET_ALL}")
                elif i == 9:
                    colored_banner.append(f"{colorama.Fore.CYAN}{line}{colorama.Style.RESET_ALL}")
                else:
                    colored_banner.append(f"{colorama.Fore.YELLOW}{line}{colorama.Style.RESET_ALL}")
            else:
                colored_banner.append(f"{colorama.Fore.WHITE}{line}{colorama.Style.RESET_ALL}")

        print('\n'.join(colored_banner))
    else:
        print(banner)
    print()


def _build_parser():
    parser = argparse.ArgumentParser(
        description='2PAC: The Picture Analyzer & Corruption killer',
        epilog='Created by Richard Young - "All Eyez On Your Images" - https://github.com/ricyoung/2pac. '
               'Exit status: 0 = no corrupt files, 1 = corrupt files found, 2 = error.'
    )

    action_group = parser.add_mutually_exclusive_group()
    action_group.add_argument('directory', nargs='?', help='Directory to search for image files')
    action_group.add_argument('--list-sessions', action='store_true', help='List all saved sessions')
    action_group.add_argument('--check-file', type=str, help='Check a specific file for corruption (useful for testing)')

    parser.add_argument('--delete', action='store_true', help='Delete corrupt image files (without this flag, nothing is deleted or moved)')
    parser.add_argument('--move-to', type=str, help='Move corrupt files to this directory instead of deleting them (never overwrites)')
    parser.add_argument('--dry-run', action='store_true', help='Do not modify any image: no delete, move or repair (preview only)')
    parser.add_argument('--workers', type=int, default=None, help='Number of worker processes (default: CPU count)')
    parser.add_argument('--non-recursive', action='store_true', help='Only search in the specified directory, not subdirectories')
    parser.add_argument('--output', type=str, help='Save list of corrupt files to this file')
    parser.add_argument('--verbose', '-v', action='store_true', help='Enable verbose logging')
    parser.add_argument('--no-color', action='store_true', help='Disable colored output')
    parser.add_argument('--version', action='version', version=f'Bad Image Finder v{VERSION} by Richard Young')

    repair_group = parser.add_argument_group('Repair options')
    repair_group.add_argument('--repair', action='store_true', help='Attempt to repair corrupt image files in place (re-encode; use --backup-dir)')
    repair_group.add_argument('--backup-dir', type=str, help='Directory to store backups of files before repair (repair is aborted if the backup fails)')
    repair_group.add_argument('--repair-report', type=str, help='Save list of repaired files to this file')

    format_group = parser.add_argument_group('Image format options')
    format_group.add_argument('--formats', type=str.upper, nargs='+', choices=list(SUPPORTED_FORMATS.keys()),
                              metavar='FORMAT',
                              help=f'Image formats to check, case-insensitive (default: all; choices: {", ".join(SUPPORTED_FORMATS)})')
    format_group.add_argument('--jpeg', action='store_true', help='Check JPEG files only')
    format_group.add_argument('--png', action='store_true', help='Check PNG files only')
    format_group.add_argument('--tiff', action='store_true', help='Check TIFF files only')
    format_group.add_argument('--gif', action='store_true', help='Check GIF files only')
    format_group.add_argument('--bmp', action='store_true', help='Check BMP files only')

    validation_group = parser.add_argument_group('Validation options')
    validation_group.add_argument('--thorough', action='store_true',
                                  help='Perform thorough image validation (slower but catches more subtle corruption)')
    validation_group.add_argument('--sensitivity', type=str, choices=['low', 'medium', 'high'], default='medium',
                                  help='Set validation sensitivity level: low (basic checks), medium (standard checks), high (most strict)')
    validation_group.add_argument('--ignore-eof', action='store_true',
                                  help='Ignore missing end-of-file markers (useful for truncated but viewable files)')
    validation_group.add_argument('--check-visual', action='store_true',
                                  help='Analyze image content to detect visible corruption like gray/black areas')
    validation_group.add_argument('--visual-strictness', type=str, choices=['low', 'medium', 'high'], default='medium',
                                  help='Visual corruption heuristic: low (flags only large uniform areas), medium (balanced), high (most aggressive, more false positives). Visually flagged files are never deleted; use --move-to to quarantine them')

    security_group = parser.add_argument_group('Security options')
    security_group.add_argument('--security-checks', action='store_true',
                                help='Enable enhanced security validation (file size limit, dimension checks, format verification)')
    security_group.add_argument('--max-file-size', type=int, default=MAX_FILE_SIZE,
                                help=f'With --security-checks, skip (never delete) files larger than this many bytes '
                                     f'(default: {MAX_FILE_SIZE} = {humanize.naturalsize(MAX_FILE_SIZE, binary=True)})')
    security_group.add_argument('--max-pixels', type=int, default=MAX_IMAGE_PIXELS,
                                help=f'Skip (never delete) images with more than this many pixels '
                                     f'(default: {MAX_IMAGE_PIXELS:,} = ~{MAX_IMAGE_PIXELS / 1e6:.0f} MP, Pillow\'s decompression-bomb limit)')

    progress_group = parser.add_argument_group('Progress options')
    progress_group.add_argument('--save-interval', type=int, default=5,
                                help='Save progress every N minutes (0 to disable periodic saving)')
    progress_group.add_argument('--progress-dir', type=str, default=DEFAULT_PROGRESS_DIR,
                                help='Directory to store progress files')
    progress_group.add_argument('--resume', type=str, metavar='SESSION_ID',
                                help='Resume from a previously saved session')
    return parser


def _check_single_file(file_path):
    """--check-file: print a detailed report. Returns 0 if valid, 1 otherwise."""
    if not os.path.exists(file_path):
        logging.error(f"Error: File not found: {file_path}")
        return 2

    print(f"\n{colorama.Style.BRIGHT}Checking file: {file_path}{colorama.Style.RESET_ALL}\n")

    print(f"{colorama.Fore.CYAN}Basic validation:{colorama.Style.RESET_ALL}")
    try:
        with Image.open(file_path) as img:
            print(f"\u2713 File can be opened by PIL")
            print(f"  Format: {img.format}")
            print(f"  Mode: {img.mode}")
            print(f"  Size: {img.size[0]}x{img.size[1]}")
        try:
            with Image.open(file_path) as img:
                img.verify()
            print(f"\u2713 Header verification passed")
        except Exception as e:
            print(f"\u274c Header verification failed: {str(e)}")
    except Exception as e:
        print(f"\u274c Cannot open file with PIL: {str(e)}")

    if file_path.lower().endswith(tuple(SUPPORTED_FORMATS['JPEG'])):
        print(f"\n{colorama.Fore.CYAN}JPEG structure checks:{colorama.Style.RESET_ALL}")
        is_valid, msg = check_jpeg_structure(file_path)
        print(f"\u2713 JPEG structure valid: {msg}" if is_valid else f"\u274c JPEG structure invalid: {msg}")
    elif file_path.lower().endswith(tuple(SUPPORTED_FORMATS['PNG'])):
        print(f"\n{colorama.Fore.CYAN}PNG structure checks:{colorama.Style.RESET_ALL}")
        is_valid, msg = check_png_structure(file_path)
        print(f"\u2713 PNG structure valid: {msg}" if is_valid else f"\u274c PNG structure invalid: {msg}")

    print(f"\n{colorama.Fore.CYAN}Full decode test:{colorama.Style.RESET_ALL}")
    is_valid, msg = try_full_decode_check(file_path)
    print(f"\u2713 Full decode test passed: {msg}" if is_valid else f"\u274c Full decode test failed: {msg}")

    print(f"\n{colorama.Fore.CYAN}External tools check:{colorama.Style.RESET_ALL}")
    is_valid, msg = try_external_tools(file_path)
    print(f"\u2713 External tools: {msg}" if is_valid else f"\u274c External tools: {msg}")

    print(f"\n{colorama.Fore.CYAN}Visual content analysis:{colorama.Style.RESET_ALL}")
    is_visually_corrupt, vis_msg = check_visual_corruption(file_path)
    print(f"\u274c {vis_msg}" if is_visually_corrupt else f"\u2713 No visual corruption detected: {vis_msg}")

    print(f"\n{colorama.Fore.CYAN}Final verdict:{colorama.Style.RESET_ALL}")
    is_valid_basic = is_valid_image(file_path, thorough=False)
    is_valid_thorough = is_valid_image(file_path, thorough=True)
    is_valid_visual = not is_visually_corrupt

    if is_valid_basic and is_valid_thorough and is_valid_visual:
        print(f"{colorama.Fore.GREEN}This file appears to be valid by all checks.{colorama.Style.RESET_ALL}")
        return 0
    if not is_valid_visual:
        print(f"{colorama.Fore.RED}This file shows visible corruption in the image content.{colorama.Style.RESET_ALL}")
        print(f"Recommendation: Use --check-visual to detect this type of corruption.")
    elif is_valid_basic and not is_valid_thorough:
        print(f"{colorama.Fore.YELLOW}This file passes basic validation but fails thorough checks.{colorama.Style.RESET_ALL}")
        print(f"Recommendation: Use --thorough mode to detect this type of corruption.")
    else:
        print(f"{colorama.Fore.RED}This file is corrupt and would be detected by the basic scan.{colorama.Style.RESET_ALL}")
    return 1


def main(argv=None):
    """Entry point. Returns an exit status: 0 clean, 1 corrupt files found, 2 error."""
    if argv is None:
        argv = sys.argv[1:]
    argv = list(argv)

    if len(argv) == 1 and argv[0].lower() == 'q':
        print(f"{colorama.Fore.YELLOW}Exiting 2PAC. Stay safe!{colorama.Style.RESET_ALL}")
        return 0

    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.resume:
        try:
            validate_session_id(args.resume)
        except ValueError as e:
            parser.error(str(e))
    if args.delete and args.move_to:
        parser.error("Cannot use both --delete and --move-to options")

    if not args.no_color:
        print_banner()
    setup_logging(args.verbose, args.no_color)

    if args.check_file:
        return _check_single_file(args.check_file)

    if args.list_sessions:
        sessions = list_saved_sessions(args.progress_dir)
        if sessions:
            print(f"\n{colorama.Style.BRIGHT}Saved Sessions:{colorama.Style.RESET_ALL}")
            for session in sessions:
                try:
                    ts = datetime.fromisoformat(session['timestamp']).strftime('%Y-%m-%d %H:%M:%S')
                except ValueError:
                    ts = session['timestamp']
                print(f"\n{colorama.Fore.CYAN}Session ID: {session['id']}{colorama.Style.RESET_ALL}")
                print(f"  Created: {ts}")
                print(f"  Directory: {session['directory']}")
                print(f"  Formats: {', '.join(session['formats'])}")
                print(f"  Progress: {session['processed_count']} files processed, "
                      f"{session['bad_count']} corrupt, {session['repaired_count']} repaired")

                resume_cmd = f"ratfinder scan {shlex.quote(session['directory'])} --resume {session['id']}"
                if os.path.exists(session['directory']):
                    print(f"  {colorama.Fore.GREEN}Resume command: {resume_cmd}{colorama.Style.RESET_ALL}")
                else:
                    print(f"  {colorama.Fore.YELLOW}Directory no longer exists, cannot resume{colorama.Style.RESET_ALL}")
        else:
            print("No saved sessions found.")
        return 0

    if not args.directory and not args.resume:
        logging.error("Error: You must specify a directory to scan or use --resume to continue a session")
        return 2

    formats = []
    if args.formats:
        formats = list(args.formats)
    elif args.jpeg:
        formats.append('JPEG')
    elif args.png:
        formats.append('PNG')
    elif args.tiff:
        formats.append('TIFF')
    elif args.gif:
        formats.append('GIF')
    elif args.bmp:
        formats.append('BMP')
    recursive = not args.non_recursive

    directory = None
    if args.resume and not args.directory:
        progress = load_progress(args.resume, args.progress_dir)
        if not progress:
            logging.error(f"Could not load session {args.resume}")
            return 2
        directory = Path(progress['directory'])
        if not formats and progress.get('formats'):
            formats = list(progress['formats'])
        recursive = progress.get('recursive', recursive)
        logging.info(f"Using directory from saved session: {directory}")
    else:
        directory = Path(args.directory)

    if not formats:
        formats = list(DEFAULT_FORMATS)

    if not directory.exists() or not directory.is_dir():
        logging.error(f"Error: {directory} is not a valid directory")
        return 2

    no_write = args.dry_run
    dry_run = no_write or not (args.delete or args.move_to)

    if args.repair:
        if no_write:
            logging.info(f"{colorama.Fore.MAGENTA}REPAIR PREVIEW{colorama.Style.RESET_ALL}: --dry-run set, no files will be repaired")
        else:
            logging.info(f"{colorama.Fore.MAGENTA}REPAIR MODE{colorama.Style.RESET_ALL}: Corrupt files will be re-encoded in place")
            if not args.backup_dir:
                logging.warning("No --backup-dir given: originals of repaired files will not be kept")

        repairable_formats = [fmt for fmt in formats if fmt in REPAIRABLE_FORMATS]
        if repairable_formats:
            logging.info(f"Repairable formats: {', '.join(repairable_formats)}")
        else:
            logging.warning("None of the selected formats support repair")

    if dry_run:
        logging.info(f"{colorama.Fore.YELLOW}DRY RUN MODE{colorama.Style.RESET_ALL}: No files will be deleted or moved")
    elif args.move_to:
        logging.info(f"{colorama.Fore.BLUE}MOVE MODE{colorama.Style.RESET_ALL}: Corrupt files will be moved to {args.move_to}")
    else:
        logging.info(f"{colorama.Fore.RED}DELETE MODE{colorama.Style.RESET_ALL}: Corrupt files will be permanently deleted")

    if args.save_interval > 0:
        logging.info(f"{colorama.Fore.CYAN}PROGRESS SAVING{colorama.Style.RESET_ALL}: Every {args.save_interval} minutes")
    else:
        logging.info("Periodic progress saving is disabled")

    if args.resume:
        logging.info(f"{colorama.Fore.CYAN}RESUMING{colorama.Style.RESET_ALL}: From session {args.resume}")

    if args.thorough:
        logging.info(f"{colorama.Fore.MAGENTA}THOROUGH MODE{colorama.Style.RESET_ALL}: Using deep validation checks (slower but more accurate)")

    sensitivity_colors = {
        'low': colorama.Fore.GREEN,
        'medium': colorama.Fore.YELLOW,
        'high': colorama.Fore.RED
    }
    sensitivity_color = sensitivity_colors.get(args.sensitivity, colorama.Fore.YELLOW)
    logging.info(f"{sensitivity_color}SENSITIVITY: {args.sensitivity.upper()}{colorama.Style.RESET_ALL}")

    if args.ignore_eof:
        logging.info(f"{colorama.Fore.CYAN}IGNORING EOF MARKERS{colorama.Style.RESET_ALL}: Allowing truncated but viewable files")

    if args.check_visual:
        strictness_color = sensitivity_colors.get(args.visual_strictness, colorama.Fore.YELLOW)
        logging.info(f"{colorama.Fore.MAGENTA}VISUAL CHECK{colorama.Style.RESET_ALL}: "
                     f"Analyzing image content (strictness: {strictness_color}{args.visual_strictness.upper()}{colorama.Style.RESET_ALL})")

    if args.security_checks:
        logging.info(f"{colorama.Fore.RED}SECURITY CHECKS ENABLED{colorama.Style.RESET_ALL}: "
                     f"Skipping files over {humanize.naturalsize(args.max_file_size)} or "
                     f"{args.max_pixels:,} pixels; verifying format integrity")

    logging.info(f"Checking image formats: {', '.join(formats)}")
    logging.info(f"Searching for corrupt image files in {directory}")

    try:
        bad_files, repaired_files, total_size_saved = process_images(
            directory,
            formats,
            dry_run=dry_run,
            repair=args.repair,
            max_workers=args.workers,
            recursive=recursive,
            move_to=args.move_to,
            repair_dir=args.backup_dir,
            save_progress_interval=args.save_interval,
            resume_session=args.resume,
            progress_dir=args.progress_dir,
            thorough_check=args.thorough,
            sensitivity=args.sensitivity,
            ignore_eof=args.ignore_eof,
            check_visual=args.check_visual,
            visual_strictness=args.visual_strictness,
            enable_security_checks=args.security_checks,
            max_file_size=args.max_file_size,
            max_pixels=args.max_pixels,
            no_write=no_write,
        )

        count_color = colorama.Fore.RED if bad_files else colorama.Fore.GREEN
        logging.info(f"Found {count_color}{len(bad_files)}{colorama.Style.RESET_ALL} corrupt image files")

        if args.repair:
            repair_color = colorama.Fore.GREEN if repaired_files else colorama.Fore.YELLOW
            logging.info(f"Successfully repaired {repair_color}{len(repaired_files)}{colorama.Style.RESET_ALL} files")

            if args.repair_report and repaired_files:
                with open(args.repair_report, 'w') as f:
                    for file_path in repaired_files:
                        f.write(f"{file_path}\n")
                logging.info(f"Saved list of repaired files to {args.repair_report}")

        savings_color = colorama.Fore.GREEN if total_size_saved > 0 else colorama.Fore.RESET
        logging.info(f"Total space savings: {savings_color}{humanize.naturalsize(total_size_saved)}{colorama.Style.RESET_ALL}")

        if not args.no_color:
            print(f"\n{colorama.Fore.CYAN}2PAC v{VERSION} by Richard Young{colorama.Style.RESET_ALL}")
            print(f"{colorama.Fore.YELLOW}\"{random.choice(QUOTES)}\"{colorama.Style.RESET_ALL}")

        if args.output and bad_files:
            with open(args.output, 'w') as f:
                for file_path in bad_files:
                    f.write(f"{file_path}\n")
            logging.info(f"Saved list of corrupt files to {args.output}")

        if bad_files and dry_run:
            logging.info("Run with --delete to remove these files or --move-to to relocate them")

        return 1 if bad_files else 0

    except KeyboardInterrupt:
        logging.info("Operation cancelled by user")
        return 130
    except Exception as e:
        logging.error(f"Error: {str(e)}")
        if args.verbose:
            import traceback
            traceback.print_exc()
        return 2


if __name__ == "__main__":
    sys.exit(main())
