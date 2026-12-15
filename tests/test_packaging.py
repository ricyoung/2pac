"""Keep the pins, the Space settings and the package definition in step."""

import glob
import os
import re
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Run from a checkout only; not part of the installed package.
NOT_PACKAGED = {'app', '2pac', 'find_bad_images'}


def _read(name):
    with open(os.path.join(ROOT, name), encoding='utf-8') as f:
        return f.read()


def _pins(name):
    pins = {}
    for line in _read(name).splitlines():
        line = line.split('#')[0].strip()
        if line and not line.startswith('-r'):
            package, _, version = line.partition('==')
            pins[package.strip().lower()] = version.strip()
    return pins


def test_every_requirement_is_pinned_exactly():
    for name in ('requirements.txt', 'requirements-dev.txt'):
        for package, version in _pins(name).items():
            assert re.fullmatch(r'\d+(\.\w+)+', version), f"{name}: {package} is not pinned with =="


def test_space_runs_the_gradio_version_ci_tests():
    sdk = re.search(r'^sdk_version:\s*(\S+)', _read('README.md'), re.M).group(1)
    assert sdk == _pins('requirements.txt')['gradio'], (
        "README.md sdk_version (what the Hugging Face Space runs) must equal the "
        "gradio pin in requirements.txt (what CI tests)")


def test_workflow_actions_are_pinned_to_commit_hashes():
    workflows = glob.glob(os.path.join(ROOT, '.github', 'workflows', '*.yml'))
    assert workflows
    for path in workflows:
        with open(path, encoding='utf-8') as f:
            for ref in re.findall(r'uses:\s*(\S+)', f.read()):
                if ref.startswith('./'):
                    continue            # a workflow in this repository
                assert re.fullmatch(r'[\w./-]+@[0-9a-f]{40}', ref), f"{os.path.basename(path)}: {ref}"


def test_package_lists_every_module():
    with open(os.path.join(ROOT, 'pyproject.toml'), 'rb') as f:
        project = tomllib.load(f)
    listed = set(project['tool']['setuptools']['py-modules'])
    present = {os.path.basename(p)[:-3] for p in glob.glob(os.path.join(ROOT, '*.py'))}
    assert present - NOT_PACKAGED == listed

    for target in project['project']['scripts'].values():
        module = target.split(':')[0].split('.')[0]
        assert module in listed or module in project['tool']['setuptools']['packages']


def test_runtime_dependencies_match_requirements():
    with open(os.path.join(ROOT, 'pyproject.toml'), 'rb') as f:
        project = tomllib.load(f)['project']
    declared = {re.split(r'[<>=!~ ]', d)[0].lower() for d in project['dependencies']}
    declared |= {re.split(r'[<>=!~ ]', d)[0].lower() for d in project['optional-dependencies']['web']}
    assert declared == set(_pins('requirements.txt'))


def test_license_is_declared_the_same_everywhere():
    text = _read('LICENSE')
    assert text.startswith('2PAC OpenRAIL-S License')
    assert 'Attachment A' in text and 'Use Restrictions' in text

    with open(os.path.join(ROOT, 'pyproject.toml'), 'rb') as f:
        project = tomllib.load(f)['project']
    assert project['license'] == 'LicenseRef-2PAC-OpenRAIL-S'
    assert project['license-files'] == ['LICENSE']       # ships inside the package

    # What the Hugging Face Space shows next to the app.
    assert re.search(r'^license:\s*openrail\s*$', _read('README.md'), re.M)
    assert 'blob/main/LICENSE' in _read('CITATION.cff')
    for name in ('README.md', 'docs/rat_finder.md'):
        assert 'MIT License' not in _read(name)
    # Nor the header of any module.
    for path in glob.glob(os.path.join(ROOT, '*.py')):
        assert not re.search(r'^License: MIT', _read(os.path.basename(path)), re.M), path


def test_citation_version_matches_the_package():
    from find_bad_images.config import VERSION
    cff = re.search(r'^version:\s*"?([^"\s]+)"?\s*$', _read('CITATION.cff'), re.M).group(1)
    assert cff == VERSION, "CITATION.cff and find_bad_images/config.py must give the same version"


def test_release_publishes_only_after_tests_with_trusted_publishing():
    text = _read(os.path.join('.github', 'workflows', 'release.yml'))
    assert 'uses: ./.github/workflows/tests.yml' in text
    assert 'needs: tests' in text
    assert 'id-token: write' in text
    assert '--trusted-publishing always' in text
    assert 'PYPI_TOKEN' not in text and 'password' not in text.lower()
