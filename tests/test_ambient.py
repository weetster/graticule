import pytest

from graticule import Graticule, IncompleteQueryError, UnknownDimensionError, ambient_from_env

SCHEMA = {
    "dimensions": {
        "env": {"values": ["staging", "production"], "ambient": True},
        "site": {"values": ["onprem", "cloud"], "ambient": True},
    },
    "keys": {"k": [{"when": {}, "value": 1}]},
}


def test_reads_the_named_variables() -> None:
    environ = {"APP_ENV": "production", "APP_SITE": "cloud", "OTHER": "x"}
    assert ambient_from_env({"env": "APP_ENV", "site": "APP_SITE"}, environ=environ) == {
        "env": "production",
        "site": "cloud",
    }


def test_defaults_to_os_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GRATICULE_TEST_ENV", "staging")
    assert ambient_from_env({"env": "GRATICULE_TEST_ENV"}) == {"env": "staging"}


def test_names_every_unset_or_empty_variable() -> None:
    with pytest.raises(IncompleteQueryError) as info:
        ambient_from_env(
            {"env": "APP_ENV", "site": "APP_SITE", "zone": "APP_ZONE"},
            environ={"APP_ENV": "staging", "APP_SITE": ""},
        )
    assert str(info.value) == (
        "ambient: environment variables are unset or empty: "
        "APP_SITE (for site), APP_ZONE (for zone)"
    )


def test_one_unset_variable() -> None:
    with pytest.raises(
        IncompleteQueryError, match=r"variable is unset or empty: APP_ENV \(for env\)"
    ):
        ambient_from_env({"env": "APP_ENV"}, environ={})


def test_empty_mapping_reads_nothing() -> None:
    assert ambient_from_env({}, environ={}) == {}


def test_values_are_checked_when_the_engine_is_built() -> None:
    ambient = ambient_from_env({"env": "E", "site": "S"}, environ={"E": "prod", "S": "cloud"})
    with pytest.raises(UnknownDimensionError, match="'prod' is not a value of dimension 'env'"):
        Graticule.from_dict(SCHEMA, ambient=ambient)


def test_feeds_an_engine() -> None:
    ambient = ambient_from_env({"env": "E", "site": "S"}, environ={"E": "staging", "S": "onprem"})
    assert Graticule.from_dict(SCHEMA, ambient=ambient).fixed == {
        "env": "staging",
        "site": "onprem",
    }
