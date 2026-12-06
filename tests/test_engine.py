import copy
import pickle
import threading
from types import MappingProxyType
from typing import Any

import pytest

from graticule import (
    AmbientOverrideError,
    AmbiguityError,
    Dimension,
    Graticule,
    GraticuleError,
    IncompleteQueryError,
    RebindError,
    Ref,
    Rule,
    Schema,
    SchemaError,
    SourceLocation,
    UndefinedError,
    UnknownDimensionError,
    UnknownKeyError,
    parse_schema,
)
from graticule.schema import check_schema

# The example document from DESIGN.md §4.
DESIGN_DOC: dict[str, Any] = {
    "dimensions": {
        "env": {"values": ["staging", "production"], "ambient": True},
        "site": {"values": ["onprem", "cloud"], "ambient": True},
        "connection": {"values": ["pooler", "direct"]},
        "component": {"values": ["worker", "manager", "migrator"]},
    },
    "keys": {
        "db.user": [
            {"when": {}, "value": "app_ro"},
            {"when": {"component": "manager"}, "value": "app_rw"},
            {"when": {"component": "migrator", "env": "production"}, "value": "app_owner"},
            {"when": {"component": "migrator", "env": "staging"}, "value": "app_owner_staging"},
        ],
        "db.host": [
            {"when": {"site": "onprem"}, "value": "db01.corp"},
            {"when": {"site": "cloud"}, "value": "db.cloud.internal"},
            {
                "when": {"site": "cloud", "connection": "pooler"},
                "value": "pgbouncer.cloud.internal",
            },
        ],
        "db.password": [
            {
                "when": {"component": "worker"},
                "value": {"ref": "vault:secret/data/db/app_ro#password"},
            },
            {
                "when": {"component": "manager"},
                "value": {"ref": "vault:secret/data/db/app_rw#password"},
            },
            {
                "when": {"component": "migrator"},
                "value": {"ref": "vault:secret/data/db/owner#password"},
            },
        ],
    },
}

PROD_CLOUD = {"env": "production", "site": "cloud"}

# The overlap example from DESIGN.md §5, over a small space.
OVERLAP_DIMENSIONS: dict[str, Any] = {
    "env": {"values": ["staging", "production"]},
    "site": {"values": ["onprem", "cloud"]},
    "connection": {"values": ["pooler", "direct"]},
}
OVERLAP_RULES: list[dict[str, Any]] = [
    {"when": {"env": "production", "connection": "pooler"}, "value": "a"},
    {"when": {"site": "cloud", "connection": "pooler"}, "value": "b"},
]
INTERSECTION_RULE: dict[str, Any] = {
    "when": {"env": "production", "site": "cloud", "connection": "pooler"},
    "value": "b",
}
OVERLAP_CELL = {"env": "production", "site": "cloud", "connection": "pooler"}


def engine(
    keys: dict[str, Any], dimensions: dict[str, Any], ambient: dict[str, str] | None = None
) -> Graticule:
    return Graticule.from_dict({"dimensions": dimensions, "keys": keys}, ambient=ambient)


def error_message(excinfo: pytest.ExceptionInfo[BaseException]) -> str:
    return str(excinfo.value)


@pytest.fixture
def prod_cloud() -> Graticule:
    return Graticule.from_dict(DESIGN_DOC, ambient=PROD_CLOUD)


# -- the design examples -----------------------------------------------------------------------


