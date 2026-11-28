# Graticule

> Configuration resolved by coordinates.

Graticule selects exactly one value for a configuration key from declarative rules over a finite,
N-dimensional space (environment, site, component, ...). Precedence is purely by specificity, overlaps
are errors rather than silent choices, and the whole space can be checked in CI.

**Status:** pre-alpha. See [DESIGN.md](DESIGN.md) for the design.

## Installation

```sh
pip install graticule          # dependency-free core
pip install "graticule[yaml]"  # with YAML loading
```

Graticule supports Python 3.11 and later.

## Contributing

Contributions are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md) — in particular, every
commit must be signed off under the [Developer Certificate of Origin](DCO). Participation is governed
by the [Code of Conduct](CODE_OF_CONDUCT.md).

## License

Licensed under the [Apache License, Version 2.0](LICENSE). See [NOTICE](NOTICE).
