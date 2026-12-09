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
import sys

from steg_embedder import StegEmbedder
from dct_steg import DctStegEmbedder
from rdh_embedder import RdhEmbedder


def cmd_hide(args):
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
    p_hide.add_argument('--data', required=True, help='Text to hide')
    p_hide.add_argument('--output', help='Output path (default: <input>_stego.png)')
    p_hide.add_argument('--password', help='Encrypt with AES-256-GCM (Argon2id key derivation)')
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
    p_ext.add_argument('--password', help='Decryption password')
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