class TestDesignExample:
    def test_cloud_worker_through_pooler(self, prod_cloud: Graticule) -> None:
        assert (
            prod_cloud.resolve("db.host", component="worker", connection="pooler")
            == "pgbouncer.cloud.internal"
        )

    def test_less_specific_rule_applies_elsewhere(self, prod_cloud: Graticule) -> None:
        assert (
            prod_cloud.resolve("db.host", component="worker", connection="direct")
            == "db.cloud.internal"
        )

    def test_onprem(self) -> None:
        g = Graticule.from_dict(DESIGN_DOC, ambient={"env": "staging", "site": "onprem"})
        assert g.resolve("db.host", component="worker", connection="pooler") == "db01.corp"

    @pytest.mark.parametrize(
        ("env", "component", "expected"),
        [
            ("production", "worker", "app_ro"),
            ("staging", "worker", "app_ro"),
            ("production", "manager", "app_rw"),
            ("production", "migrator", "app_owner"),
            ("staging", "migrator", "app_owner_staging"),
        ],
    )
    def test_db_user_specificity(self, env: str, component: str, expected: str) -> None:
        g = Graticule.from_dict(DESIGN_DOC, ambient={"env": env, "site": "cloud"})
        assert g.resolve("db.user", component=component, connection="direct") == expected

    def test_bound_worker(self, prod_cloud: Graticule) -> None:
        worker = prod_cloud.bind(component="worker")
        assert worker.resolve("db.user", connection="direct") == "app_ro"

    def test_ref_is_returned_as_is(self, prod_cloud: Graticule) -> None:
        value = prod_cloud.resolve("db.password", component="manager", connection="direct")
        assert value == Ref("vault", "secret/data/db/app_rw#password")
        assert value is prod_cloud.resolve("db.password", component="manager", connection="direct")


class TestOverlapExample:
    def test_ambiguous_until_intersection_rule_added(self) -> None:
        g = engine({"k": OVERLAP_RULES}, OVERLAP_DIMENSIONS)
        with pytest.raises(AmbiguityError) as excinfo:
            g.resolve("k", **OVERLAP_CELL)
        assert excinfo.value.key == "k"
        assert dict(excinfo.value.cell) == OVERLAP_CELL
        assert [dict(r.when) for r in excinfo.value.rules] == [r["when"] for r in OVERLAP_RULES]

        fixed = engine({"k": [*OVERLAP_RULES, INTERSECTION_RULE]}, OVERLAP_DIMENSIONS)
        assert fixed.resolve("k", **OVERLAP_CELL) == "b"

    def test_cells_covered_by_one_rule_are_not_ambiguous(self) -> None:
        g = engine({"k": OVERLAP_RULES}, OVERLAP_DIMENSIONS)
        assert g.resolve("k", env="production", site="onprem", connection="pooler") == "a"
        assert g.resolve("k", env="staging", site="cloud", connection="pooler") == "b"

    def test_message_names_key_cell_rules_and_fix(self) -> None:
        g = engine({"k": OVERLAP_RULES}, OVERLAP_DIMENSIONS)
        with pytest.raises(AmbiguityError) as excinfo:
            g.resolve("k", connection="pooler", site="cloud", env="production")
        assert error_message(excinfo) == (
            "k @ {env: production, site: cloud, connection: pooler}: "
            "2 rules match and none is more specific than the others:\n"
            "  {env: production, connection: pooler}\n"
            "  {site: cloud, connection: pooler}\n"
            "add a rule for {env: production, site: cloud, connection: pooler} to decide"
        )


# -- resolution --------------------------------------------------------------------------------

DIMS: dict[str, Any] = {
    "a": {"values": ["a1", "a2"]},
    "b": {"values": ["b1", "b2"]},
    "c": {"values": ["c1", "c2"]},
}


