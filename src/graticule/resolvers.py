"""References and resolvers: turning a selected :class:`Ref` into a real value (DESIGN.md §8).

Selection and dereferencing are separate steps. The engine selects a value; if it is a
reference, the resolver registered for its scheme fetches the real value. Graticule ships no
resolvers: they are user code, registered explicitly with ``resolvers=[...]``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Any, Generic, NoReturn, Protocol, TypeVar

from graticule.errors import DuplicateSchemeError
from graticule.model import SCHEME_PATTERN, Ref

__all__ = ["Query", "Resolver", "Secret", "is_sensitive", "registry"]

#: The full cell a value was selected at, passed to :meth:`Resolver.resolve`: every dimension
#: and its value, in the schema's dimension order. It is read-only.
Query = Mapping[str, str]

T = TypeVar("T")

_MASK = "**********"


class Resolver(Protocol):
    """Turns a :class:`Ref` into a real value. Register one per scheme with ``resolvers=[...]``.

    A resolver needs ``scheme`` and ``resolve``. Two members are optional, so they are not part
    of this protocol's type, and Graticule reads them only if they are there:

    - ``sensitive: bool``, default ``True``. The results of a sensitive resolver are wrapped in
      :class:`Secret`, so they are masked when printed.
    - ``validate(ref) -> None``, which checks a reference statically, with no I/O, and raises
      to reject it. ``check()`` calls it; :meth:`Graticule.resolve` does not.

    ``resolve`` receives the full query, so a resolver can choose how to authenticate from, say,
    ``component`` and ``env``. Caching and thread safety are the resolver's responsibility.
    """

    @property
    def scheme(self) -> str:
        """The reference scheme this resolver handles, e.g. ``"vault"``."""
        ...

    def resolve(self, ref: Ref, query: Query, /) -> Any:
        """Fetch the value ``ref`` names. Any exception becomes a :class:`ResolverError`."""
        ...


class Secret(Generic[T]):
    """A value from a sensitive resolver, masked when printed.

    ``repr()``, ``str()`` and formatting show ``**********``; :meth:`reveal` returns the value.
    Two secrets are equal when their values are. A secret can be copied and pickled, and
    pickling stores the value in the clear.
    """

    __slots__ = ("_value",)

    _value: T

    def __init__(self, value: T) -> None:
        object.__setattr__(self, "_value", value)

    def reveal(self) -> T:
        """Return the underlying value."""
        return self._value

    def __repr__(self) -> str:
        return f"Secret({_MASK!r})"

    def __str__(self) -> str:
        return _MASK

    def __format__(self, format_spec: str) -> str:
        return format(_MASK, format_spec)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Secret):
            return NotImplemented
        return bool(self._value == other._value)

    def __hash__(self) -> int:
        return hash((Secret, self._value))

    def __setattr__(self, name: str, value: object) -> NoReturn:
        raise AttributeError("Secret is immutable")

    def __delattr__(self, name: str) -> NoReturn:
        raise AttributeError("Secret is immutable")

    def __reduce__(self) -> tuple[Any, ...]:
        return (Secret, (self._value,))


def is_sensitive(resolver: Resolver) -> bool:
    """Whether results from ``resolver`` are wrapped in :class:`Secret` (default True)."""
    sensitive: bool = getattr(resolver, "sensitive", True)
    return sensitive


def registry(resolvers: Iterable[Resolver]) -> Mapping[str, Resolver]:
    """Index resolvers by scheme, checking that each one is a usable resolver.

    Raise :class:`TypeError` for an object that is not a resolver (no valid ``scheme``, no
    callable ``resolve``, a ``sensitive`` that is not a bool, or a ``validate`` that is not
    callable), and :class:`DuplicateSchemeError` naming every scheme claimed more than once.
    """
    if isinstance(resolvers, str | bytes | Mapping) or not isinstance(resolvers, Iterable):
        raise TypeError(f"resolvers must be a sequence of resolvers, not {resolvers!r}")
    by_scheme: dict[str, Resolver] = {}
    claims: dict[str, list[Resolver]] = {}
    for resolver in resolvers:
        _check_resolver(resolver)
        claims.setdefault(resolver.scheme, []).append(resolver)
        by_scheme.setdefault(resolver.scheme, resolver)
    duplicated = {scheme: found for scheme, found in claims.items() if len(found) > 1}
    if duplicated:
        raise DuplicateSchemeError(
            {scheme: tuple(map(_describe, found)) for scheme, found in duplicated.items()}
        )
    return MappingProxyType(by_scheme)


def _check_resolver(resolver: object) -> None:
    scheme = getattr(resolver, "scheme", None)
    if not isinstance(scheme, str):
        raise TypeError(f"resolver {resolver!r} has no 'scheme' string")
    if not SCHEME_PATTERN.fullmatch(scheme):
        raise TypeError(
            f"resolver {resolver!r} has scheme {scheme!r}, which is not a valid scheme "
            "(a letter, then letters, digits, '+', '-' or '.'; no ':')"
        )
    if not callable(getattr(resolver, "resolve", None)):
        raise TypeError(f"resolver {resolver!r} for scheme {scheme!r} has no 'resolve' method")
    sensitive = getattr(resolver, "sensitive", True)
    if not isinstance(sensitive, bool):
        raise TypeError(
            f"resolver {resolver!r} for scheme {scheme!r} has 'sensitive' {sensitive!r}, "
            "which is not a bool"
        )
    validate = getattr(resolver, "validate", None)
    if validate is not None and not callable(validate):
        raise TypeError(
            f"resolver {resolver!r} for scheme {scheme!r} has a 'validate' that is not callable"
        )


def _describe(resolver: object) -> str:
    cls = type(resolver)
    return f"{cls.__module__}.{cls.__qualname__}"
