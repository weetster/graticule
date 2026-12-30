"""Explaining a lookup: which rules matched, which won, and why the others lost (DESIGN.md §9)."""

from __future__ import annotations

import enum
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from graticule.errors import format_assignment
from graticule.model import Ref, Rule

__all__ = ["BeatenRule", "Explanation", "Outcome", "UnmatchedRule"]

# Width of the label column in Explanation.__str__ ("NO MATCH" is the longest label), and the
# gap between the later columns.
_LABEL_WIDTH = 8
_GAP = "   "


class Outcome(enum.StrEnum):
    """How a lookup ends: one rule wins, several maximal rules tie, or no rule matches."""

    WON = "won"
    AMBIGUOUS = "ambiguous"
    UNDEFINED = "undefined"


@dataclass(frozen=True, slots=True)
class BeatenRule:
    """A rule that matches the cell but is less specific than another matching rule.

    ``by`` lists the maximal rules that dominate it, in document order. When the lookup has a
    winner, that is the winner alone.
    """

    rule: Rule
    by: tuple[Rule, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "by", tuple(self.by))

    __hash__ = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class UnmatchedRule:
    """A rule that does not match the cell.

    ``dimensions`` names every dimension whose condition in the rule's ``when`` differs from the
    cell, in the order the ``when`` lists them.
    """

    rule: Rule
    dimensions: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "dimensions", tuple(self.dimensions))

    __hash__ = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class Explanation:
    """Why a lookup selects what it does, as returned by :meth:`Graticule.explain`.

    ``cell`` is the full query, in the schema's dimension order. ``maximal`` holds the matching
    rules that no other matching rule dominates: the winner alone when ``outcome`` is
    :attr:`Outcome.WON`, every competing rule when it is :attr:`Outcome.AMBIGUOUS`, and nothing
    when it is :attr:`Outcome.UNDEFINED`. ``beaten`` holds the other matching rules and
    ``unmatched`` the rules that do not match. Each group is in document order, so between them
    they hold every rule for the key once. Values are shown as written: a reference is never
    dereferenced. ``str()`` renders the explanation as text (DESIGN.md §9).
    """

    key: str
    cell: Mapping[str, str]
    maximal: tuple[Rule, ...]
    beaten: tuple[BeatenRule, ...]
    unmatched: tuple[UnmatchedRule, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "cell", MappingProxyType(dict(self.cell)))
        object.__setattr__(self, "maximal", tuple(self.maximal))
        object.__setattr__(self, "beaten", tuple(self.beaten))
        object.__setattr__(self, "unmatched", tuple(self.unmatched))

    @property
    def outcome(self) -> Outcome:
        """Whether the lookup has a winner, is ambiguous, or is undefined."""
        if not self.maximal:
            return Outcome.UNDEFINED
        return Outcome.WON if len(self.maximal) == 1 else Outcome.AMBIGUOUS

    @property
    def winner(self) -> Rule | None:
        """The winning rule, or ``None`` if the lookup is ambiguous or undefined."""
        return self.maximal[0] if len(self.maximal) == 1 else None

    def __str__(self) -> str:
        lines = [f"{self.key} @ {format_assignment(self.cell)}"]
        outcome = self.outcome
        if outcome is Outcome.WON:
            lines.append(f"  = {format_value(self.maximal[0].value)}")
        elif outcome is Outcome.AMBIGUOUS:
            lines.append(
                f"  ambiguous: {len(self.maximal)} rules match and none is more specific "
                "than the others"
            )
            lines.append(f"  add a rule for {format_assignment(self._deciding_when())} to decide")
        else:
            lines.append("  undefined: no rule matches")

        rows: list[tuple[str, Rule, str]] = []
        if outcome is Outcome.WON:
            rows.append(("WON", self.maximal[0], ""))
        else:
            # The tied values are shown, since they may be equal (DESIGN.md §5) or not.
            rows.extend(("TIED", rule, f"= {format_value(rule.value)}") for rule in self.maximal)
        for beaten in self.beaten:
            by = (
                "winner"
                if outcome is Outcome.WON
                else " and ".join(format_assignment(rule.when) for rule in beaten.by)
            )
            rows.append(("BEATEN", beaten.rule, f"(less specific than {by})"))
        for unmatched in self.unmatched:
            why = ", ".join(f"{name} is {self.cell[name]}" for name in unmatched.dimensions)
            rows.append(("NO MATCH", unmatched.rule, f"({why})"))
        if rows:
            lines.append("")
            lines.extend(_table(rows))
        return "\n".join(lines)

    def _deciding_when(self) -> dict[str, str]:
        # As in AmbiguityError: the union of the tied `when`s strictly contains each of them.
        constrained = {name for rule in self.maximal for name in rule.when}
        return {name: value for name, value in self.cell.items() if name in constrained}

    # MappingProxyType cannot be pickled, so rebuild from a plain dict.
    def __reduce__(self) -> tuple[Any, ...]:
        return (
            Explanation,
            (self.key, dict(self.cell), self.maximal, self.beaten, self.unmatched),
        )

    __hash__ = None  # type: ignore[assignment]


def _table(rows: Iterable[tuple[str, Rule, str]]) -> list[str]:
    """Lay rows out in aligned columns: label, ``when``, source (if any rule has one), note."""
    cells = [
        (label, format_assignment(rule.when), str(rule.source or ""), note)
        for label, rule, note in rows
    ]
    when_width = max(len(when) for _, when, _, _ in cells)
    source_width = max(len(source) for _, _, source, _ in cells)
    lines = []
    for label, when, source, note in cells:
        columns = [when.ljust(when_width)]
        if source_width:
            columns.append(source.ljust(source_width))
        columns.append(note)
        lines.append(f"  {label.ljust(_LABEL_WIDTH)} {_GAP.join(columns)}".rstrip())
    return lines


def format_value(value: object) -> str:
    """Render a rule's value as written, never dereferenced: a reference as ``ref scheme:path``.

    Strings are double-quoted, and lists, mappings, booleans and ``None`` are written in JSON's
    flow style, as they would be in a configuration file. Anything else is shown by ``repr``.
    """
    if isinstance(value, Ref):
        return f"ref {value}"
    return _format_data(value)


def _format_data(value: object) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if value is None or isinstance(value, bool):
        return json.dumps(value)
    if isinstance(value, list | tuple):
        return "[" + ", ".join(_format_data(item) for item in value) + "]"
    if isinstance(value, Mapping):
        items = (f"{_format_data(k)}: {_format_data(v)}" for k, v in value.items())
        return "{" + ", ".join(items) + "}"
    return repr(value)
