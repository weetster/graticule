"""References, resolvers and Secret (DESIGN.md §8)."""

import copy
import pickle
import traceback
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from graticule import (
    DuplicateSchemeError,
    Graticule,
    GraticuleError,
    Query,
    Ref,
    Resolver,
    ResolverError,
    Rule,
    SchemaError,
    Secret,
    SourceLocation,
    UnknownSchemeError,
    parse_schema,
)

PASSWORD = "hunter2-do-not-leak"

DOC: dict[str, Any] = {
    "dimensions": {
        "env": {"values": ["staging", "production"], "ambient": True},
        "component": {"values": ["worker", "manager"]},
    },
    "keys": {
        "db.password": [{"when": {}, "value": {"ref": "vault:secret/db#password"}}],
        "db.user": [{"when": {}, "value": "app"}],
        "db.options": [{"when": {}, "value": {"pool": [1, 2]}}],
        "escaped": [{"when": {}, "value": {"literal": {"ref": "vault:not/a/ref"}}}],
        "token": [{"when": {}, "value": {"ref": "env:TOKEN"}}],
    },
}


class RecordingResolver:
    """A vault resolver that answers by component and records each call."""

    scheme = "vault"

    def __init__(self, *, sensitive: bool = True) -> None:
        self.sensitive = sensitive
        self.calls: list[tuple[Ref, Query]] = []

    def resolve(self, ref: Ref, query: Query) -> str:
        self.calls.append((ref, query))
        return f"{PASSWORD}-{query['component']}"


class FailingResolver:
    scheme = "vault"

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    def resolve(self, ref: Ref, query: Query) -> str:
        secret = PASSWORD  # a local in the resolver's frame, outside graticule's traceback
        assert secret
        raise self.exc


class PlainResolver:
    """A resolver with only the required members: picklable, with no ``sensitive``."""

    scheme = "vault"

    def resolve(self, ref: Ref, query: Query) -> str:
        return PASSWORD


class SecretReturningResolver:
    scheme = "vault"
    sensitive = False

    def resolve(self, ref: Ref, query: Query) -> Secret[str]:
        return Secret(PASSWORD)


class ValidatingResolver(PlainResolver):
    def __init__(self) -> None:
        self.validated: list[Ref] = []

    def validate(self, ref: Ref) -> None:
        self.validated.append(ref)


class SubSecret(Secret[str]):
    __slots__ = ()


def make(*resolvers: Resolver, ambient: Mapping[str, str] | None = None) -> Graticule:
    return Graticule.from_dict(
        DOC, ambient={"env": "production"} if ambient is None else ambient, resolvers=resolvers
    )


# -- dereferencing -----------------------------------------------------------------------------


class TestDereference:
    def test_resolver_chooses_by_query(self) -> None:
        g = make(RecordingResolver(sensitive=False))
        assert g.resolve("db.password", component="worker") == f"{PASSWORD}-worker"
        assert g.resolve("db.password", component="manager") == f"{PASSWORD}-manager"

    def test_resolver_gets_the_ref_and_the_full_read_only_cell(self) -> None:
        resolver = RecordingResolver()
        make(resolver).bind(component="manager").resolve("db.password")
        [(ref, query)] = resolver.calls
        assert ref == Ref("vault", "secret/db#password")
        assert list(query.items()) == [("env", "production"), ("component", "manager")]
        assert isinstance(query, MappingProxyType)

    def test_unbound_engine_passes_every_dimension(self) -> None:
        resolver = RecordingResolver()
        g = Graticule.from_dict(DOC, resolvers=[resolver])
        g.resolve("db.password", env="staging", component="worker")
        assert dict(resolver.calls[0][1]) == {"env": "staging", "component": "worker"}

    def test_every_lookup_calls_the_resolver(self) -> None:
        resolver = RecordingResolver()
        g = make(resolver)
        g.resolve("db.password", component="worker")
        g.resolve("db.password", component="worker")
        assert len(resolver.calls) == 2

    @pytest.mark.parametrize(
        ("key", "expected"),
        [
            ("db.user", "app"),
            ("db.options", {"pool": [1, 2]}),
            ("escaped", {"ref": "vault:not/a/ref"}),
        ],
    )
    def test_non_ref_values_never_touch_a_resolver(self, key: str, expected: object) -> None:
        resolver = RecordingResolver()
        assert make(resolver).resolve(key, component="worker") == expected
        assert resolver.calls == []

    def test_non_ref_values_need_no_resolver(self) -> None:
        assert make().resolve("db.user", component="worker") == "app"

    def test_validate_is_not_called_by_resolve(self) -> None:
        resolver = ValidatingResolver()
        make(resolver).resolve("db.password", component="worker")
        assert resolver.validated == []

    def test_scheme_must_match_exactly(self) -> None:
        doc = {**DOC, "keys": {"k": [{"when": {}, "value": {"ref": "Vault:x"}}]}}
        g = Graticule.from_dict(doc, ambient={"env": "production"}, resolvers=[PlainResolver()])
        with pytest.raises(UnknownSchemeError):
            g.resolve("k", component="worker")


