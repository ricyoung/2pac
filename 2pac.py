#!/usr/bin/env python3
"""
2PAC — Steganography Tool

Hide secret data inside images. Extract hidden data from images.

Usage:
    python 2pac.py hide --image photo.png --data "secret message" --output out.png
    python 2pac.py extract --image out.png --password hunter2
"""

import argparse
import os
import getpass
import sys

from steg_embedder import StegEmbedder
from dct_steg import DctStegEmbedder
from rdh_embedder import RdhEmbedder


_PROMPT = object()   # --password given without a value


def resolve_password(value, confirm=False):
    """Turn the --password argument into a password (or None).

    ``--password VALUE`` still works, but the value is visible in the shell
    history and to other users through the process list. ``--password``
    alone reads $TWOPAC_PASSWORD, or prompts without echo.
    """
    if value is not _PROMPT:
        return value
    env = os.environ.get('TWOPAC_PASSWORD')
    if env:
        return env
    try:
        password = getpass.getpass('Password: ')
        if confirm and getpass.getpass('Repeat password: ') != password:
            raise SystemExit('Passwords do not match.')
    except EOFError:
        raise SystemExit('No terminal to ask for the password on; set TWOPAC_PASSWORD instead.')
    if not password:
        raise SystemExit('Empty password.')
    return password


def read_secret(args):
    """The text to hide: --data, or --data-file (``-`` reads stdin)."""
    if args.data is not None:
        return args.data
    if args.data_file == '-':
        return sys.stdin.read()
    with open(args.data_file, encoding='utf-8') as f:
        return f.read()


def cmd_hide(args):
    args.password = resolve_password(args.password, confirm=True)
    args.data = read_secret(args)
    output = args.output or os.path.splitext(args.image)[0] + '_stego.png'

    if args.rdh:
        embedder = RdhEmbedder()
        success, msg, stats = embedder.embed_data(
            args.image, args.data, output, password=args.password
        )
    elif args.dct:
        embedder = DctStegEmbedder()
        success, msg, stats = embedder.embed_data(
            args.image, args.data, output, password=args.password
        )
    else:
        embedder = StegEmbedder()
        success, msg, stats = embedder.embed_data(
            args.image, args.data, output,
            password=args.password,
            bits_per_channel=args.bits,
            scatter=args.scatter,
            matching=args.matching,
        )

    print(msg)
    if success:
        print(f"Output: {output}")
        print(f"Stats: {stats}")
    return 0 if success else 1


def cmd_extract(args):
    args.password = resolve_password(args.password)
    if args.rdh:
        embedder = RdhEmbedder()
        restore = getattr(args, 'restore', None)
        success, msg, data = embedder.extract_data(
            args.image, password=args.password, restore_path=restore
        )
    elif args.dct:
        embedder = DctStegEmbedder()
        success, msg, data = embedder.extract_data(
            args.image, password=args.password
        )
    else:
        embedder = StegEmbedder()
        success, msg, data = embedder.extract_data(
            args.image, password=args.password,
            bits_per_channel=args.bits,
            scatter=args.scatter
        )

    print(msg)
    if success:
        print(data)
    return 0 if success else 1


def main():
    parser = argparse.ArgumentParser(
        prog='2pac',
        description='2PAC — Hide data inside images, or extract hidden data.',
    )
    sub = parser.add_subparsers(dest='command', required=True)

    p_hide = sub.add_parser('hide', help='Hide data inside an image')
    p_hide.add_argument('--image', required=True, help='Input image path')
    secret = p_hide.add_mutually_exclusive_group(required=True)
    secret.add_argument('--data', help='Text to hide (visible in shell history; prefer --data-file)')
    secret.add_argument('--data-file', metavar='PATH',
                        help='Read the text to hide from a UTF-8 file, or "-" for stdin')
    p_hide.add_argument('--output', help='Output path (default: <input>_stego.png)')
    p_hide.add_argument('--password', nargs='?', const=_PROMPT,
                        help='Encrypt with AES-256-GCM (Argon2id key derivation). Give --password '
                             'with no value to be prompted (or to use $TWOPAC_PASSWORD); a value on '
                             'the command line is visible in shell history and the process list')
    p_hide.add_argument('--dct', action='store_true',
                        help='Hide in DCT coefficients: lower capacity, survives JPEG re-save at quality ~95')
    p_hide.add_argument('--bits', type=int, default=1, choices=range(1, 5), metavar='{1-4}',
                        help='LSB bits per channel (default: 1)')
    p_hide.add_argument('--quality', type=int, default=95, help=argparse.SUPPRESS)  # legacy, ignored
    p_hide.add_argument('--scatter', action='store_true',
                        help='Scatter bits over a password-seeded pixel order (defeats the sequential chi-square attack)')
    p_hide.add_argument('--matching', action='store_true',
                        help='LSB matching (±1) instead of replacement: defeats RS/SPA/WS/chi-square detectors (1 bit only)')
    p_hide.add_argument('--rdh', action='store_true', help='Use reversible data hiding (lossless, lower capacity)')

    p_ext = sub.add_parser('extract', help='Extract hidden data from an image')
    p_ext.add_argument('--image', required=True, help='Image to extract from')
    p_ext.add_argument('--password', nargs='?', const=_PROMPT,
                       help='Decryption password. Give --password with no value to be prompted '
                            '(or to use $TWOPAC_PASSWORD)')
    p_ext.add_argument('--dct', action='store_true', help='DCT extraction (default: LSB)')
    p_ext.add_argument('--bits', type=int, default=1, choices=range(1, 5), metavar='{1-4}',
                       help='LSB bits per channel (default: 1)')
    p_ext.add_argument('--scatter', action='store_true', help='Use scattered pixel order (must match embedding)')
    p_ext.add_argument('--rdh', action='store_true', help='Extract from reversible data hiding image')
    p_ext.add_argument('--restore', help='Save restored original image to this path (RDH only)')

    args = parser.parse_args()

    if args.command == 'hide':
        return cmd_hide(args)
    elif args.command == 'extract':
        return cmd_extract(args)


if __name__ == '__main__':
    sys.exit(main())
