import dataclasses
from types import MappingProxyType

import pytest

import graticule
from graticule import Dimension, Ref, Rule, Schema, SourceLocation


class TestRef:
    def test_parse_splits_on_first_colon(self) -> None:
        ref = Ref.parse("vault:secret/x#y")
        assert ref == Ref("vault", "secret/x#y")
        assert str(ref) == "vault:secret/x#y"

    def test_path_may_contain_colons(self) -> None:
        assert Ref.parse("aws-sm:arn:aws:secretsmanager:x").path == "arn:aws:secretsmanager:x"

    @pytest.mark.parametrize("text", ["no-scheme", ":path", "1vault:x", "va ult:x", ""])
    def test_parse_rejects_missing_or_invalid_scheme(self, text: str) -> None:
        with pytest.raises(ValueError, match="scheme"):
            Ref.parse(text)

    def test_parse_rejects_empty_path(self) -> None:
        with pytest.raises(ValueError, match="empty path"):
            Ref.parse("vault:")

    def test_constructor_validates(self) -> None:
        with pytest.raises(ValueError):
            Ref("", "x")
        with pytest.raises(ValueError):
            Ref("vault", "")

    def test_is_frozen_and_hashable(self) -> None:
        ref = Ref("vault", "x")
        with pytest.raises(dataclasses.FrozenInstanceError):
            ref.path = "y"  # type: ignore[misc]
        assert {ref, Ref("vault", "x")} == {ref}


class TestDimension:
    def test_defaults_to_declared(self) -> None:
        assert Dimension("env", ("staging", "production")).ambient is False

    def test_is_frozen(self) -> None:
        dim = Dimension("env", ("a",))
        with pytest.raises(dataclasses.FrozenInstanceError):
            dim.ambient = True  # type: ignore[misc]


class TestRule:
    def test_when_is_a_read_only_copy(self) -> None:
        when = {"env": "production"}
        rule = Rule("db.user", when, "app")
        when["site"] = "cloud"
        assert dict(rule.when) == {"env": "production"}
        assert isinstance(rule.when, MappingProxyType)
        with pytest.raises(TypeError):
            rule.when["env"] = "staging"  # type: ignore[index]

    def test_when_preserves_author_order(self) -> None:
        rule = Rule("k", {"site": "cloud", "connection": "pooler"}, 1)
        assert list(rule.when) == ["site", "connection"]

    def test_is_frozen(self) -> None:
        rule = Rule("k", {}, 1)
        with pytest.raises(dataclasses.FrozenInstanceError):
            rule.value = 2  # type: ignore[misc]

    def test_equality_ignores_source(self) -> None:
        a = Rule("k", {"env": "x"}, [1], SourceLocation("a.yaml", 3))
        b = Rule("k", {"env": "x"}, [1])
        assert a == b

    def test_is_not_hashable(self) -> None:
        with pytest.raises(TypeError):
            hash(Rule("k", {}, 1))

    def test_source_location_str(self) -> None:
        assert str(SourceLocation("graticule.yaml", 24)) == "graticule.yaml:24"


class TestSchema:
    def test_mappings_are_read_only(self) -> None:
        schema = Schema({"env": Dimension("env", ("a",))}, {"k": [Rule("k", {}, 1)]})  # type: ignore[dict-item]
        assert isinstance(schema.dimensions, MappingProxyType)
        assert isinstance(schema.keys, MappingProxyType)
        assert schema.keys["k"] == (Rule("k", {}, 1),)
        with pytest.raises(TypeError):
            schema.keys["j"] = ()  # type: ignore[index]


class TestErrors:
    @pytest.mark.parametrize(
        "error",
        [
            graticule.SchemaError,
            graticule.UndefinedError,
            graticule.AmbiguityError,
            graticule.IncompleteQueryError,
            graticule.UnknownDimensionError,
            graticule.AmbientOverrideError,
            graticule.UnknownKeyError,
            graticule.ResolverError,
            graticule.UnknownSchemeError,
        ],
    )
    def test_every_error_derives_from_graticule_error(self, error: type[Exception]) -> None:
        assert issubclass(error, graticule.GraticuleError)

    def test_schema_error_lists_every_problem(self) -> None:
        err = graticule.SchemaError(
            [
                graticule.SchemaProblem("keys.a[0].when.env", "bad"),
                graticule.SchemaProblem("", "worse"),
            ]
        )
        assert len(err.problems) == 2
        assert str(err) == "invalid configuration (2 problems):\n  keys.a[0].when.env: bad\n  worse"
