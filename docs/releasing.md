# Releasing 2PAC

A release does three things: it publishes the package to PyPI (`pip install twopac`), it archives that exact version on Zenodo with a DOI people can cite, and it leaves a tagged GitHub release. All three start from publishing a GitHub release.

## One-time setup (done once by the repository owner)

### PyPI

The release workflow (`.github/workflows/release.yml`) uploads with PyPI *trusted publishing*: PyPI checks a short-lived token that GitHub issues to that workflow, so no PyPI password or API token is stored in GitHub.

1. Sign in at <https://pypi.org> (create an account and turn on two-factor authentication if needed).
2. Go to **Your account → Publishing → Add a new pending publisher → GitHub**, and enter:
   - PyPI Project Name: `twopac`
   - Owner: `ricyoung`
   - Repository name: `2pac`
   - Workflow name: `release.yml`
   - Environment name: `pypi`
3. Optional but recommended: in GitHub, **Settings → Environments → pypi**, add yourself as a required reviewer, so every upload waits for your click.

A pending publisher reserves nothing until the first upload. The name `twopac` was free on PyPI when this was written.

### Zenodo

1. Sign in at <https://zenodo.org> with your GitHub account.
2. Open **GitHub** in the Zenodo account menu, and switch `ricyoung/2pac` on.

From then on, every published GitHub release is archived on Zenodo and gets its own DOI, plus a "concept" DOI that always points to the latest version. Zenodo reads the title, authors, ORCID and keywords from `CITATION.cff`.

After the first release, check the licence on the Zenodo record. The 2PAC OpenRAIL-S License is not in Zenodo's licence list, so set it to "Other" and link the `LICENSE` file if Zenodo chose something else.

## Making a release

1. Set the version in `find_bad_images/config.py` and `CITATION.cff` (they must match; the tests check this) and merge to `main`.
2. On GitHub: **Releases → Draft a new release**, tag `vX.Y.Z` (for example `v2.1.0`), target `main`, write the notes, **Publish release**.
3. The Release workflow runs the tests, builds the wheel and source archive, checks the tag matches the package version, checks the wheel installs, and uploads to PyPI.
4. Zenodo creates the DOI within a few minutes.

After the first release, add the concept DOI to `CITATION.cff` (`doi:`) and a DOI badge to the README, so citations point at the archive.

If the workflow fails before the upload step, nothing has been published: fix the cause, delete the release and its tag, and publish again. PyPI never accepts the same version twice, so a fix after a successful upload needs a new version number.
