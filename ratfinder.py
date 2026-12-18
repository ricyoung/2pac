#!/usr/bin/env python3
"""
RAT Finder — Image Analysis Tool

Detect hidden steganography in images. Find corrupt, truncated, and damaged files.

Usage:
    python ratfinder.py detect suspicious.png --sensitivity high
    python ratfinder.py scan ./photos --thorough --repair
    python ratfinder.py check broken.jpg --check-visual
"""

import argparse
import os
import sys

from twopac_utils import setup_logging


def cmd_detect(args):
    import rat_finder

    target = args.path
    if os.path.isfile(target):
        is_suspicious, confidence, details = rat_finder.analyze_image(
            target, sensitivity=args.sensitivity, learned=args.learned
        )

        verdict = "SUSPICIOUS" if is_suspicious else "NO HIDDEN DATA DETECTED"
        print(f"\n{verdict} — score {confidence:.1f}% (sensitivity: {args.sensitivity})")
        ws = details.get('weighted_stego_analysis', {}).get('details', {})
        if ws.get('estimated_rate', 0) >= rat_finder.RATE_THRESHOLDS['high']:
            print(f"Estimated LSB payload: {ws['estimated_rate'] * 100:.1f}% of capacity "
                  f"(~{ws.get('estimated_payload_bytes', 0):,} bytes)")
        print()
        for key, result in details.items():
            if isinstance(result, dict):
                susp = result.get('suspicious', False)
                conf = result.get('confidence', 0)
                status = "SUSPICIOUS" if susp else "clean"
                print(f"  {key}: {conf:.0f}% — {status}")
            else:
                print(f"  {key}: {result}")
        return 1 if is_suspicious else 0

    elif os.path.isdir(target):
        setup_logging(args.verbose, args.no_color)

        suspicious = rat_finder.analyze_images(
            target,
            sensitivity=args.sensitivity,
            recursive=not args.non_recursive,
            output_dir=args.reports_dir if args.visual_reports else None,
            max_workers=args.workers,
            learned=args.learned,
        )

        if suspicious:
            print(f"\nFound {len(suspicious)} suspicious images:")
            for s in suspicious:
                print(f"  {s['path']} — {s['confidence']:.1f}%")
            return 1
        else:
            print("No suspicious images found.")
            return 0
    else:
        print(f"Error: '{target}' is not a valid file or directory")
        return 1


def cmd_scan(args):
    from find_bad_images import main as scan_main

    argv = [args.directory]
    if args.thorough:
        argv.append('--thorough')
    if args.check_visual:
        argv.append('--check-visual')
    if args.sensitivity:
        argv.extend(['--sensitivity', args.sensitivity])
    if args.ignore_eof:
        argv.append('--ignore-eof')
    if args.non_recursive:
        argv.append('--non-recursive')
    if args.security_checks:
        argv.append('--security-checks')
    if args.repair:
        argv.append('--repair')
    if args.backup_dir:
        argv.extend(['--backup-dir', args.backup_dir])
    if args.move_to:
        argv.extend(['--move-to', args.move_to])
    if args.delete:
        argv.append('--delete')
    if args.dry_run:
        argv.append('--dry-run')
    if args.workers:
        argv.extend(['--workers', str(args.workers)])
    if args.formats:
        argv.extend(['--formats'] + args.formats)
    if args.resume:
        argv.extend(['--resume', args.resume])
    if args.progress_dir:
        argv.extend(['--progress-dir', args.progress_dir])
    if args.output:
        argv.extend(['--output', args.output])
    if args.verbose:
        argv.append('--verbose')
    if args.no_color:
        argv.append('--no-color')

    # 0 = clean, 1 = corrupt files found, 2 = error
    return scan_main(argv)


