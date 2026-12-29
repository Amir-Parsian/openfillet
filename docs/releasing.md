# Releasing OpenFillet

Releases go to [PyPI](https://pypi.org/project/openfillet/) as `openfillet` (an sdist and a
pure-Python wheel built with hatchling) through `.github/workflows/release.yml`. The workflow uses
PyPI's [Trusted Publishing](https://docs.pypi.org/trusted-publishers/): PyPI trusts this repository's
workflow through GitHub's OpenID Connect token, so no PyPI API token is created or stored anywhere.

## One-time setup (repository owner)

1. **PyPI: add a pending trusted publisher.** Sign in at <https://pypi.org> (create an account and turn
   on two-factor authentication if needed), open *Your account → Publishing*
   (<https://pypi.org/manage/account/publishing/>) and fill in *Add a new pending publisher → GitHub*:

   | Field | Value |
   |---|---|
   | PyPI Project Name | `openfillet` |
   | Owner | `Amir-Parsian` |
   | Repository name | `openfillet` |
   | Workflow name | `release.yml` |
   | Environment name | `pypi` |

   A pending publisher does not reserve the name: the project (and the name) is created by the first
   successful publish, so do the first release soon after.

2. **GitHub: create the environment `pypi`.** In the repository, *Settings → Environments → New
   environment*, name it `pypi`. Recommended: under *Deployment branches and tags* allow only tags
   matching `v*`, and add yourself as a *Required reviewer* so every upload waits for your approval.

3. **Optional, TestPyPI for a dry run.** Repeat step 1 on <https://test.pypi.org> (a separate account)
   with environment name `testpypi`, and create a GitHub environment `testpypi`.

4. **Check the installers' URLs.** `install.sh` and `install.ps1` are served from the `main` branch
   (`https://raw.githubusercontent.com/Amir-Parsian/openfillet/main/install.sh`), so they work once this
   is merged into `main` and the repository is public.

## Each release

1. Set the version in `pyproject.toml`, `openfillet/__init__.py`, `package.xml` and both `version` fields of
   `server.json` (they must agree; the workflow and `tests/test_packaging.py` check the first two,
   `tests/test_mcp.py` checks `server.json`), commit and push to `main`.
   A pre-release (`0.1.0a1`, `0.2.0rc1`) is the exception: `package.xml` keeps the version of the release
   it leads to. FreeCAD's Addon Manager reads a suffix as newer than the plain version (0.1.0 < 0.1.0a1),
   so with the suffix in the manifest the release itself would look like a step back. Add a section for
   the version to `CHANGELOG.md` (`tests/test_launch_assets.py` looks for it), with the day of the tag as its
   date, and set the same `<date>` in `package.xml`. To write the GitHub release's text yourself, put it in
   `docs/release-notes-X.Y.Z.md`.
2. Optional: *Actions → Release → Run workflow* with *publish: testpypi*, then try it:
   `pipx install --index-url https://test.pypi.org/simple/ openfillet`.
3. Tag and push the tag:

   ```bash
   git tag v0.1.0
   git push origin v0.1.0
   ```

The workflow then:

- builds the sdist and the wheel and runs `twine check --strict`; it stops if the tag and the version
  disagree;
- installs the wheel into fresh environments on Linux (Python 3.8 and 3.13), macOS and Windows (3.8 and
  3.13), runs `openfillet --version`, `--help`, `tools`, `profiles` and `--check` (which must name
  `openfillet install-freecad` on a runner without FreeCAD), and checks the wheel holds every file of the
  package (`tests/test_packaging.py`);
- publishes to PyPI (environment `pypi`, waiting for your approval if you set a reviewer);
- creates the GitHub release `vX.Y.Z` with the sdist and wheel attached and the text of
  `docs/release-notes-X.Y.Z.md`, or generated notes when there is no such file (tags with `a`, `b`, `rc` or
  `dev` become pre-releases).

A version can be uploaded to PyPI only once. If something is wrong after publishing, fix it and release
the next version (yanking the bad one on PyPI if needed).

## The MCP Registry listing

[`server.json`](../server.json) is OpenFillet's entry in the official [MCP
Registry](https://registry.modelcontextprotocol.io), which VS Code, GitHub and many other MCP catalogs copy.
The registry searches only the server's name, so the name is `io.github.Amir-Parsian/openfillet-freecad`:
a search for "freecad" or "cad" finds it. To prove the PyPI package is ours, the registry reads the
`mcp-name:` comment in the README of the **published** release, so publish a version only after it is on
PyPI. 0.4.0 went out without the comment, so the first version that can be listed is the next one.

After the release is on PyPI, with [`mcp-publisher`](https://modelcontextprotocol.io/registry/quickstart)
installed:

```bash
mcp-publisher validate                # checks server.json against the registry's schema
mcp-publisher login github            # opens a browser; grants the io.github.Amir-Parsian/* names
mcp-publisher publish
curl -s "https://registry.modelcontextprotocol.io/v0/servers?search=openfillet-freecad"
```

A published version can't be changed, only replaced by a newer one.

## Building and checking locally

```bash
python -m pip install build twine
python -m build                     # dist/openfillet-X.Y.Z.tar.gz and dist/openfillet-X.Y.Z-py3-none-any.whl
python -m twine check --strict dist/*
OPENFILLET_WHEEL='dist/*.whl' python -m pytest -q tests/test_packaging.py
OPENFILLET_SPEC="$PWD/dist/openfillet-X.Y.Z-py3-none-any.whl" sh install.sh   # the installer, with this wheel
```

The PyPI page shows the README, with its links to files in this repository and to its own sections
rewritten as absolute GitHub links (`hatch-fancy-pypi-readme`, configured in `pyproject.toml`).
