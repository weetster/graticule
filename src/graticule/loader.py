"""Reading a configuration document from a YAML file (DESIGN.md §4).

PyYAML is an optional dependency (the ``graticule[yaml]`` extra). It is imported only when a file
is loaded, so ``import graticule`` works without it.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Hashable, Iterator
from typing import IO, TYPE_CHECKING, Any

from graticule.errors import SchemaError, SchemaProblem
from graticule.model import Schema, SourceLocation
from graticule.schema import join_location, parse_schema

if TYPE_CHECKING:
    import yaml

__all__ = ["YamlSource", "load_schema"]

#: A path to a YAML file, or an open stream (text or binary) to read it from.
YamlSource = str | os.PathLike[str] | IO[str] | IO[bytes]

_MAP_TAG = "tag:yaml.org,2002:map"
_SEQ_TAG = "tag:yaml.org,2002:seq"
_MERGE_TAG = "tag:yaml.org,2002:merge"
_VALUE_TAG = "tag:yaml.org,2002:value"


def load_schema(source: YamlSource) -> Schema:
    """Read a YAML configuration document and validate it, recording where each rule was written.

    ``source`` is a path or an open stream. Only PyYAML's safe loader is used. Raise
    :class:`SchemaError` if the file is not valid YAML or the document is invalid; every problem
    carries the file and line it was found at. Raise :class:`ImportError` if PyYAML is missing.
    """
    loader_class = _locating_loader()
    if isinstance(source, str | os.PathLike):
        with open(source, "rb") as stream:
            return _load(loader_class, stream, os.fspath(source))
    name = getattr(source, "name", None)
    return _load(loader_class, source, name if isinstance(name, str) else "<stream>")


def _load(loader_class: type[_Loader], stream: IO[str] | IO[bytes], name: str) -> Schema:
    from yaml import MarkedYAMLError, YAMLError

    loader: _Loader | None = None
    try:
        # Creating the loader already reads and checks the start of the stream, so it can fail.
        loader = loader_class(stream, name)
        data = loader.get_single_data()
    except MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        source = SourceLocation(name, mark.line + 1) if mark is not None else None
        message = "; ".join(m for m in (exc.context, exc.problem) if m) or str(exc)
        raise SchemaError([SchemaProblem("", f"invalid YAML: {message}", source)]) from None
    except YAMLError as exc:  # e.g. a byte that is not allowed in YAML; it has no line
        raise SchemaError([SchemaProblem("", f"invalid YAML in {name}: {exc}")]) from None
    finally:
        if loader is not None:
            loader.dispose()

    duplicates = [
        SchemaProblem(
            join_location(path, key), f"duplicate key {key!r}", SourceLocation(name, line)
        )
        for path, key, line in loader.duplicates(data)
    ]
    try:
        schema = parse_schema(data, locate=loader.locate)
    except SchemaError as exc:
        raise SchemaError(_in_line_order([*duplicates, *exc.problems])) from None
    if duplicates:
        raise SchemaError(_in_line_order(duplicates))
    return schema


def _in_line_order(problems: list[SchemaProblem]) -> list[SchemaProblem]:
    # Stable, so problems on the same line keep the order they were found in.
    return sorted(problems, key=lambda p: p.source.line if p.source is not None else 0)


if TYPE_CHECKING:

    class _Loader(yaml.SafeLoader):
        def __init__(self, stream: IO[str] | IO[bytes], name: str) -> None: ...
        def locate(self, container: object, /, *key: object) -> SourceLocation | None: ...
        def duplicates(self, root: object) -> list[tuple[str, Hashable, int]]: ...


def _locating_loader() -> type[_Loader]:
    """Import PyYAML, which happens only when a file is loaded, and return the loader class."""
    try:
        import yaml
    except ImportError as exc:
        raise ImportError(
            "reading YAML configuration needs PyYAML; "
            "install it with: pip install 'graticule[yaml]'"
        ) from exc
    return _build_loader(yaml.SafeLoader)


@functools.cache
def _build_loader(safe_loader: type[yaml.SafeLoader]) -> type[_Loader]:
    class LocatingLoader(safe_loader):  # type: ignore[valid-type,misc]
        """PyYAML's safe loader, also recording the line of every mapping, list and entry.

        Lines are kept in a side table keyed by the identity of each mapping and list built,
        so the document is the same plain data ``yaml.safe_load`` returns (DECISIONS.md D23).
        The loaded document must stay alive while the table is used, so that no id is reused.
        """

        def __init__(self, stream: IO[str] | IO[bytes], name: str) -> None:
            super().__init__(stream)
            self.name = name
            # id(container) -> its first line; (id(container), key or index) -> the entry's line.
            self.lines: dict[object, int] = {}
            # Repeated keys, as (the mapping, the key, its line), each mapping node once.
            self.repeated: list[tuple[object, Hashable, int]] = []

        def locate(self, container: object, /, *key: object) -> SourceLocation | None:
            try:
                line = self.lines.get((id(container), *key) if key else id(container))
            except TypeError:  # an unhashable key was never recorded
                return None
            return SourceLocation(self.name, line) if line is not None else None

        def duplicates(self, root: object) -> list[tuple[str, Hashable, int]]:
            """Each repeated key, with the location of its mapping in the document."""
            if not self.repeated:
                return []
            paths = _paths(root)
            return [
                (paths.get(id(mapping), "?"), key, line) for mapping, key, line in self.repeated
            ]

        def construct_located_mapping(self, node: yaml.MappingNode) -> Iterator[dict[Any, Any]]:
            # The same shape as SafeConstructor.construct_yaml_map: yield the empty dict first so
            # that recursive aliases resolve to it, then fill it.
            data: dict[Any, Any] = {}
            self.lines[id(data)] = node.start_mark.line + 1
            yield data
            self.find_repeated(node, data)
            data.update(self.construct_mapping(node))
            # construct_mapping has merged any `<<` keys into node.value, ahead of the mapping's
            # own keys, so the last line recorded for a key is the one whose value was kept.
            for key_node, _ in node.value:
                key = self.construct_object(key_node)
                self.lines[(id(data), key)] = key_node.start_mark.line + 1

        def construct_located_sequence(self, node: yaml.SequenceNode) -> Iterator[list[Any]]:
            data: list[Any] = []
            self.lines[id(data)] = node.start_mark.line + 1
            for i, item in enumerate(node.value):
                self.lines[(id(data), i)] = item.start_mark.line + 1
            yield data
            data.extend(self.construct_sequence(node))

        def find_repeated(self, node: yaml.MappingNode, data: object) -> None:
            # PyYAML keeps the last of two equal keys silently, which would be "last rule wins".
            # Checked before merging, since a mapping's own keys may override merged ones.
            seen: set[Hashable] = set()
            for key_node, _ in node.value:
                if key_node.tag == _MERGE_TAG:
                    continue
                key = "=" if key_node.tag == _VALUE_TAG else self.construct_object(key_node)
                if not isinstance(key, Hashable):
                    continue  # construct_mapping reports this
                if key in seen:
                    self.repeated.append((data, key, key_node.start_mark.line + 1))
                seen.add(key)

    LocatingLoader.add_constructor(_MAP_TAG, LocatingLoader.construct_located_mapping)
    LocatingLoader.add_constructor(_SEQ_TAG, LocatingLoader.construct_located_sequence)
    return LocatingLoader


def _paths(root: object) -> dict[int, str]:
    """The location of every mapping and list in a document, as validation spells it.

    A container reached by several paths (through an alias) gets the first one, breadth-first.
    """
    paths: dict[int, str] = {}
    queue: list[tuple[object, str]] = [(root, "")]
    for container, path in queue:
        if id(container) in paths:
            continue
        if isinstance(container, dict):
            paths[id(container)] = path
            queue.extend((v, join_location(path, k)) for k, v in container.items())
        elif isinstance(container, list):
            paths[id(container)] = path
            queue.extend((v, f"{path}[{i}]") for i, v in enumerate(container))
    return paths