class TestSensitivity:
    def test_results_are_secret_by_default(self) -> None:
        value = make(PlainResolver()).resolve("db.password", component="worker")
        assert isinstance(value, Secret)
        assert value.reveal() == PASSWORD

    def test_sensitive_true(self) -> None:
        value = make(RecordingResolver(sensitive=True)).resolve("db.password", component="worker")
        assert isinstance(value, Secret)
        assert value.reveal() == f"{PASSWORD}-worker"

    def test_non_sensitive_results_are_plain(self) -> None:
        value = make(RecordingResolver(sensitive=False)).resolve("db.password", component="worker")
        assert value == f"{PASSWORD}-worker"

    def test_a_secret_result_is_not_wrapped_again(self) -> None:
        value = make(SecretReturningResolver()).resolve("db.password", component="worker")
        assert value == Secret(PASSWORD)
        assert value.reveal() == PASSWORD


# -- Secret ------------------------------------------------------------------------------------


class TestSecret:
    def test_masked_when_printed(self) -> None:
        secret = Secret(PASSWORD)
        for shown in (
            repr(secret),
            str(secret),
            f"{secret}",
            f"{secret!r}",
            f"{secret:>40}",
            "%s %r" % (secret, secret),  # noqa: UP031
            repr([secret]),
            repr({"password": secret}),
        ):
            assert PASSWORD not in shown
            assert "**********" in shown
        assert repr(secret) == "Secret('**********')"
        assert str(secret) == "**********"

    def test_reveal(self) -> None:
        value = {"user": "u", "password": PASSWORD}
        assert Secret(value).reveal() is value

    def test_equality_and_hash(self) -> None:
        assert Secret("a") == Secret("a")
        assert Secret("a") != Secret("b")
        assert Secret("a") != "a"
        assert hash(Secret("a")) == hash(Secret("a"))
        assert len({Secret("a"), Secret("a"), Secret("b")}) == 2

    def test_generic(self) -> None:
        secret = Secret[str](PASSWORD)
        assert secret.reveal() == PASSWORD

    @pytest.mark.parametrize(
        ("value", "truth"), [("", False), (None, False), (False, False), ("x", True), ([0], True)]
    )
    def test_truth_follows_the_value(self, value: object, truth: bool) -> None:
        assert bool(Secret(value)) is truth

    def test_no_dict(self) -> None:
        with pytest.raises(TypeError):
            vars(Secret(PASSWORD))

    def test_subclass_pickles_as_itself(self) -> None:
        copied = pickle.loads(pickle.dumps(SubSecret(PASSWORD)))
        assert type(copied) is SubSecret
        assert copied.reveal() == PASSWORD

    def test_immutable(self) -> None:
        secret = Secret(PASSWORD)
        with pytest.raises(AttributeError):
            secret._value = "x"
        with pytest.raises(AttributeError):
            del secret._value
        with pytest.raises(AttributeError):
            secret.__dict__  # noqa: B018

    def test_copy_and_pickle(self) -> None:
        secret = Secret([PASSWORD])
        for copied in (
            copy.copy(secret),
            copy.deepcopy(secret),
            pickle.loads(pickle.dumps(secret)),
        ):
            assert type(copied) is Secret
            assert copied.reveal() == [PASSWORD]
        assert copy.deepcopy(secret).reveal() is not secret.reveal()