class TestResolution:
    def test_empty_when_is_the_default(self) -> None:
        g = engine({"k": [{"when": {}, "value": 0}]}, DIMS)
        assert g.resolve("k", a="a2", b="b1", c="c2") == 0

    def test_gap_raises_undefined(self) -> None:
        g = engine({"k": [{"when": {"a": "a1"}, "value": 1}]}, DIMS)
        with pytest.raises(UndefinedError) as excinfo:
            g.resolve("k", c="c1", b="b2", a="a2")
        assert excinfo.value.key == "k"
        assert dict(excinfo.value.cell) == {"a": "a2", "b": "b2", "c": "c1"}
        assert error_message(excinfo) == "k @ {a: a2, b: b2, c: c1}: no rule matches"

    def test_equal_values_are_still_ambiguous(self) -> None:
        g = engine(
            {"k": [{"when": {"a": "a1"}, "value": "same"}, {"when": {"b": "b1"}, "value": "same"}]},
            DIMS,
        )
        with pytest.raises(AmbiguityError):
            g.resolve("k", a="a1", b="b1", c="c1")

    def test_three_way_ambiguity_lists_every_maximal_rule(self) -> None:
        rules = [
            {"when": {}, "value": 0},
            {"when": {"a": "a1"}, "value": 1},
            {"when": {"b": "b1"}, "value": 2},
            {"when": {"c": "c1"}, "value": 3},
        ]
        g = engine({"k": rules}, DIMS)
        with pytest.raises(AmbiguityError) as excinfo:
            g.resolve("k", a="a1", b="b1", c="c1")
        assert [r.value for r in excinfo.value.rules] == [1, 2, 3]
        assert "add a rule for {a: a1, b: b1, c: c1}" in error_message(excinfo)

    def test_partial_ambiguity_suggests_only_the_needed_dimensions(self) -> None:
        rules = [{"when": {"a": "a1"}, "value": 1}, {"when": {"b": "b1"}, "value": 2}]
        g = engine({"k": rules}, DIMS)
        with pytest.raises(AmbiguityError) as excinfo:
            g.resolve("k", a="a1", b="b1", c="c2")
        assert "add a rule for {a: a1, b: b1} to decide" in error_message(excinfo)

    def test_most_specific_of_a_chain_wins(self) -> None:
        rules = [
            {"when": {"a": "a1", "b": "b1", "c": "c1"}, "value": 3},
            {"when": {}, "value": 0},
            {"when": {"a": "a1", "b": "b1"}, "value": 2},
            {"when": {"a": "a1"}, "value": 1},
        ]
        g = engine({"k": rules}, DIMS)
        assert g.resolve("k", a="a1", b="b1", c="c1") == 3
        assert g.resolve("k", a="a1", b="b1", c="c2") == 2
        assert g.resolve("k", a="a1", b="b2", c="c1") == 1
        assert g.resolve("k", a="a2", b="b1", c="c1") == 0

    def test_specificity_is_a_partial_order_not_a_count(self) -> None:
        # {a, b} has more conditions than {c}, but neither contains the other.
        rules = [{"when": {"a": "a1", "b": "b1"}, "value": 2}, {"when": {"c": "c1"}, "value": 1}]
        g = engine({"k": rules}, DIMS)
        with pytest.raises(AmbiguityError):
            g.resolve("k", a="a1", b="b1", c="c1")

    def test_document_order_does_not_matter(self) -> None:
        rules = [{"when": {"a": "a1"}, "value": 1}, {"when": {}, "value": 0}]
        for ordered in (rules, rules[::-1]):
            g = engine({"k": ordered}, DIMS)
            assert g.resolve("k", a="a1", b="b1", c="c1") == 1

    def test_keys_are_independent(self) -> None:
        g = engine(
            {"x": [{"when": {"a": "a1"}, "value": "x"}], "y": [{"when": {}, "value": "y"}]}, DIMS
        )
        assert g.resolve("y", a="a2", b="b1", c="c1") == "y"
        with pytest.raises(UndefinedError):
            g.resolve("x", a="a2", b="b1", c="c1")

    def test_source_locations_appear_in_ambiguity_message(self) -> None:
        schema = parse_schema({"dimensions": DIMS, "keys": {}})

        rules = (
            Rule("k", {"a": "a1"}, 1, SourceLocation("g.yaml", 4)),
            Rule("k", {"b": "b1"}, 2, SourceLocation("g.yaml", 6)),
        )
        g = Graticule(Schema(schema.dimensions, {"k": rules}))
        with pytest.raises(AmbiguityError) as excinfo:
            g.resolve("k", a="a1", b="b1", c="c1")
        assert "  {a: a1}  (g.yaml:4)\n  {b: b1}  (g.yaml:6)\n" in error_message(excinfo)

    def test_no_dimensions(self) -> None:
        g = Graticule.from_dict({"dimensions": {}, "keys": {"k": [{"when": {}, "value": 7}]}})
        assert g.resolve("k") == 7

    def test_dimension_named_key_or_self(self) -> None:
        dims = {"key": {"values": ["x"]}, "self": {"values": ["y"]}}
        g = engine({"k": [{"when": {"key": "x", "self": "y"}, "value": 1}]}, dims)
        assert g.resolve("k", key="x", self="y") == 1
        assert g.bind(key="x", self="y").resolve("k") == 1


