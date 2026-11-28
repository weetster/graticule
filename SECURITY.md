# Security policy

## Supported versions

Graticule is pre-1.0. Security fixes are made in the latest release only.

## Reporting a vulnerability

Please **do not** open a public issue for security problems.

Report vulnerabilities privately through GitHub:
[Report a vulnerability](https://github.com/weetster/graticule/security/advisories/new).
If you cannot use GitHub, email weetster.sec@gmail.com.

Please include a description of the issue, steps to reproduce it, and the versions affected. You
should get an acknowledgement within a week. Once a fix is released, the advisory will be published
and you will be credited unless you prefer otherwise.

## Verifying releases

Every release on PyPI is built and published by this repository's
[release workflow](.github/workflows/release.yml) using
[Trusted Publishing](https://docs.pypi.org/trusted-publishers/), with no long-lived API tokens.
Each file carries a [PEP 740](https://peps.python.org/pep-0740/) attestation linking it to the
workflow run and commit that built it. You can see the provenance on each file's page on PyPI.
