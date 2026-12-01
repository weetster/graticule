from typing import Any

import pytest

from graticule import Dimension, Ref, RefError, Rule, SchemaError, parse_schema
from graticule.schema import parse_value

DIMENSIONS: dict[str, Any] = {
    "env": {"values": ["staging", "production"], "ambient": True},
    "component": {"values": ["worker", "manager", "migrator"]},
}


def doc(keys: Any, dimensions: Any = None) -> dict[str, Any]:
    return {"dimensions": DIMENSIONS if dimensions is None else dimensions, "keys": keys}


def problems(data: object) -> list[tuple[str, str]]:
    with pytest.raises(SchemaError) as info:
        parse_schema(data)
    return [(p.location, p.message) for p in info.value.problems]


def locations(data: object) -> list[str]:
    return [location for location, _ in problems(data)]


# -- valid documents ---------------------------------------------------------------------------


def test_design_example_parses() -> None:
    schema = parse_schema(
        doc(
            {
                "db.user": [
                    {"when": {}, "value": "app_ro"},
                    {"when": {"component": "manager"}, "value": "app_rw"},
                    {"when": {"component": "migrator", "env": "production"}, "value": "app_owner"},
                ],
                "db.password": [
                    {"when": {"component": "worker"}, "value": {"ref": "vault:secret/a#password"}},
                ],
            }
        )
    )
    assert schema.dimensions == {
        "env": Dimension("env", ("staging", "production"), ambient=True),
        "component": Dimension("component", ("worker", "manager", "migrator")),
    }
    assert list(schema.keys) == ["db.user", "db.password"]
    assert schema.keys["db.user"] == (
        Rule("db.user", {}, "app_ro"),
        Rule("db.user", {"component": "manager"}, "app_rw"),
        Rule("db.user", {"component": "migrator", "env": "production"}, "app_owner"),
    )
    assert schema.keys["db.password"][0].value == Ref("vault", "secret/a#password")


def test_empty_document_sections_are_allowed() -> None:
    schema = parse_schema({"dimensions": {}, "keys": {}})
    assert dict(schema.dimensions) == {}
    assert dict(schema.keys) == {}


def test_dimension_values_keep_declared_order() -> None:
    schema = parse_schema(doc({}, {"size": {"values": ["s", "m", "l"]}}))
    assert schema.dimensions["size"].values == ("s", "m", "l")


@pytest.mark.parametrize(
    "value",
    [
        "text",
        42,
        1.5,
        True,
        None,
        [1, {"ref": "vault:x"}],
        {"host": "h", "port": 5432},
        {"literal": 1, "other": 2},
    ],
)
def test_plain_values_pass_through_untouched(value: object) -> None:
    schema = parse_schema(doc({"k": [{"when": {}, "value": value}]}))
    assert schema.keys["k"][0].value is value


def test_literal_wrapper_is_unwrapped_untouched() -> None:
    inner = {"ref": "vault:not-a-reference"}
    schema = parse_schema(doc({"k": [{"when": {}, "value": {"literal": inner}}]}))
    assert schema.keys["k"][0].value is inner


def test_literal_wrapper_can_hold_a_literal_wrapper() -> None:
    inner = {"literal": 1}
    assert parse_value({"literal": inner}) is inner


# -- parse_value -------------------------------------------------------------------------------


def test_parse_value_ref() -> None:
    assert parse_value({"ref": "vault:secret/x#y"}) == Ref("vault", "secret/x#y")


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({"ref": "vault:x", "extra": 1}, "no other keys"),
        ({"ref": 5}, "must be a string, not int"),
        ({"ref": None}, "must be a string, not null"),
        ({"ref": "plain-string"}, "no 'scheme:' prefix"),
        ({"ref": "vault:"}, "empty path"),
    ],
)
def test_parse_value_rejects_malformed_refs(raw: object, message: str) -> None:
    with pytest.raises(RefError, match=message):
        parse_value(raw)


# -- structural errors -------------------------------------------------------------------------


@pytest.mark.parametrize("data", [None, [], "dimensions: {}"])
def test_document_must_be_a_mapping(data: object) -> None:
    assert locations(data) == [""]


def test_missing_sections() -> None:
    assert problems({}) == [
        ("dimensions", "required field is missing"),
        ("keys", "required field is missing"),
    ]


def test_unknown_top_level_field() -> None:
    assert locations({**doc({}), "dimension": {}}) == ["dimension"]


def test_sections_must_be_mappings() -> None:
    assert locations({"dimensions": [], "keys": "x"}) == ["dimensions", "keys"]


