# How the Hugging Face Space is deployed

The Space at <https://huggingface.co/spaces/richardyoung/2pac> is a copy of
this repository's `main` branch. Nothing is edited on the Space itself.

## What happens on a push to `main`

`.github/workflows/sync-to-hf.yml` runs two jobs:

1. **tests** - the full pytest suite on Python 3.11 and 3.13, plus a smoke
   test of the command-line tools. If anything fails, nothing is deployed.
2. **sync** - makes one fresh commit of the current files (no history, and
   without `tests/`, `.github/` and `requirements-dev.txt`) and force-pushes
   it to the Space. The Space then rebuilds and runs `app.py`.

Because the push is forced, anything changed directly on the Space is
overwritten by the next deploy.

## What the Space runs

The block at the top of `README.md` configures it:

| Setting | Meaning |
|---|---|
| `sdk: gradio`, `sdk_version` | The Gradio version the Space installs. Must equal the `gradio` pin in `requirements.txt`; `tests/test_packaging.py` fails if they differ |
| `python_version` | 3.11, one of the two versions CI tests |
| `app_file: app.py` | The entry point |

Every other dependency comes from `requirements.txt`, pinned to the exact
versions CI tested. When Dependabot proposes a Gradio update, change
`sdk_version` in `README.md` in the same pull request.

Optional Space variables (Settings → Variables and secrets):
`TWOPAC_MAX_FILE_MB` (default 25) and `TWOPAC_MAX_PIXELS` (default
25,000,000) set the upload limits. `TWOPAC_MAX_ADAPTIVE_PIXELS` (default
6,000,000) is the separate, lower limit for adaptive hiding, which does more
work per pixel.
`TWOPAC_COMPARE_PIXELS` (default 1,000,000) is the size the Compare tab
scales larger photos down to: it runs every method, every detector and a JPEG
round trip, about 10 seconds per megapixel on a laptop.

## How the page is styled

The look lives at the end of `app.py`: `theme` (colours and fonts as Gradio
theme variables, with light and dark values), `APP_CSS` (the header, the
numbered frames, verdict banners and tables) and `APP_HEAD`. They are passed
to `demo.launch()`, which is where Gradio 6 takes them.

The page uses three typefaces from Google Fonts (Barlow Condensed, IBM Plex
Sans, IBM Plex Mono), so a visitor's browser makes requests to
`fonts.googleapis.com` and `fonts.gstatic.com`. If they are blocked the page
falls back to system fonts and still works. To avoid the third-party request
altogether, remove `APP_HEAD` and the `GoogleFont` entries in `theme`.

The first tab's demo is computed once when the app starts (`_HERO`), so the
page opens with the three frames already filled in.

## The deploy token

The workflow authenticates with the repository secret `HF_TOKEN`
(GitHub → Settings → Secrets and variables → Actions).

Give that token as little power as possible. A classic "write" token can
change every model, dataset and Space in the account; this workflow only
needs to push to one Space.

1. On Hugging Face: Settings → Access Tokens → Create new token.
2. Choose the **Fine-grained** type.
3. Under repository permissions, select only `spaces/richardyoung/2pac`
   and grant **write access to contents/settings of selected repos**.
   Leave every other permission off.
4. Copy the token into the GitHub secret `HF_TOKEN`, replacing the old
   value, then revoke the old token on Hugging Face.

To check that it works, re-run the latest "Sync to Hugging Face Spaces"
workflow from the repository's Actions tab.

## First-time setup (only if the Space is ever recreated)

1. Create a Space named `2pac` under `richardyoung` at
   <https://huggingface.co/new-space>: SDK Gradio, CPU basic hardware.
2. Create the token and the `HF_TOKEN` secret as described above.
3. Push to `main` (or re-run the workflow). The first deploy fills the Space.

## Running the same app locally

```bash
pip install -r requirements.txt
python app.py        # http://localhost:7860
```