class TestValueCopying:
    def test_mutating_a_list_result_does_not_leak(self) -> None:
        g = engine({"k": [{"when": {}, "value": [1, [2]]}]}, DIMS)
        first = g.resolve("k", a="a1", b="b1", c="c1")
        first.append(3)
        first[1].append(4)
        assert g.resolve("k", a="a1", b="b1", c="c1") == [1, [2]]

    def test_mutating_a_mapping_result_does_not_leak(self) -> None:
        g = engine({"k": [{"when": {}, "value": {"x": {"y": 1}}}]}, DIMS)
        first = g.resolve("k", a="a1", b="b1", c="c1")
        first["x"]["y"] = 2
        first["z"] = 3
        assert g.resolve("k", a="a1", b="b1", c="c1") == {"x": {"y": 1}}

    def test_literal_wrapped_ref_mapping_is_copied(self) -> None:
        g = engine({"k": [{"when": {}, "value": {"literal": {"ref": "x"}}}]}, DIMS)
        first = g.resolve("k", a="a1", b="b1", c="c1")
        first["ref"] = "changed"
        assert g.resolve("k", a="a1", b="b1", c="c1") == {"ref": "x"}

    def test_mutating_through_a_bound_view_does_not_leak(self) -> None:
        g = engine({"k": [{"when": {}, "value": [1]}]}, DIMS)
        g.bind(a="a1").resolve("k", b="b1", c="c1").append(2)
        assert g.resolve("k", a="a1", b="b1", c="c1") == [1]

    def test_mutating_the_input_document_does_not_leak(self) -> None:
        doc: dict[str, Any] = {"dimensions": {}, "keys": {"k": [{"when": {}, "value": ["a"]}]}}
        g = Graticule.from_dict(doc)
        doc["keys"]["k"][0]["value"].append("b")
        assert g.resolve("k") == ["a"]

    def test_mutating_a_hand_built_rule_value_does_not_leak(self) -> None:
        value = {"x": [1]}
        g = Graticule(Schema({}, {"k": (Rule("k", {}, value),)}))
        value["x"].append(2)
        assert g.resolve("k") == {"x": [1]}

    def test_read_only_mapping_value(self) -> None:
        inner = [1]
        g = engine({"k": [{"when": {}, "value": MappingProxyType({"x": inner})}]}, {})
        inner.append(2)
        first = g.resolve("k")
        assert isinstance(first, MappingProxyType)
        assert first == {"x": [1]}
        first["x"].append(3)
        assert g.resolve("k") == {"x": [1]}

    def test_read_only_mapping_nested_in_a_list(self) -> None:
        g = engine({"k": [{"when": {}, "value": [MappingProxyType({"x": [1]}), [2]]}]}, {})
        first = g.resolve("k")
        first.append(3)
        first[0]["x"].append(4)
        first[1].append(5)
        assert g.resolve("k") == [{"x": [1]}, [2]]

    def test_ambiguity_error_rules_are_copies(self) -> None:
        g = engine(
            {"k": [{"when": {"a": "a1"}, "value": [1]}, {"when": {"b": "b1"}, "value": [2]}]},
            DIMS,
        )
        with pytest.raises(AmbiguityError) as excinfo:
            g.resolve("k", a="a1", b="b1", c="c1")
        excinfo.value.rules[0].value.append("x")
        assert g.resolve("k", a="a1", b="b2", c="c1") == [1]

    @pytest.mark.parametrize("value", ["s", 1, 1.5, True, None])
    def test_scalars_are_returned_as_is(self, value: object) -> None:
        g = engine({"k": [{"when": {}, "value": value}]}, DIMS)
        assert g.resolve("k", a="a1", b="b1", c="c1") is value


