# 2PAC + RAT Finder

**2PAC** hides text or files inside images. **RAT Finder** detects hidden data in images and finds corrupt image files.

```bash
pip install twopac          # command-line tools: 2pac, ratfinder
pip install "twopac[web]"   # also the browser interface (python app.py from the repository)
```

```bash
# Hide a message, encrypted with a password you are prompted for
2pac hide --image photo.png --data "secret" --password --output out.png
2pac extract --image out.png --password

# Content-adaptive hiding: fewer, better-placed changes
2pac hide --image photo.png --file notes.pdf --adaptive --password --output out.png

# Look for hidden data, or check files for corruption
ratfinder detect suspicious.png
ratfinder check photo.jpg --check-visual
ratfinder scan photos/
```

Hiding methods: LSB replacement and LSB matching, content-adaptive embedding (HILL costs and syndrome-trellis codes), DCT quantization index modulation that survives JPEG re-saves, and reversible data hiding. Payloads can be encrypted with AES-256-GCM and an Argon2id-derived key.

RAT Finder combines weighted stego, chi-square, RS, sample pair, trailing data, known tool signatures, DCT lattice and other tests into one verdict.

- Live demo: <https://huggingface.co/spaces/richardyoung/2pac>
- Source and full documentation: <https://github.com/ricyoung/2pac>

## License

Released under the 2PAC OpenRAIL-S License: free to use, change and share, including commercially, but not for the harmful uses listed in Attachment A of the license (for example hiding abuse material, malware or stolen data, framing someone, or covert tracking). Because it restricts use, it is not an OSI open-source license. Full text: <https://github.com/ricyoung/2pac/blob/main/LICENSE>.

Created by Richard J. Young, University of Nevada, Las Vegas.
