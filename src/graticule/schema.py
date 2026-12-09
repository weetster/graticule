"""Load-time validation: plain Python data to an immutable :class:`Schema` (DESIGN.md §4).

Validation never stops at the first problem. It collects every problem it can find and raises a
single :class:`SchemaError` listing them all.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from graticule.errors import RefError, SchemaError, SchemaProblem
from graticule.model import Dimension, Ref, Rule, Schema, SourceLocation

__all__ = ["Locator", "check_schema", "join_location", "parse_schema", "parse_value"]

_TOP_LEVEL_FIELDS = frozenset({"dimensions", "keys"})
_DIMENSION_FIELDS = frozenset({"values", "ambient"})
_RULE_FIELDS = frozenset({"when", "value"})


#: Maps a location in the document, such as ``keys.db.user[2]``, to where it was written.
Locator = Callable[[str], SourceLocation | None]


def parse_schema(data: object, *, locate: Locator | None = None) -> Schema:
    """Validate a configuration document and return the immutable model.

    ``data`` is plain Python data of the form ``{"dimensions": ..., "keys": ...}``, as produced by
    a YAML or JSON parser. Raise :class:`SchemaError` listing every problem if it is invalid.

    ``locate``, given by file loaders, maps a location such as ``keys.db.user[2]`` to the file
    and line it came from. It sets each rule's ``source`` and each problem's ``source``.
    """
    return _Validator(locate).run(data)


def check_schema(schema: Schema) -> None:
    """Check a :class:`Schema` built directly, rather than by :func:`parse_schema`.

    The model types check their own fields but not how they fit together, so a hand-built schema
    can name an unknown dimension or value in a ``when``, or repeat a ``when``. Raise
    :class:`SchemaError` listing every such problem. A schema from :func:`parse_schema` always
    passes.
    """
    problems: list[SchemaProblem] = []
    dimensions = schema.dimensions
    for name, dimension in dimensions.items():
        location = join_location("dimensions", name)
        if dimension.name != name:
            problems.append(SchemaProblem(location, f"is declared with name {dimension.name!r}"))
        if not dimension.values:
            problems.append(SchemaProblem(f"{location}.values", "must not be empty"))
    for key, rules in schema.keys.items():
        location = join_location("keys", key)
        if not rules:
            problems.append(SchemaProblem(location, "a key must have at least one rule"))
        seen: dict[frozenset[tuple[str, str]], str] = {}
        for i, rule in enumerate(rules):
            rule_location = f"{location}[{i}]"
            if rule.key != key:
                problems.append(SchemaProblem(rule_location, f"rule is for key {rule.key!r}"))
            for name, value in rule.when.items():
                condition_location = join_location(f"{rule_location}.when", name)
                if name not in dimensions:
                    problems.append(
                        SchemaProblem(condition_location, f"unknown dimension {name!r}")
                    )
                elif value not in dimensions[name].values:
                    allowed = ", ".join(dimensions[name].values)
                    problems.append(
                        SchemaProblem(
                            condition_location,
                            f"{value!r} is not a value of dimension {name!r} "
                            f"(expected one of: {allowed})",
                        )
                    )
            identity = frozenset(rule.when.items())
            if identity in seen:
                problems.append(
                    SchemaProblem(
                        f"{rule_location}.when", f"duplicates the when of {seen[identity]}"
                    )
                )
            else:
                seen[identity] = rule_location
    if problems:
        raise SchemaError(problems)


def parse_value(raw: object) -> Any:
    """Interpret a rule's value.

    A mapping whose only key is ``ref`` becomes a :class:`Ref`. A mapping whose only key is
    ``literal`` is unwrapped to its contents, untouched. Anything else is returned as-is.
    Raise :class:`RefError` (a :class:`ValueError`) if a ``ref`` mapping is malformed.
    """
    if isinstance(raw, Mapping):
        if "ref" in raw:
            if len(raw) != 1:
                extra = ", ".join(sorted(repr(k) for k in raw if k != "ref"))
                raise RefError(f"a ref mapping must have no other keys (found {extra})")
            text = raw["ref"]
            if not isinstance(text, str):
                raise RefError(f"ref must be a string, not {_type_name(text)}")
            return Ref.parse(text)
        if len(raw) == 1 and "literal" in raw:
            return raw["literal"]
    return raw


class _Validator:
    def __init__(self, locate: Locator | None = None) -> None:
        self.locate = locate
        self.problems: list[SchemaProblem] = []
        # Dimension names that were declared but are invalid, and whether the `dimensions`
        # section could be read at all. Used so that one bad declaration is reported once,
        # not again by every `when` that mentions it.
        self.broken_dimensions: set[object] = set()
        self.dimensions_readable = True

    def problem(self, location: str, message: str) -> None:
        self.problems.append(SchemaProblem(location, message, self.source(location)))

    def source(self, location: str) -> SourceLocation | None:
        return self.locate(location) if self.locate is not None else None

    def run(self, data: object) -> Schema:
        dimensions: dict[str, Dimension] = {}
        keys: dict[str, tuple[Rule, ...]] = {}

        if not isinstance(data, Mapping):
            self.problem("", f"the document must be a mapping, not {_type_name(data)}")
        else:
            self.check_fields("", data, _TOP_LEVEL_FIELDS)
            if "dimensions" in data:
                dimensions = self.dimensions(data["dimensions"])
            else:
                self.problem("dimensions", "required field is missing")
                self.dimensions_readable = False
            if "keys" in data:
                keys = self.keys(data["keys"], dimensions)
            else:
                self.problem("keys", "required field is missing")

        if self.problems:
            raise SchemaError(self.problems)
        return Schema(dimensions=dimensions, keys=keys)

    def check_fields(self, location: str, data: Mapping[Any, Any], allowed: frozenset[str]) -> None:
        for name in data:
            if name not in allowed:
                expected = ", ".join(sorted(allowed))
                self.problem(
                    join_location(location, name), f"unknown field (expected one of: {expected})"
                )

    # -- dimensions --------------------------------------------------------------------------

    def dimensions(self, raw: object) -> dict[str, Dimension]:
        result: dict[str, Dimension] = {}
        if not isinstance(raw, Mapping):
            self.problem("dimensions", f"must be a mapping, not {_type_name(raw)}")
            self.dimensions_readable = False
            return result
        for name, spec in raw.items():
            location = join_location("dimensions", name)
            if not isinstance(name, str) or not name:
                self.problem(location, "dimension name must be a non-empty string")
                self.broken_dimensions.add(name)
                continue
            dimension = self.dimension(location, name, spec)
            if dimension is None:
                self.broken_dimensions.add(name)
            else:
                result[name] = dimension
        return result

    def dimension(self, location: str, name: str, spec: object) -> Dimension | None:
        if not isinstance(spec, Mapping):
            self.problem(location, f"must be a mapping, not {_type_name(spec)}")
            return None
        self.check_fields(location, spec, _DIMENSION_FIELDS)

        ok = True
        ambient = spec.get("ambient", False)
        if not isinstance(ambient, bool):
            self.problem(f"{location}.ambient", f"must be true or false, not {_type_name(ambient)}")
            ok = False

        values: list[str] = []
        values_location = f"{location}.values"
        raw_values = spec.get("values")
        if "values" not in spec:
            self.problem(values_location, "required field is missing")
            ok = False
        elif not _is_list(raw_values):
            self.problem(values_location, f"must be a list, not {_type_name(raw_values)}")
            ok = False
        elif not raw_values:
            self.problem(values_location, "must not be empty")
            ok = False
        else:
            for i, value in enumerate(raw_values):
                if not isinstance(value, str) or not value:
                    self.problem(f"{values_location}[{i}]", "must be a non-empty string")
                    ok = False
                elif value in values:
                    self.problem(f"{values_location}[{i}]", f"duplicate value {value!r}")
                    ok = False
                else:
                    values.append(value)

        return Dimension(name, tuple(values), ambient) if ok else None

    # -- keys and rules ----------------------------------------------------------------------

    def keys(self, raw: object, dimensions: Mapping[str, Dimension]) -> dict[str, tuple[Rule, ...]]:
        result: dict[str, tuple[Rule, ...]] = {}
        if not isinstance(raw, Mapping):
            self.problem("keys", f"must be a mapping, not {_type_name(raw)}")
            return result
        for key, rules in raw.items():
            location = join_location("keys", key)
            if not isinstance(key, str) or not key:
                self.problem(location, "key name must be a non-empty string")
                continue
            if not _is_list(rules):
                self.problem(location, f"must be a list of rules, not {_type_name(rules)}")
                continue
            if not rules:
                self.problem(location, "a key must have at least one rule")
                continue
            result[key] = self.rules(location, key, rules, dimensions)
        return result

    def rules(
        self,
        location: str,
        key: str,
        raw_rules: Sequence[object],
        dimensions: Mapping[str, Dimension],
    ) -> tuple[Rule, ...]:
        rules: list[Rule] = []
        # Where each distinct `when` was first seen, to report duplicates.
        seen: dict[frozenset[tuple[str, str]], str] = {}
        for i, raw in enumerate(raw_rules):
            rule_location = f"{location}[{i}]"
            if not isinstance(raw, Mapping):
                self.problem(rule_location, f"rule must be a mapping, not {_type_name(raw)}")
                continue
            self.check_fields(rule_location, raw, _RULE_FIELDS)

            when = self.when(f"{rule_location}.when", raw, dimensions)
            value = self.value(f"{rule_location}.value", raw)

            if when is not None:
                identity = frozenset(when.items())
                if identity in seen:
                    self.problem(
                        f"{rule_location}.when",
                        f"duplicates the when of {seen[identity]}",
                    )
                    when = None
                else:
                    seen[identity] = rule_location
            if when is not None and value is not _INVALID:
                rules.append(
                    Rule(key=key, when=when, value=value, source=self.source(rule_location))
                )
        return tuple(rules)

    def when(
        self, location: str, rule: Mapping[Any, Any], dimensions: Mapping[str, Dimension]
    ) -> dict[str, str] | None:
        if "when" not in rule:
            self.problem(location, "required field is missing (use {} for a default rule)")
            return None
        raw = rule["when"]
        if not isinstance(raw, Mapping):
            self.problem(location, f"must be a mapping, not {_type_name(raw)}")
            return None

        result: dict[str, str] = {}
        ok = True
        for name, value in raw.items():
            condition_location = join_location(location, name)
            if not self.dimensions_readable or name in self.broken_dimensions:
                ok = False  # already reported where the dimension is declared
            elif not isinstance(name, str) or name not in dimensions:
                self.problem(condition_location, f"unknown dimension {name!r}")
                ok = False
            elif not isinstance(value, str):
                self.problem(
                    condition_location,
                    f"must be a string, not {_type_name(value)} "
                    "(in YAML, quote values such as yes, no, true, on, or numbers)",
                )
                ok = False
            elif value not in dimensions[name].values:
                allowed = ", ".join(dimensions[name].values)
                self.problem(
                    condition_location,
                    f"{value!r} is not a value of dimension {name!r} (expected one of: {allowed})",
                )
                ok = False
            else:
                result[name] = value
        return result if ok else None

    def value(self, location: str, rule: Mapping[Any, Any]) -> object:
        if "value" not in rule:
            self.problem(location, "required field is missing")
            return _INVALID
        try:
            return parse_value(rule["value"])
        except RefError as exc:
            self.problem(location, str(exc))
            return _INVALID


# Sentinel for a value that failed validation. Distinct from None, which is a valid value.
_INVALID = object()


def _is_list(value: object) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray)


# Names written bare in a location. Anything else (empty, non-string, or containing spaces,
# brackets or quotes) is written in brackets as a Python literal, so "keys.db.user[2]" stays
# readable while "keys['']" and "keys[1]" cannot be confused with other names.
_BARE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*")


def join_location(location: str, name: object) -> str:
    """Append a mapping key to a location, as validation problems write it."""
    if isinstance(name, str) and _BARE_NAME.fullmatch(name):
        return f"{location}.{name}" if location else name
    return f"{location}[{name!r}]"


def _type_name(value: object) -> str:
    return "null" if value is None else type(value).__name__
