#!/usr/bin/env python3
"""
2PAC — Steganography CLI

Hide text or a file inside an image, and get it back out.

Usage:
    2pac hide --image photo.png --data "secret message" --output out.png
    2pac hide --image photo.png --file report.pdf --password --output out.png
    2pac extract --image out.png --password
    2pac extract --image out.png --password --save report.pdf
    2pac upgrade --image old.png --password --output new.png
"""

import argparse
import getpass
import os
import sys
import tempfile

import stego_payload as sp
from dct_steg import DctStegEmbedder
from rdh_embedder import RdhEmbedder
from steg_embedder import StegEmbedder
from adaptive_steg import AdaptiveStegEmbedder
from jpeg_adaptive_steg import JpegAdaptiveStegEmbedder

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
    """What to hide: --data, --data-file (``-`` reads stdin), or --file."""
    if args.file is not None:
        return sp.Payload.from_file(args.file)
    if args.data is not None:
        return args.data
    if args.data_file == '-':
        return sys.stdin.read()
    with open(args.data_file, encoding='utf-8') as f:
        return f.read()


def _refuse_overwrite(path, force):
    """True (after printing why) if ``path`` exists and --force was not given."""
    if os.path.lexists(path) and not force:
        print(f"Refusing to overwrite {path}. Choose another path or add --force.", file=sys.stderr)
        return True
    return False


def cmd_hide(args):
    suffix = '.jpg' if args.jpeg_adaptive else '.png'
    output = args.output or os.path.splitext(args.image)[0] + '_stego' + suffix
    if args.jpeg_adaptive and not output.lower().endswith(('.jpg', '.jpeg')):
        print("--jpeg-adaptive writes a JPEG: give --output a .jpg name.", file=sys.stderr)
        return 1
    if not args.jpeg_adaptive and output.lower().endswith(('.jpg', '.jpeg')):
        print("This method writes a PNG: saving it as a JPEG would destroy the hidden data. "
              "Give --output a .png name, or use --jpeg-adaptive to hide inside a JPEG.",
              file=sys.stderr)
        return 1
    if _refuse_overwrite(output, args.force):
        return 1
    password = resolve_password(args.password, confirm=True)
    secret = read_secret(args)

    if args.jpeg_adaptive:
        success, msg, stats = JpegAdaptiveStegEmbedder().embed_data(
            args.image, secret, output, password=password, quality=args.jpeg_quality)
    elif args.adaptive:
        success, msg, stats = AdaptiveStegEmbedder().embed_data(args.image, secret, output, password=password)
    elif args.rdh:
        success, msg, stats = RdhEmbedder().embed_data(args.image, secret, output, password=password)
    elif args.dct:
        success, msg, stats = DctStegEmbedder().embed_data(args.image, secret, output, password=password)
    else:
        success, msg, stats = StegEmbedder().embed_data(
            args.image, secret, output, password=password,
            bits_per_channel=args.bits, scatter=args.scatter, matching=args.matching)

    print(msg)
    if success:
        print(f"Output: {output}")
        print(f"Stats: {stats}")
        if not password:
            print("Note: no password was given, so anyone who knows 2PAC can find and read this payload.")
    return 0 if success else 1


def _extract(args, password):
    if args.jpeg_adaptive:
        return JpegAdaptiveStegEmbedder().extract_payload(args.image, password=password)
    if args.adaptive:
        return AdaptiveStegEmbedder().extract_payload(args.image, password=password)
    if args.rdh:
        return RdhEmbedder().extract_payload(
            args.image, password=password, restore_path=getattr(args, 'restore', None))
    if args.dct:
        return DctStegEmbedder().extract_payload(args.image, password=password)
    return StegEmbedder().extract_payload(
        args.image, password=password, bits_per_channel=args.bits, scatter=args.scatter)


