"""Explaining a lookup: Graticule.explain and Explanation (DESIGN.md §9)."""

import copy
import datetime
import itertools
import pickle
import textwrap
from pathlib import Path
from typing import Any

import pytest

from graticule import (
    AmbientOverrideError,
    AmbiguityError,
    BeatenRule,
    Explanation,
    Graticule,
    IncompleteQueryError,
    Outcome,
    RebindError,
    Ref,
    ResolverError,
    Rule,
    Schema,
    SourceLocation,
    UndefinedError,
    UnknownDimensionError,
    UnknownKeyError,
    UnknownSchemeError,
    UnmatchedRule,
    parse_schema,
)
from graticule.explain import _format_value
from graticule.loader import load_schema
from graticule.resolvers import Query

FIXTURE = Path(__file__).parent / "fixtures" / "design_example.yaml"
PROD_CLOUD = {"env": "production", "site": "cloud"}

# The overlap example from DESIGN.md §5, with a default rule and one rule that never matches.
OVERLAP: dict[str, Any] = {
    "dimensions": {
        "env": {"values": ["staging", "production"]},
        "site": {"values": ["onprem", "cloud"]},
        "connection": {"values": ["pooler", "direct"]},
    },
    "keys": {
        "k": [
            {"when": {}, "value": "default"},
            {"when": {"env": "production", "connection": "pooler"}, "value": "a"},
            {"when": {"site": "cloud", "connection": "pooler"}, "value": "b"},
            {"when": {"env": "staging", "site": "onprem"}, "value": "c"},
            {"when": {"connection": "pooler"}, "value": "p"},
        ]
    },
}
OVERLAP_CELL = {"env": "production", "site": "cloud", "connection": "pooler"}


class ExplodingResolver:
    """A resolver for the §4 example's ``vault`` refs that fails the test if it is ever used."""

    scheme = "vault"

    def validate(self, ref: Ref) -> None:
        raise AssertionError("explain() called validate()")

    def resolve(self, ref: Ref, query: Query) -> Any:
        raise AssertionError("explain() called resolve()")