# -- errors in queries -------------------------------------------------------------------------


class TestQueryErrors:
    def test_unknown_key(self, prod_cloud: Graticule) -> None:
        with pytest.raises(UnknownKeyError, match=r"unknown key 'db\.hots'"):
            prod_cloud.resolve("db.hots", component="worker", connection="direct")

    def test_unknown_dimension(self, prod_cloud: Graticule) -> None:
        with pytest.raises(UnknownDimensionError) as excinfo:
            prod_cloud.resolve("db.host", component="worker", connection="direct", region="eu")
        assert error_message(excinfo) == (
            "db.host: unknown dimension 'region' "
            "(expected one of: env, site, connection, component)"
        )

    def test_unknown_value(self, prod_cloud: Graticule) -> None:
        with pytest.raises(UnknownDimensionError) as excinfo:
            prod_cloud.resolve("db.host", component="janitor", connection="direct")
        assert error_message(excinfo) == (
            "db.host: 'janitor' is not a value of dimension 'component' "
            "(expected one of: worker, manager, migrator)"
        )

    def test_non_string_value(self, prod_cloud: Graticule) -> None:
        bad: Any = 1
        with pytest.raises(UnknownDimensionError, match="1 is not a value of dimension"):
            prod_cloud.resolve("db.host", component=bad, connection="direct")

    def test_missing_declared_dimension(self, prod_cloud: Graticule) -> None:
        with pytest.raises(IncompleteQueryError) as excinfo:
            prod_cloud.resolve("db.host", component="worker")
        assert error_message(excinfo) == (
            "db.host @ {env: production, site: cloud, component: worker}: "
            "missing dimension 'connection'"
        )

    def test_missing_several_dimensions(self, prod_cloud: Graticule) -> None:
        with pytest.raises(IncompleteQueryError, match="missing dimensions 'connection', 'comp"):
            prod_cloud.resolve("db.host")

    def test_ambient_override(self, prod_cloud: Graticule) -> None:
        with pytest.raises(AmbientOverrideError) as excinfo:
            prod_cloud.resolve("db.host", env="staging", component="worker", connection="direct")
        assert error_message(excinfo) == (
            "db.host: cannot set ambient dimension 'env'; this engine fixes {env: production}"
        )

    def test_ambient_override_with_the_same_value_is_still_an_error(
        self, prod_cloud: Graticule
    ) -> None:
        with pytest.raises(AmbientOverrideError):
            prod_cloud.resolve("db.host", env="production", component="worker", connection="pooler")

    def test_unknown_key_is_reported_before_query_problems(self, prod_cloud: Graticule) -> None:
        with pytest.raises(UnknownKeyError):
            prod_cloud.resolve("nope", env="staging")

    @pytest.mark.parametrize(
        ("key", "declared", "error"),
        [
            pytest.param("nope", {}, UnknownKeyError, id="UnknownKeyError"),
            pytest.param("db.host", {"x": "y"}, UnknownDimensionError, id="UnknownDimensionError"),
            pytest.param("db.host", {}, IncompleteQueryError, id="IncompleteQueryError"),
            pytest.param(
                "db.host", {"env": "staging"}, AmbientOverrideError, id="AmbientOverrideError"
            ),
        ],
    )
    def test_every_error_is_a_graticule_error(
        self,
        prod_cloud: Graticule,
        key: str,
        declared: dict[str, str],
        error: type[GraticuleError],
    ) -> None:
        with pytest.raises(GraticuleError) as excinfo:
            prod_cloud.resolve(key, **declared)
        assert type(excinfo.value) is error


# -- construction and ambient values ----------------------------------------------------------