def cmd_extract(args):
    if args.save and _refuse_overwrite(args.save, args.force):
        return 1
    success, msg, payload = _extract(args, resolve_password(args.password))
    # Status goes to stderr so stdout carries only the extracted text.
    print(msg, file=sys.stderr)
    if not success:
        return 1

    if args.save:
        # The path is the user's choice; the embedded file name is untrusted
        # and only ever shown, never used as a path.
        with open(args.save, 'wb') as f:
            f.write(payload.data)
        print(f"Saved {len(payload.data)} bytes to {args.save}", file=sys.stderr)
    elif payload.is_file:
        print(f"This is a file ('{payload.filename}'). Run again with --save PATH to write it.",
              file=sys.stderr)
        return 1
    else:
        print(payload.text)
    return 0


def cmd_upgrade(args):
    """Re-hide an old payload (XOR-protected or unprotected) in the current format."""
    if _refuse_overwrite(args.output, args.force):
        return 1
    password = resolve_password(args.password)
    embedder = StegEmbedder()
    ok, msg, payload = embedder.extract_payload(
        args.image, password=password, bits_per_channel=args.bits, scatter=args.scatter)
    if not ok and password:
        # An unprotected payload is refused when a password is given; for an
        # upgrade the user is adding the password, so read it without one.
        ok, msg, payload = embedder.extract_payload(
            args.image, bits_per_channel=args.bits, scatter=args.scatter)
    if not ok:
        print(msg, file=sys.stderr)
        return 1
    # Scrub the old payload first: otherwise it, or part of it, would stay
    # readable beside the new one (always, if it was scattered).
    fd, scrubbed = tempfile.mkstemp(suffix='.png')
    os.close(fd)
    try:
        source = args.image
        for old_password in (password, None):
            if embedder.wipe_open_payload(args.image, scrubbed, old_password, args.bits, args.scatter):
                source = scrubbed
                break
        ok, msg, stats = embedder.embed_data(
            source, payload, args.output, password=password,
            bits_per_channel=args.bits, scatter=args.scatter)
    finally:
        os.unlink(scrubbed)
    print(msg)
    if ok:
        print(f"Output: {args.output}")
        print("Re-hidden in the current format" +
              (" (AES-256-GCM, no marker)." if password else
               " without a password: it is still readable by anyone who knows 2PAC."))
    return 0 if ok else 1