# -- errors ------------------------------------------------------------------------------------


class TestUnknownScheme:
    def test_no_resolvers(self) -> None:
        g = make()
        with pytest.raises(UnknownSchemeError) as excinfo:
            g.resolve("db.password", component="worker")
        err = excinfo.value
        assert err.key == "db.password"
        assert dict(err.cell) == {"env": "production", "component": "worker"}
        assert err.ref == Ref("vault", "secret/db#password")
        assert err.rule == Rule("db.password", {}, Ref("vault", "secret/db#password"))
        assert err.schemes == ()
        assert str(err) == (
            "db.password @ {env: production, component: worker}: no resolver for scheme 'vault' "
            "in vault:secret/db#password (registered: none) (rule {})"
        )

    def test_lists_registered_schemes(self) -> None:
        resolver = RecordingResolver()
        with pytest.raises(UnknownSchemeError) as excinfo:
            make(resolver).resolve("token", component="worker")
        assert excinfo.value.schemes == ("vault",)
        assert "no resolver for scheme 'env' in env:TOKEN (registered: 'vault')" in str(
            excinfo.value
        )
        assert resolver.calls == []

    def test_names_the_rule_source(self, tmp_path: Path) -> None:
        path = tmp_path / "g.yaml"
        path.write_text(
            "dimensions:\n"
            "  env: { values: [prod] }\n"
            "keys:\n"
            "  k:\n"
            "    - when: { env: prod }\n"
            "      value: { ref: 'vault:x' }\n"
        )
        with pytest.raises(UnknownSchemeError) as excinfo:
            Graticule.load(path).resolve("k", env="prod")
        assert excinfo.value.rule.source == SourceLocation(str(path), 5)
        assert str(excinfo.value).endswith(f"(rule {{env: prod}} at {path}:5)")


class TestResolverError:
    def test_wraps_and_chains_the_resolver_exception(self) -> None:
        cause = KeyError(PASSWORD)
        with pytest.raises(ResolverError) as excinfo:
            make(FailingResolver(cause)).resolve("db.password", component="worker")
        err = excinfo.value
        assert err.__cause__ is cause
        assert err.key == "db.password"
        assert dict(err.cell) == {"env": "production", "component": "worker"}
        assert err.ref == Ref("vault", "secret/db#password")
        assert err.rule.when == {}
        assert str(err) == (
            "db.password @ {env: production, component: worker}: "
            "resolving vault:secret/db#password raised KeyError (rule {})"
        )

    def test_names_non_builtin_exception_types(self) -> None:
        with pytest.raises(ResolverError, match=r"raised graticule\.errors\.SchemaError"):
            make(FailingResolver(SchemaError([]))).resolve("db.password", component="worker")

    def test_base_exceptions_pass_through(self) -> None:
        with pytest.raises(KeyboardInterrupt):
            make(FailingResolver(KeyboardInterrupt())).resolve("db.password", component="worker")

    def test_secret_never_in_message_or_graticule_traceback(self) -> None:
        with pytest.raises(ResolverError) as excinfo:
            make(FailingResolver(ValueError(f"bad value {PASSWORD}"))).resolve(
                "db.password", component="worker"
            )
        err = excinfo.value
        assert PASSWORD not in str(err)
        assert PASSWORD not in repr(err)
        # Graticule's part of the traceback, with every frame's locals, shows no value.
        shown = traceback.TracebackException.from_exception(err, capture_locals=True)
        assert PASSWORD not in "".join(shown.format(chain=False))

    def test_resolver_repr_not_in_graticule_traceback(self) -> None:
        class CachingResolver(FailingResolver):
            def __repr__(self) -> str:
                return f"<cache {{'vault:old': {PASSWORD!r}}}>"

        with pytest.raises(ResolverError) as excinfo:
            make(CachingResolver(KeyError("x"))).resolve("db.password", component="worker")
        shown = traceback.TracebackException.from_exception(excinfo.value, capture_locals=True)
        assert PASSWORD not in "".join(shown.format(chain=False))

    def test_cause_type(self) -> None:
        with pytest.raises(ResolverError) as excinfo:
            make(FailingResolver(KeyError("x"))).resolve("db.password", component="worker")
        assert excinfo.value.cause_type == "KeyError"

    def test_resolved_secret_not_in_later_traceback(self) -> None:
        g = make(PlainResolver())
        value = g.resolve("db.password", component="worker")
        try:
            raise RuntimeError(f"failed while using {value}")
        except RuntimeError as exc:
            text = "".join(
                traceback.TracebackException.from_exception(exc, capture_locals=True).format()
            )
        assert PASSWORD not in text


