"""References and resolvers: turning a selected :class:`Ref` into a real value (DESIGN.md §8).

Selection and dereferencing are separate steps. The engine selects a value; if it is a
reference, the resolver registered for its scheme fetches the real value. Graticule ships no
resolvers: they are user code, registered explicitly with ``resolvers=[...]``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from types import MappingProxyType
from typing import Any, Generic, NamedTuple, NoReturn, Protocol, TypeVar

from graticule.errors import DuplicateSchemeError
from graticule.model import SCHEME_PATTERN, Ref

__all__ = ["Query", "Registered", "Resolver", "Secret", "registry"]

# The full cell a value was selected at, passed to Resolver.resolve: every dimension and its
# value, in the schema's dimension order. It is read-only.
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
      to reject it. :meth:`Graticule.check` calls it; :meth:`Graticule.resolve` does not.

    Both are read once, when the engine is built; changing them afterwards has no effect.

    ``resolve`` receives the full query, so a resolver can choose how to authenticate from, say,
    ``component`` and ``env``. Caching and thread safety are the resolver's responsibility. A
    caching resolver should hand out copies of mutable results, and its ``repr`` must not show
    fetched data, since error reporters that capture locals print it.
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
    Two secrets are equal when their values are, and a secret is true when its value is, so
    ``if not secret`` catches an empty one. Equality uses the value's own ``==``, whose running
    time can reveal how much of a guess matched, so do not use it to check untrusted input
    against a credential; use :func:`hmac.compare_digest` on the revealed values instead. A
    secret can be copied and pickled, and pickling stores the value in the clear.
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

    def __bool__(self) -> bool:
        return bool(self._value)

    def __setattr__(self, name: str, value: object) -> NoReturn:
        raise AttributeError("Secret is immutable")

    def __delattr__(self, name: str) -> NoReturn:
        raise AttributeError("Secret is immutable")

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (self._value,))


class Registered(NamedTuple):
    """A registered resolver, its sensitivity and its ``validate`` method (``None`` if it has
    none), all read once when the engine is built."""

    resolver: Resolver
    sensitive: bool
    validate: Callable[[Ref], object] | None = None

    # A resolver's repr may hold credentials; name it by class only.
    def __repr__(self) -> str:
        return f"<Registered {describe(self.resolver)} for {self.resolver.scheme!r}>"


def registry(resolvers: Iterable[Resolver] | None) -> Mapping[str, Registered]:
    """Index resolvers by scheme, checking that each one is a usable resolver.

    ``None`` means no resolvers. Raise :class:`TypeError` listing every problem at once if any
    item is not a usable resolver. Raise :class:`DuplicateSchemeError` if more than one resolver
    claims the same scheme. Messages name resolvers by class, never by ``repr``, which may hold
    credentials.
    """
    if resolvers is None:
        return MappingProxyType({})
    if isinstance(resolvers, str | bytes | Mapping) or not isinstance(resolvers, Iterable):
        raise TypeError(
            f"resolvers must be a sequence of resolvers, not {type(resolvers).__qualname__}"
        )
    by_scheme: dict[str, Registered] = {}
    claims: dict[str, list[str]] = {}
    problems: list[str] = []
    for index, resolver in enumerate(resolvers):
        entry = _register(resolver)
        if isinstance(entry, str):
            problems.append(f"resolvers[{index}] ({describe(resolver)}) {entry}")
            continue
        claims.setdefault(resolver.scheme, []).append(describe(resolver))
        by_scheme.setdefault(resolver.scheme, entry)
    duplicated = {scheme: found for scheme, found in claims.items() if len(found) > 1}
    if problems:
        if duplicated:
            problems.append(str(DuplicateSchemeError(duplicated)))
        count = len(problems)
        header = f"invalid resolvers ({count} problem{'' if count == 1 else 's'})"
        raise TypeError("\n  ".join([header + ":", *problems]))
    if duplicated:
        raise DuplicateSchemeError(duplicated)
    return MappingProxyType(by_scheme)


def describe(resolver: object) -> str:
    """Name a resolver by its class, e.g. ``mypkg.HvacResolver``."""
    cls = type(resolver)
    return f"{cls.__module__}.{cls.__qualname__}"


def _register(resolver: Any) -> Registered | str:
    """Register ``resolver``, reading each attribute once, or say what keeps it from being one."""
    scheme = getattr(resolver, "scheme", None)
    if not isinstance(scheme, str):
        return "has no 'scheme' string"
    if not SCHEME_PATTERN.fullmatch(scheme):
        return (
            f"has scheme {scheme!r}, which is not a valid scheme "
            "(a letter, then letters, digits, '+', '-' or '.'; no ':')"
        )
    if not callable(getattr(resolver, "resolve", None)):
        return f"for scheme {scheme!r} has no 'resolve' method"
    sensitive = getattr(resolver, "sensitive", True)
    if not isinstance(sensitive, bool):
        return (
            f"for scheme {scheme!r} has a 'sensitive' of type "
            f"{type(sensitive).__qualname__}, not bool"
        )
    validate = getattr(resolver, "validate", None)
    if validate is not None and not callable(validate):
        return f"for scheme {scheme!r} has a 'validate' that is not callable"
    return Registered(resolver, sensitive, validate)