class TestConstruction:
    def test_invalid_document_raises_schema_error(self) -> None:
        with pytest.raises(SchemaError):
            Graticule.from_dict({"dimensions": {}})

    def test_missing_ambient_dimension(self) -> None:
        with pytest.raises(IncompleteQueryError) as excinfo:
            Graticule.from_dict(DESIGN_DOC, ambient={"env": "production"})
        assert error_message(excinfo) == "ambient: missing ambient dimension 'site'"

    def test_empty_ambient_is_not_unbound(self) -> None:
        with pytest.raises(IncompleteQueryError, match="'env', 'site'"):
            Graticule.from_dict(DESIGN_DOC, ambient={})

    def test_unknown_ambient_dimension(self) -> None:
        with pytest.raises(UnknownDimensionError, match="ambient: unknown dimension 'region'"):
            Graticule.from_dict(DESIGN_DOC, ambient={**PROD_CLOUD, "region": "eu"})

    def test_declared_dimension_in_ambient(self) -> None:
        with pytest.raises(UnknownDimensionError) as excinfo:
            Graticule.from_dict(DESIGN_DOC, ambient={**PROD_CLOUD, "component": "worker"})
        assert error_message(excinfo) == (
            "ambient: 'component' is not an ambient dimension (ambient dimensions: env, site)"
        )

    def test_bad_ambient_value(self) -> None:
        with pytest.raises(UnknownDimensionError, match="'prod' is not a value of dimension 'env'"):
            Graticule.from_dict(DESIGN_DOC, ambient={"env": "prod", "site": "cloud"})

    def test_from_schema(self) -> None:
        g = Graticule(parse_schema(DESIGN_DOC), ambient=PROD_CLOUD)
        assert g.resolve("db.user", component="manager", connection="direct") == "app_rw"

    def test_hand_built_schema_is_checked(self) -> None:
        dimensions = {
            "a": Dimension("a", ("a1", "a2")),
            "b": Dimension("x", ("b1",)),
            "c": Dimension("c", ()),
        }
        keys = {
            "k": (
                Rule("k", {"a": "a1"}, 1),
                Rule("k", {"typo": "a1"}, 2),
                Rule("k", {"a": "a3"}, 3),
                Rule("k", {"a": "a1"}, 4),
                Rule("other", {}, 5),
            ),
            "empty": (),
        }
        with pytest.raises(SchemaError) as excinfo:
            Graticule(Schema(dimensions, keys))
        assert [str(p) for p in excinfo.value.problems] == [
            "dimensions.b: is declared with name 'x'",
            "dimensions.c.values: must not be empty",
            "keys.k[1].when.typo: unknown dimension 'typo'",
            "keys.k[2].when.a: 'a3' is not a value of dimension 'a' (expected one of: a1, a2)",
            "keys.k[3].when: duplicates the when of keys.k[0]",
            "keys.k[4]: rule is for key 'other'",
            "keys.empty: a key must have at least one rule",
        ]

    def test_parsed_schema_passes_the_check(self) -> None:
        check_schema(parse_schema(DESIGN_DOC))

    def test_properties(self, prod_cloud: Graticule) -> None:
        assert list(prod_cloud.dimensions) == ["env", "site", "connection", "component"]
        assert prod_cloud.dimensions["env"] == Dimension("env", ("staging", "production"), True)
        assert prod_cloud.keys == ("db.user", "db.host", "db.password")
        assert dict(prod_cloud.fixed) == PROD_CLOUD

    def test_ambient_is_copied(self) -> None:
        ambient = dict(PROD_CLOUD)
        g = Graticule.from_dict(DESIGN_DOC, ambient=ambient)
        ambient["env"] = "staging"
        assert g.fixed["env"] == "production"