class TestErrorObjects:
    def test_dereference_errors_pickle_and_copy(self) -> None:
        rule = Rule("k", {"a": "a1"}, Ref("vault", "x"), SourceLocation("g.yaml", 3))
        cell = {"a": "a1"}
        errors: list[GraticuleError] = [
            UnknownSchemeError("k", cell, rule, Ref("vault", "x"), ["env"]),
            ResolverError("k", cell, rule, Ref("vault", "x"), "KeyError"),
            DuplicateSchemeError({"vault": ["a.A", "b.B"]}),
        ]
        for error in errors:
            for copied in (pickle.loads(pickle.dumps(error)), copy.deepcopy(error)):
                assert type(copied) is type(error)
                assert str(copied) == str(error)

    def test_duplicate_scheme_error_is_a_value_error(self) -> None:
        assert issubclass(DuplicateSchemeError, ValueError)


# -- registration ------------------------------------------------------------------------------


class Named:
    def __init__(self, scheme: str) -> None:
        self.scheme = scheme

    def resolve(self, ref: Ref, query: Query) -> str:
        return self.scheme


class TestRegistration:
    def test_on_load(self, tmp_path: Path) -> None:
        path = tmp_path / "g.yaml"
        path.write_text(
            "dimensions:\n  env: { values: [prod] }\nkeys:\n  k:\n"
            "    - when: {}\n      value: { ref: 'vault:x' }\n"
        )
        g = Graticule.load(path, resolvers=[Named("vault")])
        assert g.resolve("k", env="prod") == Secret("vault")

    def test_on_constructor(self) -> None:
        g = Graticule(parse_schema(DOC), resolvers=[Named("vault"), Named("env")])
        assert g.resolve("token", env="staging", component="worker") == Secret("env")

    def test_any_iterable(self) -> None:
        g = make(*(Named(s) for s in ("vault", "env")))
        assert g.resolve("token", component="worker") == Secret("env")

    def test_views_share_resolvers(self) -> None:
        resolver = RecordingResolver()
        view = make(resolver).bind(component="worker")
        view.resolve("db.password")
        assert len(resolver.calls) == 1

    def test_duplicate_scheme(self) -> None:
        with pytest.raises(DuplicateSchemeError) as excinfo:
            make(Named("vault"), Named("env"), Named("vault"), Named("env"), Named("aws"))
        err = excinfo.value
        assert dict(err.schemes) == {
            "vault": ("test_resolvers.Named", "test_resolvers.Named"),
            "env": ("test_resolvers.Named", "test_resolvers.Named"),
        }
        assert str(err) == (
            "more than one resolver for the same scheme: "
            "'vault' by test_resolvers.Named, test_resolvers.Named; "
            "'env' by test_resolvers.Named, test_resolvers.Named"
        )

    def test_same_resolver_twice_is_a_duplicate(self) -> None:
        resolver = Named("vault")
        with pytest.raises(DuplicateSchemeError):
            make(resolver, resolver)

    @pytest.mark.parametrize(
        ("resolver", "match"),
        [
            (object(), "has no 'scheme' string"),
            (Named(1), "has no 'scheme' string"),  # type: ignore[arg-type]
            (Named("vault:"), "not a valid scheme"),
            (Named(""), "not a valid scheme"),
            (Named("1x"), "not a valid scheme"),
            (type("NoResolve", (), {"scheme": "vault"})(), "has no 'resolve' method"),
            (
                type("Bad", (Named,), {"sensitive": "yes"})("vault"),
                "has a 'sensitive' of type str, not bool",
            ),
            (
                type("Bad", (Named,), {"validate": 3})("vault"),
                "has a 'validate' that is not callable",
            ),
        ],
    )
    def test_not_a_resolver(self, resolver: Any, match: str) -> None:
        with pytest.raises(TypeError, match=match):
            make(resolver)

    @pytest.mark.parametrize(
        ("resolvers", "kind"),
        [(Named("vault"), "Named"), ("vault", "str"), ({"vault": Named("vault")}, "dict")],
    )
    def test_resolvers_must_be_a_sequence(self, resolvers: Any, kind: str) -> None:
        with pytest.raises(TypeError) as excinfo:
            Graticule.from_dict(DOC, resolvers=resolvers)
        assert str(excinfo.value) == f"resolvers must be a sequence of resolvers, not {kind}"

    def test_none_means_no_resolvers(self) -> None:
        g = Graticule.from_dict(DOC, ambient={"env": "production"}, resolvers=None)
        assert g.resolve("db.user", component="worker") == "app"
        with pytest.raises(UnknownSchemeError):
            g.resolve("db.password", component="worker")

    def test_validate_none_is_accepted(self) -> None:
        resolver = type("NoValidate", (Named,), {"validate": None})("vault")
        assert make(resolver).resolve("db.password", component="worker") == Secret("vault")

    def test_generator_on_load(self, tmp_path: Path) -> None:
        path = tmp_path / "g.yaml"
        path.write_text(
            "dimensions:\n  env: { values: [prod] }\nkeys:\n  k:\n"
            "    - when: {}\n      value: { ref: 'vault:x' }\n"
        )
        g = Graticule.load(path, resolvers=(Named(s) for s in ["vault"]))
        assert g.resolve("k", env="prod") == Secret("vault")

    def test_every_problem_is_reported_at_once(self) -> None:
        with pytest.raises(TypeError) as excinfo:
            make(Named("vault"), Named("vault"), object(), Named("a b"))  # type: ignore[arg-type]
        assert str(excinfo.value) == (
            "invalid resolvers (3 problems):\n"
            "  resolvers[2] (builtins.object) has no 'scheme' string\n"
            "  resolvers[3] (test_resolvers.Named) has scheme 'a b', which is not a valid scheme "
            "(a letter, then letters, digits, '+', '-' or '.'; no ':')\n"
            "  more than one resolver for the same scheme: "
            "'vault' by test_resolvers.Named, test_resolvers.Named"
        )

    def test_messages_never_show_a_resolver_repr(self) -> None:
        @dataclass
        class LeakyRepr:
            token: str
            scheme: str = "vault"
            sensitive: Any = "yes"

            def resolve(self, ref: Ref, query: Query) -> str:
                return ""

        leaky = LeakyRepr(PASSWORD)
        for resolvers in ([leaky], [leaky, LeakyRepr(PASSWORD, sensitive=True)]):
            with pytest.raises(TypeError) as excinfo:
                make(*resolvers)
            assert PASSWORD not in str(excinfo.value)
        with pytest.raises(TypeError) as excinfo:
            Graticule.from_dict(DOC, resolvers=leaky)  # type: ignore[arg-type]
        assert PASSWORD not in str(excinfo.value)

    def test_sensitive_is_read_once(self) -> None:
        resolver = RecordingResolver(sensitive=True)
        g = make(resolver)
        resolver.sensitive = False
        assert isinstance(g.resolve("db.password", component="worker"), Secret)

    def test_sensitive_property_is_read_once(self) -> None:
        class Flaky(PlainResolver):
            reads = 0

            @property
            def sensitive(self) -> bool:
                type(self).reads += 1
                if type(self).reads > 1:
                    raise RuntimeError("read again")
                return True

        g = make(Flaky())
        assert g.resolve("db.password", component="worker") == Secret(PASSWORD)
        assert g.resolve("db.password", component="worker") == Secret(PASSWORD)


class TestEngineCopies:
    def test_pickle_keeps_resolvers(self) -> None:
        g = make(PlainResolver()).bind(component="worker")
        restored = pickle.loads(pickle.dumps(g))
        assert restored.resolve("db.password") == Secret(PASSWORD)
        assert restored.fixed == g.fixed

    def test_copy_is_the_engine(self) -> None:
        g = make(PlainResolver())
        assert copy.copy(g) is g
        assert copy.deepcopy(g) is g
