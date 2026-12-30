"""Explaining a lookup: which rules matched, which won, and why the others lost (DESIGN.md §9)."""

from __future__ import annotations

import base64
import datetime
import enum
import json
import math
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from graticule.errors import deciding_when, format_assignment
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

    The explanation's own fields cannot be changed, but the rules' values are held as written
    (DESIGN.md §4), so a list or mapping value can be; they are copies, so changing one affects
    no engine. Equality compares rules as :class:`Rule` does, ignoring their source locations.

    Building one directly checks that its parts agree with each other and with ``cell``, and
    raises :class:`ValueError` if they do not; it cannot check that they are every rule a key has.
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
        problems = self._problems()
        if problems:
            raise ValueError("inconsistent Explanation: " + "; ".join(problems))

    def _problems(self) -> list[str]:
        """Every way the parts disagree with each other or with the cell."""
        cell = self.cell
        problems: list[str] = []

        def where(rule: Rule) -> str:
            return f"rule {format_assignment(rule.when)}"

        def matches(rule: Rule) -> bool:
            return all(cell.get(name) == value for name, value in rule.when.items())

        def dominates(a: Rule, b: Rule) -> bool:
            return set(a.when.items()) > set(b.when.items())

        rules = [
            *self.maximal,
            *(b.rule for b in self.beaten),
            *(u.rule for u in self.unmatched),
        ]
        for rule in rules:
            if rule.key != self.key:
                problems.append(f"{where(rule)} is for key {rule.key!r}, not {self.key!r}")
            unknown = [name for name in rule.when if name not in cell]
            if unknown:
                problems.append(f"{where(rule)} names dimensions not in the cell: {unknown}")
        whens = [dict(rule.when) for rule in rules]
        if any(when in whens[:i] for i, when in enumerate(whens)):
            problems.append("a rule appears more than once")
        for rule in self.maximal:
            if not matches(rule):
                problems.append(f"maximal {where(rule)} does not match the cell")
            if any(dominates(other, rule) for other in self.maximal):
                problems.append(f"maximal {where(rule)} is dominated by another maximal rule")
        for beaten in self.beaten:
            if not matches(beaten.rule):
                problems.append(f"beaten {where(beaten.rule)} does not match the cell")
            expected = [top for top in self.maximal if dominates(top, beaten.rule)]
            if not expected or list(beaten.by) != expected:
                problems.append(
                    f"beaten {where(beaten.rule)} must list the maximal rules that dominate it"
                )
        for unmatched in self.unmatched:
            differing = tuple(
                name for name, value in unmatched.rule.when.items() if cell.get(name) != value
            )
            if not differing or unmatched.dimensions != differing:
                problems.append(
                    f"unmatched {where(unmatched.rule)} must list the dimensions that exclude it"
                )
        return problems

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
        rows: list[tuple[str, Rule, str]] = []
        if outcome is Outcome.WON:
            lines.append(f"  = {_format_value(self.maximal[0].value)}")
            rows.append(("WON", self.maximal[0], ""))
        elif outcome is Outcome.AMBIGUOUS:
            lines.append(f"  ambiguous: {len(self.maximal)} rules tie for most specific")
            deciding = deciding_when(self.cell, self.maximal)
            lines.append(f"  add a rule for {format_assignment(deciding)} to decide")
            # The tied values are shown, since they may be equal (DESIGN.md §5) or not.
            rows.extend(("TIED", rule, f"= {_format_value(rule.value)}") for rule in self.maximal)
        else:
            lines.append("  undefined: no rule matches")

        for beaten in self.beaten:
            by = (
                "winner"
                if outcome is Outcome.WON
                else _and(format_assignment(rule.when) for rule in beaten.by)
            )
            rows.append(("BEATEN", beaten.rule, f"(less specific than {by})"))
        for unmatched in self.unmatched:
            why = ", ".join(f"{name} is {self.cell[name]}" for name in unmatched.dimensions)
            rows.append(("NO MATCH", unmatched.rule, f"({why})"))
        if rows:
            lines.append("")
            lines.extend(_table(rows))
        return "\n".join(lines)

    # MappingProxyType cannot be pickled, so rebuild from a plain dict.
    def __reduce__(self) -> tuple[Any, ...]:
        return (
            type(self),
            (self.key, dict(self.cell), self.maximal, self.beaten, self.unmatched),
        )

    __hash__ = None  # type: ignore[assignment]


def _and(items: Iterable[str]) -> str:
    """Join as ``a``, ``a and b``, or ``a, b and c``."""
    words = list(items)
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def _table(rows: Sequence[tuple[str, Rule, str]]) -> list[str]:
    """Lay rows out in aligned columns: label, ``when``, source (if any rule has one), note."""
    cells = [
        (label, format_assignment(rule.when), str(rule.source or ""), note)
        for label, rule, note in rows
    ]
    when_width = max(_width(when) for _, when, _, _ in cells)
    source_width = max(_width(source) for _, _, source, _ in cells)
    lines = []
    for label, when, source, note in cells:
        columns = [_pad(when, when_width)]
        if source_width:
            columns.append(_pad(source, source_width))
        columns.append(note)
        lines.append(f"  {label.ljust(_LABEL_WIDTH)} {_GAP.join(columns)}".rstrip())
    return lines


def _width(text: str) -> int:
    """The number of terminal columns ``text`` takes: wide East Asian characters take two, and
    combining marks none."""
    return sum(
        0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in "WF" else 1
        for char in text
    )


def _pad(text: str, width: int) -> str:
    return text + " " * (width - _width(text))


def _format_value(value: object) -> str:
    """Render a rule's value as written, never dereferenced: a reference as ``ref scheme:path``.

    Values are written in YAML's flow style, as they would be in a configuration file: strings
    double-quoted, ``true``, ``null``, ``.inf``, lists in brackets and mappings in braces. Dates
    and times are in ISO format and bytes as ``!!binary`` base64. Anything else, which only a
    hand-built schema can hold, is shown by ``repr``.
    """
    if isinstance(value, Ref):
        return f"ref {value}"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if value is None or isinstance(value, bool):
        return json.dumps(value)
    if isinstance(value, float):
        if math.isnan(value):
            return ".nan"
        if math.isinf(value):
            return ".inf" if value > 0 else "-.inf"
        return repr(value)
    if isinstance(value, datetime.date | datetime.time):
        return value.isoformat()
    if isinstance(value, bytes):
        return "!!binary " + base64.b64encode(value).decode("ascii")
    if isinstance(value, list | tuple):
        return "[" + ", ".join(_format_value(item) for item in value) + "]"
    if isinstance(value, Mapping):
        items = (f"{_format_value(k)}: {_format_value(v)}" for k, v in value.items())
        return "{" + ", ".join(items) + "}"
    return repr(value)