def build_parser():
    parser = argparse.ArgumentParser(
        prog='2pac',
        description='2PAC — Hide text or a file inside an image, or extract it.',
    )
    sub = parser.add_subparsers(dest='command', required=True)

    password_help = ('Give --password with no value to be prompted (or to use $TWOPAC_PASSWORD); '
                     'a value on the command line is visible in shell history and the process list')

    p_hide = sub.add_parser('hide', help='Hide text or a file inside an image')
    p_hide.add_argument('--image', required=True, help='Input image path')
    secret = p_hide.add_mutually_exclusive_group(required=True)
    secret.add_argument('--data', help='Text to hide (visible in shell history; prefer --data-file)')
    secret.add_argument('--data-file', metavar='PATH',
                        help='Read the text to hide from a UTF-8 file, or "-" for stdin')
    secret.add_argument('--file', metavar='PATH',
                        help='Hide a file (any type); its name travels with it')
    p_hide.add_argument('--output', help='Output path (default: <input>_stego.png)')
    p_hide.add_argument('--force', action='store_true', help='Overwrite the output file if it exists')
    p_hide.add_argument('--password', nargs='?', const=_PROMPT,
                        help='Encrypt with AES-256-GCM (Argon2id). The payload then has no marker '
                             'and cannot be recognised without the password. ' + password_help)
    p_hide.add_argument('--dct', action='store_true',
                        help='Hide in DCT coefficients: lower capacity, survives JPEG re-save at quality ~95')
    p_hide.add_argument('--bits', type=int, default=1, choices=range(1, 5), metavar='{1-4}',
                        help='LSB bits per channel (default: 1)')
    p_hide.add_argument('--quality', type=int, default=95, help=argparse.SUPPRESS)  # legacy, ignored
    p_hide.add_argument('--scatter', action='store_true',
                        help='Scatter bits over a pseudo-random pixel order (defeats the sequential '
                             'chi-square attack). Secret only with --password')
    p_hide.add_argument('--matching', action='store_true',
                        help='LSB matching (±1) instead of replacement: defeats RS/SPA/WS/chi-square detectors (1 bit only)')
    p_hide.add_argument('--rdh', action='store_true',
                        help='Reversible data hiding (lossless, lower capacity; not covert)')
    p_hide.add_argument('--adaptive', action='store_true',
                        help='Content-adaptive: far fewer changes, placed in texture and noise where '
                             'they hide best. Needs --password; about half of LSB capacity')
    p_hide.add_argument('--jpeg-adaptive', action='store_true',
                        help='Content-adaptive inside a JPEG (J-UNIWARD costs): the output is a JPEG '
                             'and survives copying and uploading as long as nothing recompresses '
                             'it. Needs --password and the jpeglib package')
    p_hide.add_argument('--jpeg-quality', type=int, default=90, metavar='Q',
                        help='With --jpeg-adaptive: quality used when the input is not a JPEG yet '
                             '(default: 90; a JPEG input keeps its own quality)')
    p_hide.set_defaults(func=cmd_hide)

    p_ext = sub.add_parser('extract', help='Extract hidden text or a file from an image')
    p_ext.add_argument('--image', required=True, help='Image to extract from')
    p_ext.add_argument('--password', nargs='?', const=_PROMPT, help='Decryption password. ' + password_help)
    p_ext.add_argument('--save', metavar='PATH', help='Write the extracted text or file to PATH')
    p_ext.add_argument('--force', action='store_true', help='Overwrite --save PATH if it exists')
    p_ext.add_argument('--dct', action='store_true', help='DCT extraction (default: LSB)')
    p_ext.add_argument('--bits', type=int, default=1, choices=range(1, 5), metavar='{1-4}',
                       help='LSB bits per channel (default: 1)')
    p_ext.add_argument('--scatter', action='store_true', help='Use scattered pixel order (must match embedding)')
    p_ext.add_argument('--rdh', action='store_true', help='Extract from reversible data hiding image')
    p_ext.add_argument('--restore', help='Save restored original image to this path (RDH only)')
    p_ext.add_argument('--adaptive', action='store_true', help='Extract from a content-adaptive image')
    p_ext.add_argument('--jpeg-adaptive', action='store_true',
                       help='Extract from a JPEG made with --jpeg-adaptive')
    p_ext.set_defaults(func=cmd_extract)

    p_up = sub.add_parser(
        'upgrade',
        help='Re-hide an old LSB payload in the current format',
        description='Images hidden with old versions used a weak XOR cipher, or no protection, and '
                    'carry a visible marker. This reads such an LSB payload and writes it back into '
                    'the same image in the current format. For RDH images, extract with --restore '
                    'and hide again.')
    p_up.add_argument('--image', required=True, help='Old stego image')
    p_up.add_argument('--output', required=True, help='Where to write the upgraded image')
    p_up.add_argument('--force', action='store_true', help='Overwrite the output file if it exists')
    p_up.add_argument('--password', nargs='?', const=_PROMPT,
                      help='Password of the old payload; it also protects the new one. ' + password_help)
    p_up.add_argument('--bits', type=int, default=1, choices=range(1, 5), metavar='{1-4}',
                      help='LSB bits per channel of the old payload (default: 1)')
    p_up.add_argument('--scatter', action='store_true', help='The old payload was scattered')
    p_up.set_defaults(func=cmd_upgrade)
    return parser


def _one_method(parser, args):
    """--adaptive, --jpeg-adaptive, --dct and --rdh are separate methods; the LSB
    switches belong to none of them."""
    chosen = [name for name in ('adaptive', 'jpeg_adaptive', 'dct', 'rdh') if getattr(args, name, False)]
    if len(chosen) > 1:
        parser.error('choose one of ' + ', '.join('--' + name.replace('_', '-') for name in chosen))
    if chosen:
        clash = [flag for flag, on in (('--scatter', getattr(args, 'scatter', False)),
                                       ('--matching', getattr(args, 'matching', False)),
                                       ('--bits', getattr(args, 'bits', 1) != 1)) if on]
        if clash:
            parser.error(f"{', '.join(clash)} only apply to plain LSB, not "
                         f"--{chosen[0].replace('_', '-')}")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    _one_method(parser, args)
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
