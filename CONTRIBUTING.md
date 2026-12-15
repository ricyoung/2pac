# Contributing

Thank you for helping. Bug reports, fixes, new detectors and better wording are all welcome.

## Setting up

```bash
git clone https://github.com/ricyoung/2pac.git
cd 2pac
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

The tests run on Python 3.11 and 3.13 for every pull request. `python app.py` starts the web
app on <http://127.0.0.1:7860>.

## What a change needs

- **Tests.** A fix comes with a test that fails without it. A new hiding method needs a
  round trip (hide, extract, compare), a wrong-password case and a too-large case; a new
  detector needs a check on clean images as well as on ones it should catch.
- **Measured claims.** Numbers in the README, the web app or a docstring (capacity,
  detection rates, false alarms) come from a run anyone can repeat, such as
  `benchmarks/run_benchmark.py`. Say what was measured and on what. If a change affects
  detection, run the benchmark and update `benchmarks/README.md`.
- **Plain wording.** The web app is for people who have never heard of LSB. Say what
  something does, not how it is built, and keep the research terms for the "How it works"
  tab and the README.
- **No new outside requests from the web app.** It serves its own fonts and calls no other
  service; keep it that way.
- **Pinned dependencies.** Runtime versions are pinned in `requirements.txt` (what the Space
  installs) and given as lower bounds in `pyproject.toml`. GitHub Actions are pinned to
  commit hashes; a test checks this.

## The learned detector

Its weights (`learned_detector/*.npz`) are rebuilt by `benchmarks/train_learned_detector.py`;
see [benchmarks/README.md](benchmarks/README.md). A change to the features changes the model
format, so retrain both models in the same pull request, and check the photos and their terms
before training on a new collection: the weights ship with the package.

## Licence

2PAC is released under the [2PAC OpenRAIL-S License](LICENSE), which permits use and
modification but forbids harmful uses. By opening a pull request you agree that your
contribution is released under the same licence.

Security problems go through [SECURITY.md](SECURITY.md), not public issues.
