"""Static checking: Graticule.check and CheckReport (DESIGN.md §7)."""

import copy
import itertools
import pickle
import textwrap
import time
from pathlib import Path
from typing import Any

import pytest

from graticule import (
    AmbientOverrideError,
    Ambiguity,
    AmbiguityError,
    CheckReport,
    DeadRule,
    Gap,
    Graticule,
    InvalidRef,
    RebindError,
    Ref,
    Rule,
    UndefinedError,
    UnknownDimensionError,
    UnknownScheme,
    UnknownSchemeError,
    parse_schema,
)
from graticule.resolvers import Query

FIXTURE = Path(__file__).parent / "fixtures" / "design_example.yaml"
PROD_CLOUD = {"env": "production", "site": "cloud"}

DIMENSIONS: dict[str, Any] = {
    "env": {"values": ["staging", "production"], "ambient": True},
    "site": {"values": ["onprem", "cloud"]},
    "connection": {"values": ["pooler", "direct"]},
}


def doc(**keys: list[dict[str, Any]]) -> dict[str, Any]:
    """A document over DIMENSIONS (8 cells) with the given keys."""
    return {"dimensions": DIMENSIONS, "keys": keys}


def rule(value: Any, **when: str) -> dict[str, Any]:
    return {"when": when, "value": value}


def ref(text: str) -> dict[str, str]:
    return {"ref": text}


class ResolveCalled(BaseException):
    """Raised by a test resolver's ``resolve``. Not an ``Exception``, so nothing swallows it."""


class NoResolveResolver:
    """A ``vault`` resolver that records what it validates and fails the test if ``resolve``
    runs: it records the call and raises :class:`ResolveCalled`."""

    scheme = "vault"

    def __init__(self) -> None:
        self.validated: list[Ref] = []
        self.resolved: list[Ref] = []

    def validate(self, ref: Ref) -> None:
        self.validated.append(ref)

    def resolve(self, ref: Ref, query: Query) -> Any:
        self.resolved.append(ref)
        raise ResolveCalled


class RejectingResolver:
    """A ``vault`` resolver whose ``validate`` rejects every path without a ``#``."""

    scheme = "vault"

    def validate(self, ref: Ref) -> None:
        if "#" not in ref.path:
            raise ValueError("vault refs must be 'path#field'")

    def resolve(self, ref: Ref, query: Query) -> Any:
        raise AssertionError("check() called resolve()")


def cell(**values: str) -> dict[str, str]:
    """A full cell of DIMENSIONS, in schema order."""
    return {name: values[name] for name in DIMENSIONS}


# -- the design example ------------------------------------------------------------------------