def cmd_check(args):
    from find_bad_images import is_valid_image, diagnose_image_issue

    path = args.file
    if not os.path.isfile(path):
        print(f"Error: '{path}' not found")
        return 1

    valid = is_valid_image(path, thorough=True,
                           sensitivity=args.sensitivity,
                           check_visual=args.check_visual)

    if valid:
        print(f"\n  VALID — {path}")
        print("  No structural or visual issues detected.")
        return 0

    issues = diagnose_image_issue(path)
    print(f"\n  ISSUES — {path}")
    if isinstance(issues, dict):
        for key, value in issues.items():
            print(f"  - {key}: {value}")
    elif isinstance(issues, tuple) and len(issues) == 2:
        issue_type, details = issues
        print(f"  - {issue_type.replace('_', ' ')}: {details}")
    else:
        print(f"  - {issues}")
    return 1


def main():
    parser = argparse.ArgumentParser(
        prog='ratfinder',
        description='RAT Finder — Detect steganography and corrupt images.',
    )
    parser.add_argument('--verbose', '-v', action='store_true', help='Debug logging')
    parser.add_argument('--no-color', action='store_true', help='Disable colored output')

    sub = parser.add_subparsers(dest='command', required=True)

    p_detect = sub.add_parser('detect', help='Detect steganography in images')
    p_detect.add_argument('path', help='File or directory to scan')
    p_detect.add_argument('--sensitivity', default='medium', choices=['low', 'medium', 'high'])
    p_detect.add_argument('--learned', action='store_true',
                          help='Also run the learned detector: it sees LSB matching and adaptive '
                               'hiding, but is reliable only on photos like its training set, so '
                               'it raises the score and never decides on its own')
    p_detect.add_argument('--non-recursive', action='store_true')
    p_detect.add_argument('--workers', type=int, default=os.cpu_count())
    p_detect.add_argument('--visual-reports', action='store_true')
    p_detect.add_argument('--reports-dir', help='Directory for visual reports')

    # Global flags may also be given after the subcommand; SUPPRESS keeps the
    # subparser from overwriting a value given before it.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--verbose', '-v', action='store_true', default=argparse.SUPPRESS, help='Debug logging')
    common.add_argument('--no-color', action='store_true', default=argparse.SUPPRESS, help='Disable colored output')

    p_scan = sub.add_parser('scan', parents=[common], help='Scan directory for corrupt images',
                            description='Exit status: 0 = clean, 1 = corrupt files found, 2 = error.')
    p_scan.add_argument('directory', help='Directory to scan')
    p_scan.add_argument('--thorough', action='store_true', help='Deep structure + decode checks')
    p_scan.add_argument('--check-visual', action='store_true', help='Detect visual corruption')
    p_scan.add_argument('--sensitivity', choices=['low', 'medium', 'high'])
    p_scan.add_argument('--ignore-eof', action='store_true', help='Accept truncated but viewable files')
    p_scan.add_argument('--non-recursive', action='store_true', help='Do not descend into subdirectories')
    p_scan.add_argument('--security-checks', action='store_true', help='Skip oversized files/images (never deleted)')
    p_scan.add_argument('--repair', action='store_true', help='Attempt repair (in place)')
    p_scan.add_argument('--backup-dir', help='Backup originals before repair')
    action = p_scan.add_mutually_exclusive_group()
    action.add_argument('--move-to', help='Move bad files to directory')
    action.add_argument('--delete', action='store_true', help='Delete corrupt files')
    p_scan.add_argument('--dry-run', action='store_true', help='Modify nothing (no delete/move/repair)')
    p_scan.add_argument('--workers', type=int)
    p_scan.add_argument('--formats', nargs='+', help='Formats to check, case-insensitive (JPEG PNG GIF ...)')
    p_scan.add_argument('--resume', help='Resume session ID')
    p_scan.add_argument('--progress-dir', help='Directory for session progress files')
    p_scan.add_argument('--output', help='Save results to file')

    p_check = sub.add_parser('check', parents=[common], help='Check a single image file')
    p_check.add_argument('file', help='Image file to check')
    p_check.add_argument('--check-visual', action='store_true', help='Detect visual corruption')
    p_check.add_argument('--sensitivity', default='medium', choices=['low', 'medium', 'high'])

    args = parser.parse_args()

    if args.command == 'detect':
        return cmd_detect(args)
    elif args.command == 'scan':
        return cmd_scan(args)
    elif args.command == 'check':
        return cmd_check(args)


if __name__ == '__main__':
    sys.exit(main())