@pytest.fixture
def design(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Graticule:
    """The §4 example loaded from ``graticule.yaml``, bound to production in the cloud."""
    (tmp_path / "graticule.yaml").write_text(FIXTURE.read_text(encoding="utf-8"), "utf-8")
    monkeypatch.chdir(tmp_path)
    return Graticule.load("graticule.yaml", ambient=PROD_CLOUD, resolvers=[ExplodingResolver()])


# -- rendering ---------------------------------------------------------------------------------


def test_design_example_renders_as_shown(design: Graticule) -> None:
    explanation = design.explain("db.host", component="worker", connection="pooler")
    assert str(explanation) == textwrap.dedent(
        """\
        db.host @ {env: production, site: cloud, connection: pooler, component: worker}
          = "pgbouncer.cloud.internal"

          WON      {site: cloud, connection: pooler}   graticule.yaml:23
          BEATEN   {site: cloud}                       graticule.yaml:21   (less specific than winner)
          NO MATCH {site: onprem}                      graticule.yaml:19   (site is cloud)"""  # noqa: E501
    )


def test_a_ref_is_shown_as_written(design: Graticule) -> None:
    explanation = design.explain("db.password", component="manager", connection="direct")
    assert str(explanation) == textwrap.dedent(
        """\
        db.password @ {env: production, site: cloud, connection: direct, component: manager}
          = ref vault:secret/data/db/app_rw#password

          WON      {component: manager}    graticule.yaml:29
          NO MATCH {component: worker}     graticule.yaml:27   (component is manager)
          NO MATCH {component: migrator}   graticule.yaml:31   (component is manager)"""
    )
    assert explanation.winner is not None
    assert explanation.winner.value == Ref("vault", "secret/data/db/app_rw#password")


def test_without_sources_the_source_column_is_left_out() -> None:
    g = Graticule.from_dict(OVERLAP)
    explanation = g.explain("k", env="staging", site="onprem", connection="direct")
    assert str(explanation) == textwrap.dedent(
        """\
        k @ {env: staging, site: onprem, connection: direct}
          = "c"

          WON      {env: staging, site: onprem}
          BEATEN   {}                                      (less specific than winner)
          NO MATCH {env: production, connection: pooler}   (env is staging, connection is direct)
          NO MATCH {site: cloud, connection: pooler}       (site is onprem, connection is direct)
          NO MATCH {connection: pooler}                    (connection is direct)"""
    )


def test_ambiguous_cell_lists_every_tied_rule() -> None:
    explanation = Graticule.from_dict(OVERLAP).explain("k", **OVERLAP_CELL)
    assert str(explanation) == textwrap.dedent(
        """\
        k @ {env: production, site: cloud, connection: pooler}
          ambiguous: 2 rules tie for most specific
          add a rule for {env: production, site: cloud, connection: pooler} to decide

          TIED     {env: production, connection: pooler}   = "a"
          TIED     {site: cloud, connection: pooler}       = "b"
          BEATEN   {}                                      (less specific than {env: production, connection: pooler} and {site: cloud, connection: pooler})
          BEATEN   {connection: pooler}                    (less specific than {env: production, connection: pooler} and {site: cloud, connection: pooler})
          NO MATCH {env: staging, site: onprem}            (env is production, site is cloud)"""  # noqa: E501
    )


def test_ambiguity_with_equal_values_is_still_ambiguous() -> None:
    doc = {
        "dimensions": {"a": {"values": ["x"]}, "b": {"values": ["x"]}},
        "keys": {"k": [{"when": {"a": "x"}, "value": 1}, {"when": {"b": "x"}, "value": 1}]},
    }
    explanation = Graticule.from_dict(doc).explain("k", a="x", b="x")
    assert explanation.outcome is Outcome.AMBIGUOUS
    assert explanation.winner is None
    assert "TIED     {a: x}   = 1\n  TIED     {b: x}   = 1" in str(explanation)


def test_undefined_cell_lists_the_rules_that_miss() -> None:
    doc = {
        "dimensions": {"env": {"values": ["staging", "production"]}},
        "keys": {"k": [{"when": {"env": "production"}, "value": True}]},
    }
    explanation = Graticule.from_dict(doc).explain("k", env="staging")
    assert str(explanation) == textwrap.dedent(
        """\
        k @ {env: staging}
          undefined: no rule matches

          NO MATCH {env: production}   (env is staging)"""
    )
    assert explanation.outcome is Outcome.UNDEFINED
    assert explanation.winner is None
    assert explanation.maximal == ()


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("plain", '"plain"'),
        ('say "hi"\n', '"say \\"hi\\"\\n"'),
        ("café", '"café"'),
        (5432, "5432"),
        (1.5, "1.5"),
        (True, "true"),
        (None, "null"),
        ([], "[]"),
        (["a", 1, False], '["a", 1, false]'),
        ({"host": "h", "port": 5432}, '{"host": "h", "port": 5432}'),
        ({"ref": "vault:x"}, '{"ref": "vault:x"}'),  # a `literal`-wrapped ref-looking mapping
        (Ref("vault", "secret/x#y"), "ref vault:secret/x#y"),
        ([Ref("vault", "x")], "[ref vault:x]"),  # only a hand-built schema can nest a ref
        ({2: "a", True: "b"}, '{2: "a", true: "b"}'),
        (float("inf"), ".inf"),
        (float("-inf"), "-.inf"),
        (float("nan"), ".nan"),
        (datetime.date(2024, 1, 31), "2024-01-31"),
        (datetime.datetime(2024, 1, 31, 12, 30), "2024-01-31T12:30:00"),
        (b"hello", "!!binary aGVsbG8="),
        (frozenset(), "frozenset()"),
    ],
)
def test_format_value(value: object, text: str) -> None:
    assert _format_value(value) == text


def test_yaml_scalars_are_shown_as_written(tmp_path: Path) -> None:
    path = tmp_path / "graticule.yaml"
    path.write_text(
        textwrap.dedent(
            """\
            dimensions:
              a: { values: [x, y, z, w] }
            keys:
              k:
                - { when: { a: x }, value: 2024-01-31 }
                - { when: { a: y }, value: !!binary aGVsbG8= }
                - { when: { a: z }, value: .inf }
                - { when: { a: w }, value: -.inf }
            """
        ),
        encoding="utf-8",
    )
    g = Graticule.load(path)
    shown = [str(g.explain("k", a=a)).splitlines()[1] for a in ("x", "y", "z", "w")]
    assert shown == ["  = 2024-01-31", "  = !!binary aGVsbG8=", "  = .inf", "  = -.inf"]


def test_three_tied_rules_are_listed_with_commas() -> None:
    doc: dict[str, Any] = {
        "dimensions": {d: {"values": ["x"]} for d in "abc"},
        "keys": {"k": [{"when": {}, "value": 0}, *({"when": {d: "x"}, "value": d} for d in "abc")]},
    }
    text = str(Graticule.from_dict(doc).explain("k", a="x", b="x", c="x"))
    assert "  ambiguous: 3 rules tie for most specific\n" in text
    assert "(less specific than {a: x}, {b: x} and {c: x})" in text