@pytest.mark.parametrize(
    ("spec", "location"),
    [
        (["a", "b"], "dimensions.d"),
        ({}, "dimensions.d.values"),
        ({"values": []}, "dimensions.d.values"),
        ({"values": "ab"}, "dimensions.d.values"),
        ({"values": ["a", 1]}, "dimensions.d.values[1]"),
        ({"values": ["a", ""]}, "dimensions.d.values[1]"),
        ({"values": ["a", "b", "a"]}, "dimensions.d.values[2]"),
        ({"values": ["a"], "ambient": "yes"}, "dimensions.d.ambient"),
        ({"values": ["a"], "default": "a"}, "dimensions.d.default"),
    ],
)
def test_invalid_dimension(spec: object, location: str) -> None:
    assert locations(doc({}, {"d": spec})) == [location]


def test_duplicate_dimension_value_message() -> None:
    assert problems(doc({}, {"d": {"values": ["a", "a"]}})) == [
        ("dimensions.d.values[1]", "duplicate value 'a'"),
    ]


def test_dimension_name_must_be_a_string() -> None:
    assert locations(doc({}, {1: {"values": ["a"]}})) == ["dimensions[1]"]


def test_keys_must_map_names_to_rule_lists() -> None:
    assert locations(doc({"a": {"when": {}, "value": 1}, "": [], 2: []})) == [
        "keys.a",
        "keys['']",
        "keys[2]",
    ]


def test_rule_must_be_a_mapping() -> None:
    assert locations(doc({"k": ["value"]})) == ["keys.k[0]"]


def test_rule_requires_when_and_value() -> None:
    assert problems(doc({"k": [{}]})) == [
        ("keys.k[0].when", "required field is missing (use {} for a default rule)"),
        ("keys.k[0].value", "required field is missing"),
    ]


def test_rule_unknown_field() -> None:
    assert locations(doc({"k": [{"when": {}, "value": 1, "weight": 10}]})) == ["keys.k[0].weight"]


def test_when_must_be_a_mapping() -> None:
    assert locations(doc({"k": [{"when": ["env"], "value": 1}]})) == ["keys.k[0].when"]


def test_null_value_is_valid() -> None:
    schema = parse_schema(doc({"k": [{"when": {}, "value": None}]}))
    assert schema.keys["k"][0].value is None


# -- when clauses ------------------------------------------------------------------------------


def test_when_names_unknown_dimension() -> None:
    assert problems(doc({"db.user": [{"when": {"site": "cloud"}, "value": 1}]})) == [
        ("keys.db.user[0].when.site", "unknown dimension 'site'"),
    ]


def test_when_value_outside_dimension() -> None:
    assert problems(doc({"db.user": [{"when": {"env": "prod"}, "value": 1}]})) == [
        (
            "keys.db.user[0].when.env",
            "'prod' is not a value of dimension 'env' (expected one of: staging, production)",
        ),
    ]


def test_when_value_must_be_a_string() -> None:
    assert locations(doc({"k": [{"when": {"env": ["staging"]}, "value": 1}]})) == [
        "keys.k[0].when.env"
    ]


def test_duplicate_when_clauses() -> None:
    rules = [
        {"when": {"env": "staging", "component": "worker"}, "value": 1},
        {"when": {}, "value": 2},
        {"when": {"component": "worker", "env": "staging"}, "value": 1},
        {"when": {}, "value": 3},
    ]
    assert problems(doc({"k": rules})) == [
        ("keys.k[2].when", "duplicates the when of keys.k[0]"),
        ("keys.k[3].when", "duplicates the when of keys.k[1]"),
    ]


def test_same_when_in_different_keys_is_fine() -> None:
    schema = parse_schema(doc({"a": [{"when": {}, "value": 1}], "b": [{"when": {}, "value": 1}]}))
    assert len(schema.keys) == 2


def test_malformed_ref_value() -> None:
    assert problems(doc({"k": [{"when": {}, "value": {"ref": "vault:x", "field": "y"}}]})) == [
        ("keys.k[0].value", "a ref mapping must have no other keys (found 'field')"),
    ]


# -- reporting ---------------------------------------------------------------------------------


def test_every_problem_is_reported_at_once() -> None:
    data = {
        "dimensions": {
            "env": {"values": ["staging", "staging"]},
            "component": {"values": ["worker"]},
        },
        "keys": {
            "db.user": [
                {"when": {}, "value": "a"},
                {"when": {"component": "manager"}, "value": "b"},
                {"when": {"site": "cloud"}, "value": {"ref": 1}},
                {"when": {}, "value": "c"},
            ],
        },
        "extra": True,
    }
    assert locations(data) == [
        "extra",
        "dimensions.env.values[1]",
        "keys.db.user[1].when.component",
        "keys.db.user[2].when.site",
        "keys.db.user[2].value",
        "keys.db.user[3].when",
    ]


