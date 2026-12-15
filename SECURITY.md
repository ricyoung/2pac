# Security

## Reporting a problem

Please report security problems privately, through GitHub:
<https://github.com/ricyoung/2pac/security/advisories/new>. Do not open a public issue for
them. Say what is affected, how to reproduce it, and what an attacker gains.

Only the latest release is supported.

## What counts

- **The payload format** (`stego_payload.py`): anything that lets someone read, alter or
  forge data hidden with a password without knowing it, tell such an image apart from a
  clean one by a marker or a fixed structure, or recover the password faster than by
  guessing through Argon2id.
- **Extraction**: a crafted image that makes `2pac extract`, RAT Finder or the web app write
  outside the folder it was given, run code, or use unbounded memory or time.
- **The web app** (`app.py`, the Hugging Face Space): anything that gets past its upload
  limits, shows untrusted text from an image as live markup, or exposes one visitor's files
  to another.
- **Image repair and scanning** (`find_bad_images`): anything that makes it change or delete
  a file it was not asked to touch.

## What does not

- **Detectability.** That a statistical test or a classifier can tell an image holds hidden
  data is a limit of steganography, measured in [benchmarks/README.md](benchmarks/README.md),
  not a vulnerability. So is data that does not survive recompression, resizing or a
  screenshot.
- **Data hidden without a password.** It carries a fixed marker on purpose, and anyone with
  2PAC can read it; the README says so.
- **Misuse.** Using 2PAC to cause harm breaks its licence ([LICENSE](LICENSE)); it is not a
  security problem in the software.