def test_wide_characters_keep_columns_aligned() -> None:
    doc = {
        "dimensions": {"loc": {"values": ["東京", "nyc"]}},
        "keys": {
            "k": [{"when": {"loc": "東京"}, "value": 1}, {"when": {"loc": "nyc"}, "value": 2}]
        },
    }
    lines = str(Graticule.from_dict(doc).explain("k", loc="nyc")).splitlines()
    assert lines[-2:] == [
        "  WON      {loc: nyc}",
        "  NO MATCH {loc: 東京}   (loc is nyc)",  # the when is 12 columns wide
    ]


def test_literal_value_is_shown_unwrapped_not_as_a_ref() -> None:
    doc = {
        "dimensions": {"a": {"values": ["x"]}},
        "keys": {"k": [{"when": {}, "value": {"literal": {"ref": "vault:x"}}}]},
    }
    assert str(Graticule.from_dict(doc).explain("k", a="x")).splitlines()[1] == (
        '  = {"ref": "vault:x"}'
    )


# -- structure ---------------------------------------------------------------------------------


def test_structure_of_a_won_lookup(design: Graticule) -> None:
    explanation = design.explain("db.host", component="worker", connection="pooler")
    onprem, cloud, pooler = load_schema("graticule.yaml").keys["db.host"]
    assert explanation.key == "db.host"
    assert dict(explanation.cell) == {**PROD_CLOUD, "connection": "pooler", "component": "worker"}
    assert list(explanation.cell) == ["env", "site", "connection", "component"]
    assert explanation.outcome is Outcome.WON
    assert str(explanation.outcome) == "won"
    assert explanation.winner == pooler
    assert explanation.maximal == (pooler,)
    assert explanation.beaten == (BeatenRule(cloud, (pooler,)),)
    assert explanation.unmatched == (UnmatchedRule(onprem, ("site",)),)
    assert explanation.winner.source == SourceLocation("graticule.yaml", 23)


def test_structure_of_an_ambiguous_lookup() -> None:
    explanation = Graticule.from_dict(OVERLAP).explain("k", **OVERLAP_CELL)
    default, a, b, c, p = (Rule("k", r["when"], r["value"]) for r in OVERLAP["keys"]["k"])
    assert explanation.outcome is Outcome.AMBIGUOUS
    assert explanation.maximal == (a, b)
    assert explanation.beaten == (BeatenRule(default, (a, b)), BeatenRule(p, (a, b)))
    assert explanation.unmatched == (UnmatchedRule(c, ("env", "site")),)


def test_beaten_rule_names_only_the_tied_rules_that_dominate_it() -> None:
    doc: dict[str, Any] = {
        "dimensions": {d: {"values": ["x"]} for d in "abc"},
        "keys": {
            "k": [
                {"when": {"a": "x"}, "value": 1},
                {"when": {"a": "x", "b": "x"}, "value": 2},
                {"when": {"c": "x"}, "value": 3},
            ]
        },
    }
    explanation = Graticule.from_dict(doc).explain("k", a="x", b="x", c="x")
    a, ab, c = (Rule("k", r["when"], r["value"]) for r in doc["keys"]["k"])
    assert explanation.maximal == (ab, c)
    assert explanation.beaten == (BeatenRule(a, (ab,)),)
    assert "BEATEN   {a: x}         (less specific than {a: x, b: x})" in str(explanation)


def every_cell(g: Graticule) -> list[dict[str, str]]:
    dims = g.dimensions
    return [
        dict(zip(dims, combo, strict=True))
        for combo in itertools.product(*(d.values for d in dims.values()))
    ]


def schema_for(doc: str) -> Schema:
    return parse_schema(OVERLAP) if doc == "overlap" else load_schema(FIXTURE)


def expected_explanation(schema: Schema, key: str, cell: dict[str, str]) -> Explanation:
    """Explain a lookup from first principles, independently of the engine (DESIGN.md §5)."""
    rules = schema.keys[key]
    pairs = {id(rule): set(rule.when.items()) for rule in rules}
    matching = [rule for rule in rules if pairs[id(rule)] <= set(cell.items())]
    maximal = [r for r in matching if not any(pairs[id(r)] < pairs[id(o)] for o in matching)]
    beaten = [
        BeatenRule(r, tuple(m for m in maximal if pairs[id(r)] < pairs[id(m)]))
        for r in matching
        if r not in maximal
    ]
    unmatched = [
        UnmatchedRule(r, tuple(d for d, v in r.when.items() if cell[d] != v))
        for r in rules
        if r not in matching
    ]
    return Explanation(key, cell, tuple(maximal), tuple(beaten), tuple(unmatched))