@pytest.fixture
def design(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The §4 example as ``graticule.yaml`` in the current directory."""
    (tmp_path / "graticule.yaml").write_text(FIXTURE.read_text(encoding="utf-8"), "utf-8")
    monkeypatch.chdir(tmp_path)
    return Path("graticule.yaml")


@pytest.mark.parametrize("ambient", [None, PROD_CLOUD, {"env": "staging", "site": "onprem"}])
def test_design_example_is_ok(design: Path, ambient: dict[str, str] | None) -> None:
    resolver = NoResolveResolver()
    report = Graticule.load(design, ambient=ambient, resolvers=[resolver]).check()
    assert report.ok
    assert report == CheckReport(ambient or {})
    scope = ", ".join(f"{name}: {value}" for name, value in (ambient or {}).items())
    assert str(report) == f"check @ {{{scope}}}: ok"
    # Every reference was validated once; resolve() was never called.
    assert [str(r) for r in resolver.validated] == [
        "vault:secret/data/db/app_ro#password",
        "vault:secret/data/db/app_rw#password",
        "vault:secret/data/db/owner#password",
    ]


def test_design_example_without_a_resolver_reports_unknown_schemes(design: Path) -> None:
    report = Graticule.load(design, ambient=PROD_CLOUD).check()
    assert not report.ok
    assert [(f.key, dict(f.rule.when), f.scheme) for f in report.unknown_schemes] == [
        ("db.password", {"component": "worker"}, "vault"),
        ("db.password", {"component": "manager"}, "vault"),
        ("db.password", {"component": "migrator"}, "vault"),
    ]
    assert str(report) == textwrap.dedent(
        """\
        check @ {env: production, site: cloud}: 3 errors
          NO RESOLVER db.password {component: worker} at graticule.yaml:27: no resolver for scheme 'vault'
          NO RESOLVER db.password {component: manager} at graticule.yaml:29: no resolver for scheme 'vault'
          NO RESOLVER db.password {component: migrator} at graticule.yaml:31: no resolver for scheme 'vault'"""  # noqa: E501
    )


# -- gaps --------------------------------------------------------------------------------------


def test_gap_is_reported_at_every_uncovered_cell_in_order() -> None:
    g = Graticule.from_dict(doc(k=[rule(1, site="cloud"), rule(2, env="staging", site="onprem")]))
    report = g.check()
    assert not report.ok
    assert report.gaps == (
        Gap("k", cell(env="production", site="onprem", connection="pooler")),
        Gap("k", cell(env="production", site="onprem", connection="direct")),
    )
    assert report.ambiguities == ()
    assert report.dead_rules == ()
    assert str(report.gaps[0]) == (
        "k @ {env: production, site: onprem, connection: pooler}: no rule matches"
    )


def test_gaps_are_ordered_by_key_then_cell() -> None:
    g = Graticule.from_dict(doc(b=[rule(1, env="staging")], a=[rule(1, connection="pooler")]))
    gaps = g.check(site="cloud").gaps
    assert [(gap.key, gap.cell["env"], gap.cell["connection"]) for gap in gaps] == [
        ("b", "production", "pooler"),
        ("b", "production", "direct"),
        ("a", "staging", "direct"),
        ("a", "production", "direct"),
    ]


# -- ambiguities -------------------------------------------------------------------------------


OVERLAP = doc(
    k=[
        rule("default"),
        rule("a", env="production", connection="pooler"),
        rule("b", site="cloud", connection="pooler"),
    ]
)


def test_ambiguity_names_the_tied_rules() -> None:
    report = Graticule.from_dict(OVERLAP).check()
    assert not report.ok
    (ambiguity,) = report.ambiguities
    assert ambiguity.key == "k"
    assert ambiguity.cell == cell(env="production", site="cloud", connection="pooler")
    assert [r.value for r in ambiguity.rules] == ["a", "b"]
    assert str(ambiguity) == (
        "k @ {env: production, site: cloud, connection: pooler}: 2 rules tie "
        "({env: production, connection: pooler}, {site: cloud, connection: pooler}); "
        "add a rule for {env: production, site: cloud, connection: pooler} to decide"
    )


def test_equal_values_are_still_ambiguous() -> None:
    g = Graticule.from_dict(doc(k=[rule(1, env="production"), rule(1, site="cloud"), rule(0)]))
    assert len(g.check().ambiguities) == 2  # production/cloud x both connections


def test_deciding_rule_fixes_the_ambiguity() -> None:
    fixed = copy.deepcopy(OVERLAP)
    fixed["keys"]["k"].append(rule("b", env="production", site="cloud", connection="pooler"))
    g = Graticule.from_dict(fixed)
    assert g.check() == CheckReport({})
    # In the cell where they tied, the formerly tied rules are now beaten, but each still wins
    # elsewhere, so none is dead.
    tied_cell = {"env": "production", "site": "cloud", "connection": "pooler"}
    assert g.check(**tied_cell) == CheckReport(tied_cell)


# -- dead rules --------------------------------------------------------------------------------


def test_dead_rule_is_a_warning() -> None:
    g = Graticule.from_dict(
        doc(
            k=[
                rule("default"),
                rule("p", connection="pooler"),
                rule("x", site="onprem", connection="pooler"),
                rule("y", site="cloud", connection="pooler"),
            ]
        )
    )
    report = g.check()
    assert report.ok
    assert report.dead_rules == (DeadRule("k", Rule("k", {"connection": "pooler"}, "p")),)
    assert report.warnings == report.dead_rules
    assert report.errors == ()
    assert str(report) == textwrap.dedent(
        """\
        check @ {}: 1 warning
          DEAD RULE   k {connection: pooler}: never selected; more specific rules cover it everywhere"""  # noqa: E501
    )


def test_rule_beaten_only_within_a_slice_is_not_dead() -> None:
    # {connection: pooler} loses to {site: cloud, connection: pooler} in the cloud, but still
    # wins on-premises, so it cannot be deleted.
    g = Graticule.from_dict(
        doc(
            k=[
                rule("default"),
                rule("p", connection="pooler"),
                rule("y", site="cloud", connection="pooler"),
            ]
        )
    )
    assert g.check(site="cloud") == CheckReport({"site": "cloud"})
    assert g.bind(site="cloud").check() == g.check(site="cloud")


def test_default_with_an_ambient_override_is_not_dead() -> None:
    data = doc(k=[rule("debug"), rule("info", env="production")])
    assert Graticule.from_dict(data, ambient={"env": "production"}).check().ok
    assert Graticule.from_dict(data, ambient={"env": "production"}).check().dead_rules == ()


def test_dead_rule_is_reported_whatever_the_scope() -> None:
    # {env: staging} is beaten everywhere by the two staging rules below it. A production check
    # never reaches it, but it can still be deleted, so every check reports it.
    g = Graticule.from_dict(
        doc(
            k=[
                rule(0),
                rule(1, env="staging"),
                rule(2, env="staging", site="onprem"),
                rule(3, env="staging", site="cloud"),
            ]
        )
    )
    expected = (DeadRule("k", Rule("k", {"env": "staging"}, 1)),)
    assert g.check().dead_rules == expected
    assert g.check(env="production").dead_rules == expected
    assert g.check(env="staging", site="cloud").dead_rules == expected


def test_rule_outside_the_scope_is_not_dead() -> None:
    g = Graticule.from_dict(doc(k=[rule(1), rule(2, env="staging")]), ambient={"env": "production"})
    report = g.check()
    assert report == CheckReport({"env": "production"})


def test_tied_rule_is_not_dead() -> None:
    # {env: production} and {site: cloud} tie at production/cloud and are beaten everywhere
    # else they match. They never win, but tied is not dead: the tie is the problem reported.
    g = Graticule.from_dict(
        doc(
            k=[
                rule(0),
                rule(1, env="production"),
                rule(2, site="cloud"),
                rule(3, env="production", site="onprem"),
                rule(4, env="staging", site="cloud"),
            ]
        )
    )
    report = g.check()
    assert len(report.ambiguities) == 2
    assert report.dead_rules == ()


# -- references --------------------------------------------------------------------------------


def test_invalid_ref_is_reported_with_the_resolver_message() -> None:
    g = Graticule.from_dict(
        doc(k=[rule(ref("vault:good#f")), rule(ref("vault:bad"), site="cloud")]),
        resolvers=[RejectingResolver()],
    )
    report = g.check()
    assert not report.ok
    (invalid,) = report.invalid_refs
    assert invalid.key == "k"
    assert invalid.rule.value == Ref("vault", "bad")
    assert invalid.error == "ValueError: vault refs must be 'path#field'"
    assert str(invalid) == (
        "k {site: cloud}: ref vault:bad rejected: ValueError: vault refs must be 'path#field'"
    )


def test_invalid_ref_without_a_message_names_the_type() -> None:
    class Picky:
        scheme = "vault"

        def validate(self, ref: Ref) -> None:
            raise KeyError

        def resolve(self, ref: Ref, query: Query) -> Any:
            raise AssertionError

    report = Graticule.from_dict(doc(k=[rule(ref("vault:x"))]), resolvers=[Picky()]).check()
    assert [i.error for i in report.invalid_refs] == ["KeyError"]


def test_a_resolver_without_validate_accepts_every_ref() -> None:
    class Plain:
        scheme = "vault"

        def resolve(self, ref: Ref, query: Query) -> Any:
            raise AssertionError("check() called resolve()")

    report = Graticule.from_dict(doc(k=[rule(ref("vault:x"))]), resolvers=[Plain()]).check()
    assert report.ok


def test_validate_is_read_when_the_engine_is_built() -> None:
    resolver = RejectingResolver()
    g = Graticule.from_dict(doc(k=[rule(ref("vault:bad"))]), resolvers=[resolver])
    resolver.validate = lambda ref: None  # type: ignore[method-assign]
    assert len(g.check().invalid_refs) == 1


def test_validate_runs_once_per_selectable_rule() -> None:
    resolver = NoResolveResolver()
    g = Graticule.from_dict(
        doc(
            k=[
                rule(ref("vault:default")),
                rule(ref("vault:cloud"), site="cloud"),
                rule(ref("vault:staging"), env="staging"),  # ties with cloud at staging/cloud
            ]
        ),
        resolvers=[resolver],
    )
    g.check()
    assert [r.path for r in resolver.validated] == ["default", "cloud", "staging"]


DEAD_AND_OUT_OF_SCOPE_REFS = doc(
    k=[
        rule("plain"),
        rule(ref("SCHEME:beaten"), site="cloud"),
        rule("x", site="cloud", connection="pooler"),
        rule("y", site="cloud", connection="direct"),
        rule(ref("SCHEME:staging"), env="staging", site="onprem"),
    ]
)


def test_refs_in_dead_or_out_of_scope_rules_are_not_checked() -> None:
    data = copy.deepcopy(DEAD_AND_OUT_OF_SCOPE_REFS)
    for r in data["keys"]["k"]:
        if isinstance(r["value"], dict):
            r["value"]["ref"] = r["value"]["ref"].replace("SCHEME", "nowhere")
    report = Graticule.from_dict(data, ambient={"env": "production"}).check()
    assert report.ok
    assert report.unknown_schemes == ()
    assert [r.rule.value for r in report.dead_rules] == [Ref("nowhere", "beaten")]


def test_validate_is_not_called_for_dead_or_out_of_scope_rules() -> None:
    data = copy.deepcopy(DEAD_AND_OUT_OF_SCOPE_REFS)
    for r in data["keys"]["k"]:
        if isinstance(r["value"], dict):
            r["value"]["ref"] = r["value"]["ref"].replace("SCHEME", "vault")
    resolver = NoResolveResolver()
    Graticule.from_dict(data, ambient={"env": "production"}, resolvers=[resolver]).check()
    assert resolver.validated == []
    # On the unbound engine the staging ref can be selected, so it is validated.
    Graticule.from_dict(data, resolvers=[resolver]).check()
    assert [str(r) for r in resolver.validated] == ["vault:staging"]


def test_unknown_scheme_is_reported_even_with_other_resolvers() -> None:
    g = Graticule.from_dict(
        doc(k=[rule(ref("vault:a#b")), rule(ref("aws:x"), site="cloud")]),
        resolvers=[NoResolveResolver()],
    )
    assert g.check().unknown_schemes == (
        UnknownScheme("k", Rule("k", {"site": "cloud"}, Ref("aws", "x")), "aws"),
    )


def test_resolve_is_never_called(design: Path) -> None:
    # NoResolveResolver.resolve records the call and raises a BaseException, which no
    # `except Exception` can swallow.
    resolver = NoResolveResolver()
    g = Graticule.load(design, resolvers=[resolver])
    assert g.check().ok
    assert g.check(env="staging", component="migrator").ok
    assert resolver.resolved == []
    with pytest.raises(ResolveCalled):  # the resolver itself does fail when called
        g.resolve(
            "db.password", env="staging", site="cloud", connection="direct", component="worker"
        )


def test_invalid_ref_whose_message_cannot_be_built_names_the_type() -> None:
    class Unprintable(Exception):
        def __str__(self) -> str:
            raise RuntimeError("no message")

    class Picky(NoResolveResolver):
        def validate(self, ref: Ref) -> None:
            raise Unprintable

    report = Graticule.from_dict(doc(k=[rule(ref("vault:x"))]), resolvers=[Picky()]).check()
    assert [i.error for i in report.invalid_refs] == [
        f"{__name__}.test_invalid_ref_whose_message_cannot_be_built_names_the_type.<locals>.Unprintable"
    ]


def test_invalid_ref_message_stays_on_one_line() -> None:
    class Picky(NoResolveResolver):
        def validate(self, ref: Ref) -> None:
            raise ValueError("first line\r\nsecond line")

    report = Graticule.from_dict(doc(k=[rule(ref("vault:x"))]), resolvers=[Picky()]).check()
    (invalid,) = report.invalid_refs
    assert invalid.error == "ValueError: first line\r\nsecond line"
    assert str(invalid) == "k {}: ref vault:x rejected: ValueError: first line\\r\\nsecond line"
    assert len(str(report).splitlines()) == 2


def test_validate_raising_a_base_exception_propagates() -> None:
    class Interrupting(NoResolveResolver):
        def validate(self, ref: Ref) -> None:
            raise KeyboardInterrupt

    g = Graticule.from_dict(doc(k=[rule(ref("vault:x"))]), resolvers=[Interrupting()])
    with pytest.raises(KeyboardInterrupt):
        g.check()


# -- scope and slices --------------------------------------------------------------------------


def test_scope_lists_fixed_coordinates_and_the_slice_in_schema_order() -> None:
    g = Graticule.from_dict(doc(k=[rule(1)]), ambient={"env": "staging"})
    assert dict(g.check(connection="direct").scope) == {"env": "staging", "connection": "direct"}
    view = g.bind(connection="pooler")
    assert dict(view.check(site="cloud").scope) == {
        "env": "staging",
        "site": "cloud",
        "connection": "pooler",
    }


def test_unbound_engine_may_slice_on_an_ambient_dimension() -> None:
    g = Graticule.from_dict(doc(k=[rule(1, env="staging")]))
    assert g.check(env="staging").ok
    assert len(g.check(env="production").gaps) == 4


@pytest.mark.parametrize(
    ("slice_", "error", "message"),
    [
        ({"colour": "red"}, UnknownDimensionError, "check: unknown dimension 'colour'"),
        ({"connection": "moon"}, UnknownDimensionError, "check: 'moon' is not a value of"),
        ({"env": "staging"}, AmbientOverrideError, "check: cannot set ambient dimension 'env'"),
        ({"site": "cloud"}, RebindError, "check: cannot set dimension 'site'"),
    ],
)
def test_slice_is_validated_like_a_query(
    slice_: dict[str, str], error: type[Exception], message: str
) -> None:
    g = Graticule.from_dict(doc(k=[rule(1)]), ambient={"env": "production"}).bind(site="onprem")
    with pytest.raises(error, match=message):
        g.check(**slice_)


def test_slice_may_name_key_or_self() -> None:
    dimensions = {"key": {"values": ["a"]}, "self": {"values": ["b"]}}
    g = Graticule.from_dict({"dimensions": dimensions, "keys": {"k": [rule(1)]}})
    assert g.check(key="a", self="b").ok


# -- agreement with resolve() ------------------------------------------------------------------


def every_cell(g: Graticule) -> list[dict[str, str]]:
    names = list(g.dimensions)
    return [
        dict(zip(names, values, strict=True))
        for values in itertools.product(*(d.values for d in g.dimensions.values()))
    ]


def test_check_agrees_with_resolve_everywhere() -> None:
    g = Graticule.from_dict(
        doc(
            a=[rule(1, site="cloud"), rule(2, env="staging", site="onprem")],
            b=list(OVERLAP["keys"]["k"]),
            c=[rule(ref("nowhere:x"), connection="pooler"), rule(0)],
        )
    )
    report = g.check()
    gaps = {(gap.key, tuple(gap.cell.items())) for gap in report.gaps}
    ties = {(a.key, tuple(a.cell.items())): a.rules for a in report.ambiguities}
    unknown = {(u.key, tuple(u.rule.when.items())) for u in report.unknown_schemes}
    seen_unknown = set()
    for key in g.keys:
        for c in every_cell(g):
            where = (key, tuple(c.items()))
            try:
                g.resolve(key, **c)
            except UndefinedError:
                assert where in gaps
                gaps.remove(where)
            except AmbiguityError as exc:
                assert ties.pop(where) == exc.rules
            except UnknownSchemeError as exc:
                seen_unknown.add((key, tuple(exc.rule.when.items())))
    assert gaps == set()
    assert ties == {}
    assert seen_unknown == unknown != set()


@pytest.mark.parametrize("scope", [{}, {"env": "production"}, {"env": "staging", "site": "cloud"}])
def test_dead_rules_agree_with_explain_over_the_whole_space(scope: dict[str, str]) -> None:
    # A rule is dead exactly when explain() never lists it as maximal, in any cell.
    schema = parse_schema(
        doc(
            a=list(OVERLAP["keys"]["k"]),
            b=[rule(0), rule(1, connection="pooler"), rule(2, site="onprem", connection="pooler")],
            c=[rule(0), rule(1, env="staging"), rule(2, env="staging", site="onprem")],
            d=[
                rule(0, env="production"),
                rule(1, env="staging"),
                rule(2),
                rule(3, env="production", site="cloud"),
            ],
        )
    )
    g = Graticule(schema)
    expected: list[DeadRule] = []
    for key, rules in schema.keys.items():
        maximal = [r for c in every_cell(g) for r in g.explain(key, **c).maximal]
        expected.extend(DeadRule(key, r) for r in rules if r not in maximal)
    assert g.check(**scope).dead_rules == tuple(expected) != ()


# -- the report --------------------------------------------------------------------------------


def test_report_holds_copies_of_rules() -> None:
    data = doc(k=[rule([1], env="production"), rule([2], site="cloud"), rule([0])])
    g = Graticule.from_dict(data)
    (first, *_) = g.check().ambiguities
    first.rules[0].value.append("changed")
    assert g.check().ambiguities[0].rules[0].value == [1]
    assert g.resolve("k", env="production", site="onprem", connection="direct") == [1]


def test_a_rule_in_several_findings_is_one_object() -> None:
    g = Graticule.from_dict(doc(k=[rule(1, env="production"), rule(2, site="cloud"), rule(0)]))
    first, second = g.check().ambiguities
    assert first.rules[0] is second.rules[0]


def test_report_is_immutable_and_pickles() -> None:
    report = Graticule.from_dict(OVERLAP, ambient={"env": "production"}).check()
    with pytest.raises(AttributeError):
        report.gaps = ()  # type: ignore[misc]
    with pytest.raises(TypeError):
        report.scope["env"] = "staging"  # type: ignore[index]
    assert pickle.loads(pickle.dumps(report)) == report
    assert copy.deepcopy(report) == report
    with pytest.raises(TypeError):
        hash(report)


def test_every_finding_pickles() -> None:
    r = Rule("k", {"env": "production"}, Ref("vault", "x"))
    findings: list[object] = [
        Gap("k", {"env": "production"}),
        Ambiguity("k", {"env": "production"}, (r, r)),
        DeadRule("k", r),
        UnknownScheme("k", r, "vault"),
        InvalidRef("k", r, "ValueError: no"),
    ]
    for finding in findings:
        assert pickle.loads(pickle.dumps(finding)) == finding


def test_report_text_lists_errors_then_warnings() -> None:
    g = Graticule.from_dict(
        doc(
            k=[rule(1, site="cloud"), rule(2, env="staging", site="onprem")],
            a=[rule(1, env="production"), rule(2, connection="pooler", site="onprem"), rule(0)],
            j=[rule(ref("vault:bad")), rule(ref("aws:x"), site="cloud")],
            d=[rule(0, env="production"), rule(1, env="staging"), rule(2)],
        ),
        resolvers=[RejectingResolver()],
    )
    assert str(g.check(env="production")) == textwrap.dedent(
        """\
        check @ {env: production}: 5 errors, 1 warning
          GAP         k @ {env: production, site: onprem, connection: pooler}: no rule matches
          GAP         k @ {env: production, site: onprem, connection: direct}: no rule matches
          AMBIGUOUS   a @ {env: production, site: onprem, connection: pooler}: 2 rules tie ({env: production}, {connection: pooler, site: onprem}); add a rule for {env: production, site: onprem, connection: pooler} to decide
          NO RESOLVER j {site: cloud}: no resolver for scheme 'aws'
          INVALID REF j {}: ref vault:bad rejected: ValueError: vault refs must be 'path#field'
          DEAD RULE   d {}: never selected; more specific rules cover it everywhere"""  # noqa: E501
    )


# -- performance -------------------------------------------------------------------------------


def test_checks_a_realistic_space_quickly() -> None:
    # 2048 cells x 30 keys x 10 rules: about 1 s on a laptop. The bound is loose so that slow
    # CI runners pass; a quadratic blow-up in cells or keys would still fail it.
    dimensions = {
        f"d{i}": {"values": [f"v{j}" for j in range(n)]}
        for i, n in enumerate([4, 4, 4, 4, 2, 2, 2])
    }
    rules = [
        rule(0),
        *(rule(j, d0=f"v{j}") for j in range(4)),
        *(rule(j, d0=f"v{j}", d1="v0") for j in range(4)),
        rule(9, d2="v1"),
    ]
    g = Graticule.from_dict({"dimensions": dimensions, "keys": {f"k{n}": rules for n in range(30)}})
    start = time.perf_counter()
    report = g.check()
    elapsed = time.perf_counter() - start
    # Every cell with d2 = v1 ties a d0 rule with the d2 rule.
    assert len(report.ambiguities) == 30 * 2048 // 4
    assert elapsed < 10