def test_broken_dimension_is_reported_once() -> None:
    data = doc(
        {"k": [{"when": {"env": "staging"}, "value": 1}, {"when": {"env": "x"}, "value": 2}]},
        {"env": {"values": []}},
    )
    assert locations(data) == ["dimensions.env.values"]


def test_unreadable_dimensions_do_not_cascade() -> None:
    data = {"dimensions": "oops", "keys": {"k": [{"when": {"env": "x"}, "value": 1}]}}
    assert locations(data) == ["dimensions"]


def test_schema_error_message_lists_locations() -> None:
    with pytest.raises(SchemaError) as info:
        parse_schema(doc({"db.user": [{"when": {"env": "prod"}, "value": 1}, {"value": 2}]}))
    message = str(info.value)
    assert message.startswith("invalid configuration (2 problems):")
    assert "keys.db.user[0].when.env: 'prod' is not a value" in message
    assert "keys.db.user[1].when: required field is missing" in message


# -- review follow-ups -------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["", 1])
def test_invalid_dimension_name_is_reported_once(name: object) -> None:
    data = doc({"k": [{"when": {name: "a"}, "value": 1}]}, {name: {"values": ["a"]}})
    assert len(problems(data)) == 1


def test_dimension_broken_only_by_ambient_suppresses_its_when_errors() -> None:
    # The `when` typo is hidden until the dimension itself is fixed: one root problem, one report.
    data = doc(
        {"k": [{"when": {"env": "typo"}, "value": 1}]},
        {"env": {"values": ["a"], "ambient": "yes"}},
    )
    assert locations(data) == ["dimensions.env.ambient"]


@pytest.mark.parametrize("ambient", [1, 0, "true", None])
def test_ambient_must_be_a_real_boolean(ambient: object) -> None:
    assert locations(doc({}, {"d": {"values": ["a"], "ambient": ambient}})) == [
        "dimensions.d.ambient"
    ]


def test_non_list_sequences_are_accepted() -> None:
    schema = parse_schema(
        {"dimensions": {"d": {"values": ("a", "b")}}, "keys": {"k": ({"when": {}, "value": 1},)}}
    )
    assert schema.dimensions["d"].values == ("a", "b")
    assert len(schema.keys["k"]) == 1


@pytest.mark.parametrize("values", [{"a", "b"}, {"a": 1}])
def test_unordered_or_mapping_values_are_rejected(values: object) -> None:
    assert locations(doc({}, {"d": {"values": values}})) == ["dimensions.d.values"]


def test_non_string_dimension_in_when() -> None:
    assert problems(doc({"k": [{"when": {1: "a"}, "value": 1}]})) == [
        ("keys.k[0].when[1]", "unknown dimension 1"),
    ]


@pytest.mark.parametrize(("value", "type_name"), [(True, "bool"), (1, "int"), (None, "null")])
def test_non_string_when_value_says_to_quote_it(value: object, type_name: str) -> None:
    [(location, message)] = problems(doc({"k": [{"when": {"env": value}, "value": 1}]}))
    assert location == "keys.k[0].when.env"
    assert message.startswith(f"must be a string, not {type_name} (in YAML, quote")


def test_ref_with_punctuated_scheme() -> None:
    schema = parse_schema(doc({"k": [{"when": {}, "value": {"ref": "git+ssh.v-2:repo#x"}}]}))
    assert schema.keys["k"][0].value == Ref("git+ssh.v-2", "repo#x")


@pytest.mark.parametrize(
    "value",
    [
        [{"ref": 5}],
        {"outer": {"ref": "vault:x", "extra": 1}},
        {"outer": {"literal": 1}},
        [{"literal": {"ref": "x"}}],
    ],
)
def test_ref_and_literal_are_only_special_at_the_top_level(value: object) -> None:
    schema = parse_schema(doc({"k": [{"when": {}, "value": value}]}))
    assert schema.keys["k"][0].value is value


@pytest.mark.parametrize(
    ("key", "location"),
    [
        ("db.user", "keys.db.user[0].when.x"),
        ("my-key_2", "keys.my-key_2[0].when.x"),
        ("a.b[0]", "keys['a.b[0]'][0].when.x"),
        ("has space", "keys['has space'][0].when.x"),
    ],
)
def test_locations_quote_names_that_would_be_ambiguous(key: str, location: str) -> None:
    assert locations(doc({key: [{"when": {"x": "a"}, "value": 1}]})) == [location]


def test_unusual_top_level_field_is_bracketed() -> None:
    data: dict[Any, Any] = {**doc({}), None: 1}
    assert locations(data) == ["[None]"]


def test_key_with_no_rules() -> None:
    assert problems(doc({"db.port": [], "db.host": [{"when": {}, "value": "h"}]})) == [
        ("keys.db.port", "a key must have at least one rule"),
    ]