@pytest.mark.parametrize("doc", ["overlap", "design"])
def test_explain_agrees_with_first_principles_everywhere(doc: str) -> None:
    schema = schema_for(doc)
    g = Graticule(schema)
    for key in g.keys:
        for cell in every_cell(g):
            explanation = g.explain(key, **cell)
            expected = expected_explanation(schema, key, cell)
            assert explanation == expected
            # Rules compare without their sources, so check those separately.
            assert [r.source for r in explanation.maximal] == [r.source for r in expected.maximal]
            # Every rule appears exactly once across the three groups, in document order.
            assert len(explanation.maximal) + len(explanation.beaten) + len(
                explanation.unmatched
            ) == len(schema.keys[key])


@pytest.mark.parametrize("doc", ["overlap", "design"])
def test_explain_agrees_with_resolve_everywhere(doc: str) -> None:
    g = Graticule(schema_for(doc))
    for key in g.keys:
        for cell in every_cell(g):
            explanation = g.explain(key, **cell)
            try:
                value = g.resolve(key, **cell)
            except UndefinedError:
                assert explanation.outcome is Outcome.UNDEFINED
            except AmbiguityError as exc:
                assert explanation.outcome is Outcome.AMBIGUOUS
                assert explanation.maximal == exc.rules
            except UnknownSchemeError as exc:
                # The selected value is a reference; this engine has no resolvers.
                assert explanation.winner == exc.rule
            else:
                assert explanation.winner is not None
                assert explanation.winner.value == value


# -- queries -----------------------------------------------------------------------------------


def test_works_on_unbound_engines() -> None:
    g = Graticule.load(FIXTURE)
    explanation = g.explain("db.host", **PROD_CLOUD, connection="direct", component="worker")
    assert explanation.winner is not None
    assert explanation.winner.value == "db.cloud.internal"


def test_works_on_bound_views(design: Graticule) -> None:
    worker = design.bind(component="worker")
    explanation = worker.explain("db.host", connection="pooler")
    assert str(explanation) == str(
        design.explain("db.host", component="worker", connection="pooler")
    )
    with pytest.raises(RebindError):
        worker.explain("db.host", component="worker", connection="pooler")


def test_key_may_be_a_dimension_name() -> None:
    doc = {"dimensions": {"key": {"values": ["x"]}}, "keys": {"k": [{"when": {}, "value": 1}]}}
    assert Graticule.from_dict(doc).explain("k", key="x").cell == {"key": "x"}


@pytest.mark.parametrize(
    ("key", "declared", "error"),
    [
        ("nope", {"component": "worker", "connection": "pooler"}, UnknownKeyError),
        ("db.host", {"component": "worker"}, IncompleteQueryError),
        (
            "db.host",
            {"component": "worker", "connection": "pooler", "x": "y"},
            UnknownDimensionError,
        ),
        ("db.host", {"component": "boss", "connection": "pooler"}, UnknownDimensionError),
        (
            "db.host",
            {"component": "worker", "connection": "pooler", "env": "production"},
            AmbientOverrideError,
        ),
    ],
)
def test_query_is_validated_as_resolve_validates_it(
    design: Graticule, key: str, declared: dict[str, str], error: type[Exception]
) -> None:
    with pytest.raises(error) as from_resolve:
        design.resolve(key, **declared)
    with pytest.raises(error) as from_explain:
        design.explain(key, **declared)
    assert str(from_explain.value) == str(from_resolve.value)


def test_no_resolver_is_ever_called(design: Graticule) -> None:
    # ExplodingResolver fails the test from resolve() or validate(), whichever is called. First
    # show it is reachable: resolve() of the same key does call it.
    with pytest.raises(ResolverError) as excinfo:
        design.resolve("db.password", component="manager", connection="direct")
    assert isinstance(excinfo.value.__cause__, AssertionError)
    for component, connection in itertools.product(
        ["worker", "manager", "migrator"], ["pooler", "direct"]
    ):
        for key in design.keys:
            str(design.explain(key, component=component, connection=connection))


# -- immutability ------------------------------------------------------------------------------