class TestUnbound:
    @pytest.fixture
    def unbound(self) -> Graticule:
        return Graticule.from_dict(DESIGN_DOC)

    def test_every_dimension_is_declared(self, unbound: Graticule) -> None:
        cell = {**PROD_CLOUD, "component": "worker", "connection": "pooler"}
        assert unbound.resolve("db.host", **cell) == "pgbouncer.cloud.internal"
        assert dict(unbound.fixed) == {}

    def test_ambient_dimensions_are_required(self, unbound: Graticule) -> None:
        with pytest.raises(IncompleteQueryError, match="missing dimensions 'env', 'site'"):
            unbound.resolve("db.host", component="worker", connection="pooler")

    def test_ambient_dimensions_can_be_bound(self, unbound: Graticule) -> None:
        g = unbound.bind(env="staging", site="onprem")
        assert g.resolve("db.host", component="worker", connection="pooler") == "db01.corp"
        with pytest.raises(RebindError):
            g.resolve("db.host", env="production", component="worker", connection="pooler")


# -- binding -----------------------------------------------------------------------------------


class TestBind:
    def test_bind_returns_a_new_view(self, prod_cloud: Graticule) -> None:
        worker = prod_cloud.bind(component="worker")
        assert worker is not prod_cloud
        assert dict(worker.fixed) == {**PROD_CLOUD, "component": "worker"}
        assert dict(prod_cloud.fixed) == PROD_CLOUD
        # The parent is unaffected.
        with pytest.raises(IncompleteQueryError):
            prod_cloud.resolve("db.user", connection="direct")

    def test_fixed_is_in_schema_order(self, prod_cloud: Graticule) -> None:
        view = prod_cloud.bind(component="worker").bind(connection="pooler")
        assert list(view.fixed) == ["env", "site", "connection", "component"]
        assert view.resolve("db.host") == "pgbouncer.cloud.internal"

    def test_rebinding_in_bind(self, prod_cloud: Graticule) -> None:
        worker = prod_cloud.bind(component="worker")
        with pytest.raises(RebindError) as excinfo:
            worker.bind(component="manager")
        assert error_message(excinfo) == (
            "bind: cannot set dimension 'component'; this view is bound to {component: worker}"
        )

    def test_rebinding_to_the_same_value_is_still_an_error(self, prod_cloud: Graticule) -> None:
        with pytest.raises(RebindError):
            prod_cloud.bind(component="worker").bind(component="worker")

    def test_rebinding_in_resolve(self, prod_cloud: Graticule) -> None:
        worker = prod_cloud.bind(component="worker")
        with pytest.raises(RebindError, match=r"^db\.user: cannot set dimension 'component'"):
            worker.resolve("db.user", component="manager", connection="direct")

    def test_binding_an_ambient_dimension(self, prod_cloud: Graticule) -> None:
        with pytest.raises(
            AmbientOverrideError, match=r"^bind: cannot set ambient dimension 'env'"
        ):
            prod_cloud.bind(env="staging")

    def test_bind_checks_names_and_values(self, prod_cloud: Graticule) -> None:
        with pytest.raises(UnknownDimensionError, match=r"^bind: unknown dimension 'region'"):
            prod_cloud.bind(region="eu")
        with pytest.raises(UnknownDimensionError, match="'janitor' is not a value"):
            prod_cloud.bind(component="janitor")

    def test_bind_with_nothing(self, prod_cloud: Graticule) -> None:
        view = prod_cloud.bind()
        assert dict(view.fixed) == dict(prod_cloud.fixed)

    def test_failed_bind_leaves_the_engine_usable(self, prod_cloud: Graticule) -> None:
        with pytest.raises(UnknownDimensionError):
            prod_cloud.bind(component="worker", region="eu")
        assert dict(prod_cloud.fixed) == PROD_CLOUD

    def test_view_errors_name_the_full_cell(self) -> None:
        g = Graticule.from_dict(
            {
                "dimensions": DESIGN_DOC["dimensions"],
                "keys": {"k": [{"when": {"component": "manager"}, "value": 1}]},
            },
            ambient=PROD_CLOUD,
        ).bind(component="worker")
        with pytest.raises(UndefinedError) as excinfo:
            g.resolve("k", connection="direct")
        cell = {**PROD_CLOUD, "connection": "direct", "component": "worker"}
        assert excinfo.value.key == "k"
        assert dict(excinfo.value.cell) == cell
        assert error_message(excinfo) == (
            "k @ {env: production, site: cloud, connection: direct, component: worker}: "
            "no rule matches"
        )


