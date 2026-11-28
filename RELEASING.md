# Releasing Graticule

Releases are fully automated by [`.github/workflows/release.yml`](.github/workflows/release.yml).
No PyPI API tokens exist anywhere: PyPI trusts the workflow itself (Trusted Publishing), and every
uploaded file gets a signed PEP 740 attestation tying it to the commit and workflow run that built it.

## Dry run on TestPyPI

Actions → Release → *Run workflow* (on `main`). This runs CI, builds a dev version such as
`0.1.dev5`, and uploads it to TestPyPI. Check it:

```sh
uv run --no-project --with graticule --index-url https://test.pypi.org/simple/ \
  python -c "import graticule; print(graticule.__version__)"
```

## Making a release

1. Make sure `main` is green and up to date locally: `git switch main && git pull`.
2. In `CHANGELOG.md`, rename *Unreleased* to the new version and date, add a fresh empty
   *Unreleased* section, and merge that change through a pull request.
3. Tag the merged commit and push the tag:

   ```sh
   git pull
   git tag -a v0.1.0 -m "v0.1.0"
   git push origin v0.1.0
   ```

4. The Release workflow runs CI and builds the distributions, then waits for your approval on
   the `pypi` environment. Approve it in the Actions tab.
5. After publishing, the workflow creates a GitHub release with the built files attached.

The version comes from the tag (`v0.1.0` → `0.1.0`), so there is no version number to edit in the
source. Versions follow [Semantic Versioning](https://semver.org/); while below 1.0, a minor bump
(0.1 → 0.2) may include breaking changes.

### If something goes wrong

- **CI or build fails:** nothing was published. Fix it on `main`, delete the tag
  (`git push origin :refs/tags/v0.1.0 && git tag -d v0.1.0`), and tag again.
- **A broken release reached PyPI:** PyPI never allows re-uploading the same version. *Yank* it on
  PyPI (it stays installable only for exact pins) and release a new patch version.