def test_explanation_is_immutable(design: Graticule) -> None:
    explanation = design.explain("db.host", component="worker", connection="pooler")
    with pytest.raises(AttributeError):
        explanation.key = "x"  # type: ignore[misc]
    with pytest.raises(TypeError):
        explanation.cell["env"] = "staging"  # type: ignore[index]
    with pytest.raises(TypeError):
        hash(explanation)


def test_explanation_holds_copies_of_values() -> None:
    doc = {"dimensions": {"a": {"values": ["x"]}}, "keys": {"k": [{"when": {}, "value": [1]}]}}
    g = Graticule.from_dict(doc)
    explanation = g.explain("k", a="x")
    assert explanation.winner is not None
    explanation.winner.value.append(2)
    assert g.resolve("k", a="x") == [1]
    assert g.explain("k", a="x").winner == Rule("k", {}, [1])


def test_a_rule_shared_between_groups_is_one_object() -> None:
    explanation = Graticule.from_dict(OVERLAP).explain("k", **OVERLAP_CELL)
    assert explanation.beaten[0].by[0] is explanation.maximal[0]


def test_explanation_pickles_and_copies(design: Graticule) -> None:
    explanation = design.explain("db.password", component="worker", connection="pooler")
    for clone in (pickle.loads(pickle.dumps(explanation)), copy.deepcopy(explanation)):
        assert clone == explanation
        assert str(clone) == str(explanation)


def test_explanation_can_be_built_directly() -> None:
    rule = Rule("k", {"a": "x"}, "v")
    explanation = Explanation("k", {"a": "x"}, [rule], [], [])  # type: ignore[arg-type]
    assert explanation.maximal == (rule,)
    assert str(explanation) == 'k @ {a: x}\n  = "v"\n\n  WON      {a: x}'


AX = Rule("k", {"a": "x"}, 1)
BX = Rule("k", {"b": "x"}, 2)
ABX = Rule("k", {"a": "x", "b": "x"}, 3)
DEFAULT = Rule("k", {}, 0)
CELL = {"a": "x", "b": "x"}


@pytest.mark.parametrize(
    ("cell", "maximal", "beaten", "unmatched", "problem"),
    [
        (CELL, [Rule("j", {}, 0)], [], [], "is for key 'j'"),
        ({"b": "y"}, [], [], [UnmatchedRule(AX, ("a",))], "not in the cell"),
        (CELL, [AX, AX], [], [], "more than once"),
        ({"a": "y", "b": "x"}, [AX], [], [], "maximal rule {a: x} does not match"),
        (CELL, [AX, ABX], [], [], "is dominated by another maximal rule"),
        (CELL, [ABX], [BeatenRule(DEFAULT, ())], [], "must list the maximal rules"),
        (CELL, [AX, BX], [BeatenRule(DEFAULT, (AX,))], [], "must list the maximal rules"),
        (CELL, [ABX], [BeatenRule(AX, (BX,))], [], "must list the maximal rules"),
        ({"a": "y", "b": "x"}, [], [BeatenRule(AX, ())], [], "beaten rule {a: x} does not"),
        (CELL, [], [], [UnmatchedRule(AX, ())], "must list the dimensions"),
        ({"a": "y", "b": "y"}, [], [], [UnmatchedRule(ABX, ("a",))], "must list the dimensions"),
    ],
)
def test_inconsistent_explanation_is_rejected(
    cell: dict[str, str],
    maximal: list[Rule],
    beaten: list[BeatenRule],
    unmatched: list[UnmatchedRule],
    problem: str,
) -> None:
    with pytest.raises(ValueError, match="inconsistent Explanation") as excinfo:
        Explanation("k", cell, tuple(maximal), tuple(beaten), tuple(unmatched))
    assert problem in str(excinfo.value)


def test_explanation_reports_every_inconsistency_at_once() -> None:
    with pytest.raises(ValueError) as excinfo:
        Explanation("k", CELL, (AX, ABX), (), (UnmatchedRule(BX, ()),))
    assert str(excinfo.value).count(";") == 1


class SubExplanation(Explanation):
    pass


def test_subclass_pickles_as_itself() -> None:
    explanation = Graticule.from_dict(OVERLAP).explain("k", **OVERLAP_CELL)
    sub = SubExplanation(
        explanation.key,
        explanation.cell,
        explanation.maximal,
        explanation.beaten,
        explanation.unmatched,
    )
    clone = pickle.loads(pickle.dumps(sub))
    assert type(clone) is SubExplanation
    assert clone == sub