# -- immutability and sharing -----------------------------------------------------------------


class TestImmutability:
    def test_attributes_cannot_be_set_or_deleted(self, prod_cloud: Graticule) -> None:
        with pytest.raises(AttributeError):
            prod_cloud._fixed = {}
        with pytest.raises(AttributeError):
            prod_cloud.extra = 1
        with pytest.raises(AttributeError):
            del prod_cloud._schema

    def test_init_cannot_be_called_again(self, prod_cloud: Graticule) -> None:
        with pytest.raises(AttributeError, match="immutable"):
            prod_cloud.__init__(parse_schema(DESIGN_DOC))  # type: ignore[misc]
        assert dict(prod_cloud.fixed) == PROD_CLOUD

    def test_copy_returns_the_engine(self, prod_cloud: Graticule) -> None:
        view = prod_cloud.bind(component="worker")
        for g in (prod_cloud, view):
            assert copy.copy(g) is g
            assert copy.deepcopy(g) is g
        holder = {"config": prod_cloud}
        assert copy.deepcopy(holder)["config"] is prod_cloud

    def test_pickle_round_trip(self, prod_cloud: Graticule) -> None:
        unbound = Graticule.from_dict(DESIGN_DOC)
        for g in (
            prod_cloud,
            prod_cloud.bind(component="worker"),
            unbound,
            unbound.bind(env="staging", component="manager"),
        ):
            copied = pickle.loads(pickle.dumps(g))
            assert type(copied) is Graticule
            assert dict(copied.fixed) == dict(g.fixed)
            assert copied._ambient == g._ambient
            assert copied._bound == g._bound
        worker = pickle.loads(pickle.dumps(prod_cloud.bind(component="worker")))
        assert worker.resolve("db.host", connection="pooler") == "pgbouncer.cloud.internal"
        with pytest.raises(RebindError):
            worker.bind(component="manager")

    def test_bind_keeps_the_subclass(self) -> None:
        class Custom(Graticule):
            __slots__ = ()

        g = Custom.from_dict(DESIGN_DOC, ambient=PROD_CLOUD)
        assert type(g.bind(component="worker")) is Custom

    def test_fixed_is_read_only(self, prod_cloud: Graticule) -> None:
        with pytest.raises(TypeError):
            prod_cloud.fixed["env"] = "staging"  # type: ignore[index]

    def test_repr(self, prod_cloud: Graticule) -> None:
        assert repr(prod_cloud) == "<Graticule 3 keys, fixed {env: production, site: cloud}>"

    def test_concurrent_resolves(self) -> None:
        g = engine({"k": [{"when": {}, "value": [0]}, {"when": {"a": "a1"}, "value": [1]}]}, DIMS)
        errors: list[BaseException] = []

        def work(n: int) -> None:
            try:
                for _ in range(200):
                    a = "a1" if n % 2 else "a2"
                    result = g.resolve("k", a=a, b="b1", c="c1")
                    assert result == ([1] if n % 2 else [0])
                    result.append(n)
            except BaseException as exc:  # pragma: no cover - only on failure
                errors.append(exc)

        threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []


class TestErrorObjects:
    def test_resolution_errors_pickle_and_copy(self) -> None:
        rules = (Rule("k", {"a": "a1"}, 1), Rule("k", {"b": "b1"}, 2))
        cell = {"a": "a1", "b": "b1"}
        for error in (UndefinedError("k", cell), AmbiguityError("k", cell, rules)):
            for copied in (pickle.loads(pickle.dumps(error)), copy.deepcopy(error)):
                assert type(copied) is type(error)
                assert str(copied) == str(error)
                assert copied.key == "k"
                assert dict(copied.cell) == cell
        assert pickle.loads(pickle.dumps(AmbiguityError("k", cell, rules))).rules == rules
