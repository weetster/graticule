"""Reading a configuration document from a YAML file (DESIGN.md §4).

PyYAML is an optional dependency (the ``graticule[yaml]`` extra). It is imported only when a file
is loaded, so ``import graticule`` works without it.
"""

from __future__ import annotations

import os
from collections.abc import Hashable
from typing import IO, TYPE_CHECKING

from graticule.errors import SchemaError, SchemaProblem
from graticule.model import Schema, SourceLocation
from graticule.schema import join_location, parse_schema

if TYPE_CHECKING:
    import yaml

__all__ = ["YamlSource", "load_schema"]

#: A path to a YAML file, or an open stream (text or binary) to read it from.
YamlSource = str | os.PathLike[str] | IO[str] | IO[bytes]

_MERGE_TAG = "tag:yaml.org,2002:merge"


def load_schema(source: YamlSource) -> Schema:
    """Read a YAML configuration document and validate it, recording where each rule was written.

    ``source`` is a path or an open stream. Only PyYAML's safe loader is used. Raise
    :class:`SchemaError` if the file is not valid YAML or the document is invalid; every problem
    carries the file and line it was found at. Raise :class:`ImportError` if PyYAML is missing.
    """
    loader_class = _safe_loader()
    if isinstance(source, str | os.PathLike):
        with open(source, "rb") as stream:
            return _load(loader_class, stream, os.fspath(source))
    name = getattr(source, "name", None)
    return _load(loader_class, source, name if isinstance(name, str) else "<stream>")


def _safe_loader() -> type[yaml.SafeLoader]:
    try:
        import yaml
    except ImportError as exc:
        raise ImportError(
            "reading YAML configuration needs PyYAML; "
            "install it with: pip install 'graticule[yaml]'"
        ) from exc
    return yaml.SafeLoader


def _load(loader_class: type[yaml.SafeLoader], stream: IO[str] | IO[bytes], name: str) -> Schema:
    from yaml import MarkedYAMLError, YAMLError

    loader = loader_class(stream)
    try:
        try:
            node = loader.get_single_node()
            locations = _Locations(loader, name)
            if node is not None:
                locations.walk(node, "")
            data = loader.construct_document(node) if node is not None else None
        except MarkedYAMLError as exc:
            mark = exc.problem_mark or exc.context_mark
            source = SourceLocation(name, mark.line + 1) if mark is not None else None
            message = "; ".join(m for m in (exc.context, exc.problem) if m) or str(exc)
            raise SchemaError([SchemaProblem("", f"invalid YAML: {message}", source)]) from None
        except YAMLError as exc:
            raise SchemaError([SchemaProblem("", f"invalid YAML: {exc}", None)]) from None
    finally:
        loader.dispose()

    try:
        schema = parse_schema(data, locate=locations.locate)
    except SchemaError as exc:
        raise SchemaError(_in_line_order([*locations.problems, *exc.problems])) from None
    if locations.problems:
        raise SchemaError(_in_line_order(locations.problems))
    return schema


def _in_line_order(problems: list[SchemaProblem]) -> list[SchemaProblem]:
    # Stable, so problems on the same line keep the order validation found them in.
    return sorted(problems, key=lambda p: p.source.line if p.source is not None else 0)


class _Locations:
    """The line each location in a YAML document was written on, and any duplicate keys.

    Locations are spelled the way validation spells them (``keys.db.user[2].when.env``). A mapping
    entry is placed at the line of its key, and a list item at the line where the item starts.
    """

    def __init__(self, loader: yaml.SafeLoader, name: str) -> None:
        self.loader = loader
        self.name = name
        self.lines: dict[str, int] = {}
        self.problems: list[SchemaProblem] = []

    def walk(self, node: yaml.Node, location: str, active: frozenset[int] = frozenset()) -> None:
        from yaml import MappingNode, SequenceNode

        if location not in self.lines:
            self.lines[location] = node.start_mark.line + 1
        if id(node) in active:  # an alias that contains itself
            return
        active |= {id(node)}
        if isinstance(node, MappingNode):
            seen: set[Hashable] = set()
            for key_node, value_node in node.value:
                if key_node.tag == _MERGE_TAG:
                    continue  # `<<: *anchor`: its keys are located at the anchor
                key = self.loader.construct_object(key_node, deep=True)
                if not isinstance(key, Hashable):
                    continue  # PyYAML reports this when it constructs the document
                entry = join_location(location, key)
                line = key_node.start_mark.line + 1
                if key in seen:
                    # PyYAML silently keeps the last one, which would be "last rule wins".
                    source = SourceLocation(self.name, line)
                    self.problems.append(SchemaProblem(entry, f"duplicate key {key!r}", source))
                    # The document holds the last value, so locate its contents instead.
                    self.forget(entry)
                seen.add(key)
                self.lines[entry] = line
                self.walk(value_node, entry, active)
        elif isinstance(node, SequenceNode):
            for i, item in enumerate(node.value):
                self.walk(item, f"{location}[{i}]", active)

    def forget(self, location: str) -> None:
        """Drop ``location`` and every location inside it."""
        for known in [k for k in self.lines if _within(k, location)]:
            del self.lines[known]

    def locate(self, location: str) -> SourceLocation | None:
        """Return where ``location`` was written, or else its closest enclosing location.

        A missing field, for example, is placed at the mapping it is missing from.
        """
        best: str | None = None
        for known in self.lines:
            if _within(location, known) and (best is None or len(known) > len(best)):
                best = known
        return SourceLocation(self.name, self.lines[best]) if best is not None else None


def _within(location: str, outer: str) -> bool:
    """Whether ``location`` is ``outer`` or lies inside it (``keys.a[0]`` is inside ``keys.a``)."""
    if not outer:
        return True
    return location.startswith(outer) and (
        len(location) == len(outer) or location[len(outer)] in ".["
    )
