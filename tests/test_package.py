import graticule


def test_version_is_set() -> None:
    assert graticule.__version__
    assert graticule.__version__ != "0.0.0"
