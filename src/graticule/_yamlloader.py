"""The PyYAML loader behind :mod:`graticule.loader`. Importing this module imports PyYAML.

Kept apart so that ``import graticule`` never needs PyYAML (DECISIONS.md D19).
"""

from __future__ import annotations

from collections.abc import Hashable, Iterator
from typing import IO, Any

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from graticule.errors import SchemaProblem
from graticule.model import SourceLocation
from graticule.schema import join_location

__all__ = ["LocatingLoader"]

_MAP_TAG = "tag:yaml.org,2002:map"
_SEQ_TAG = "tag:yaml.org,2002:seq"
_OMAP_TAG = "tag:yaml.org,2002:omap"
_PAIRS_TAG = "tag:yaml.org,2002:pairs"
_MERGE_TAG = "tag:yaml.org,2002:merge"
_VALUE_TAG = "tag:yaml.org,2002:value"

# The mapping key, or list index, a node sits under in its parent. A key is its key node.
_Index = Node | int | None


class LocatingLoader(yaml.SafeLoader):
    """PyYAML's safe loader, also recording where every mapping, list and entry was written.

    Two hooks, both on PyYAML's documented extension points (DECISIONS.md D23, D24):

    - While composing, before anything is built or merged, each node's parent is recorded and
      each mapping is checked for repeated keys and for merge keys (``<<``), which are rejected.
    - While constructing, the map, seq, omap and pairs constructors record lines in a side
      table keyed by the identity of each container built: ``id(container)`` and
      ``(id(container), key or index)``. The document is the same plain data
      :func:`yaml.safe_load` returns.

    The side table is sound because every container it names is still alive when it is used:
    the document holds those it returns, and PyYAML's own cache holds any it built and dropped
    until loading ends. Validation only ever asks about containers in the document.
    """

    def __init__(self, stream: IO[str] | IO[bytes], name: str) -> None:
        super().__init__(stream)
        self.name = name
        self.lines: dict[object, int] = {}
        # Where each node was first written: its parent node and its index there.
        self.parents: dict[Node, tuple[Node | None, _Index]] = {}
        # Problems found while composing, as (mapping node, key node, message).
        self.found: list[tuple[MappingNode, Node, str]] = []

    # -- results ---------------------------------------------------------------------------

    def locate(self, container: object, /, *key: object) -> SourceLocation | None:
        """Where ``container``, or its entry ``key``, was written (a :class:`Locator`)."""
        try:
            line = self.lines.get((id(container), *key) if key else id(container))
        except TypeError:  # an unhashable key was never recorded
            return None
        return SourceLocation(self.name, line) if line is not None else None

    def problems(self) -> list[SchemaProblem]:
        """Repeated keys and merge keys found while composing, each with its location."""
        paths: dict[Node, str] = {}
        return [
            SchemaProblem(
                join_location(self.path(mapping, paths), self.key_of(key_node)),
                message,
                SourceLocation(self.name, _line(key_node)),
            )
            for mapping, key_node, message in self.found
        ]

    def path(self, node: Node, paths: dict[Node, str]) -> str:
        """The location of ``node``, as validation spells it, by the path it was defined at.

        Parent links form a tree, so climb to the root (or a node already placed), then spell
        the path back down. Iterative, so deep documents don't exhaust the stack.
        """
        climb: list[Node] = []
        current: Node | None = node
        while current is not None and current not in paths:
            climb.append(current)
            current = self.parents.get(current, (None, None))[0]
        location = paths[current] if current is not None else ""
        for step in reversed(climb):
            index = self.parents.get(step, (None, None))[1]
            if isinstance(index, int):
                location = f"{location}[{index}]"
            elif isinstance(index, Node):
                location = join_location(location, self.key_of(index))
            paths[step] = location
        return location

    def key_of(self, key_node: Node) -> object:
        """A mapping key as validation would see it."""
        if key_node.tag == _VALUE_TAG:
            return "="  # PyYAML turns an unquoted `=` key into this string
        if key_node.tag == _MERGE_TAG:
            return "<<"
        if not isinstance(key_node, ScalarNode):
            return f"<complex key at line {_line(key_node)}>"
        return self.construct_object(key_node)

    # -- composing -------------------------------------------------------------------------

    # types-pyyaml declares `index` as int and `anchor` as a dict; PyYAML passes a key node, an
    # int or None, and a str or None. Hence the ignores on these two overrides.
    def compose_node(self, parent: Node | None, index: _Index) -> Node | None:
        is_alias = self.check_event(yaml.AliasEvent)
        node = super().compose_node(parent, index)  # type: ignore[arg-type]
        if node is not None and not is_alias:  # an alias is located where its anchor is
            self.parents[node] = (parent, index)
        return node

    def compose_mapping_node(self, anchor: str | None) -> MappingNode:  # type: ignore[override]
        node = super().compose_mapping_node(anchor)  # type: ignore[arg-type]
        # Checked here, before PyYAML merges or builds anything, so each mapping is checked
        # exactly once and as written.
        first: dict[Hashable, Node] = {}
        for key_node, _ in node.value:
            if key_node.tag == _MERGE_TAG:
                self.found.append(
                    (
                        node,
                        key_node,
                        "merge keys (<<) are not supported; write the fields out in full",
                    )
                )
                continue
            if not isinstance(key_node, ScalarNode):
                continue  # PyYAML rejects a mapping or list as a key when it builds it
            key = self.key_of(key_node)
            if not isinstance(key, Hashable):
                continue
            if key in first:
                # PyYAML would keep the last one silently, which is "last rule wins".
                written = f"{key_node.value!r}"
                earlier = first[key]
                same = "" if earlier.value == key_node.value else f" ({earlier.value!r})"
                self.found.append(
                    (
                        node,
                        key_node,
                        f"duplicate key {written}: the same key{same} is on line {_line(earlier)}",
                    )
                )
            else:
                first[key] = key_node
        return node

    # -- constructing ----------------------------------------------------------------------

    def construct_located_mapping(self, node: MappingNode) -> Iterator[dict[Any, Any]]:
        # The same shape as SafeConstructor.construct_yaml_map: yield the empty dict first so
        # that recursive aliases resolve to it, then fill it.
        data: dict[Any, Any] = {}
        self.lines[id(data)] = _line(node)
        yield data
        data.update(self.construct_mapping(node))
        for key_node, _ in node.value:
            key = self.construct_object(key_node)
            self.lines[(id(data), key)] = _line(key_node)

    def construct_located_sequence(self, node: SequenceNode) -> Iterator[list[Any]]:
        data: list[Any] = []
        self.record_items(data, node)
        yield data
        data.extend(self.construct_sequence(node))

    def construct_located_pairs(self, node: SequenceNode) -> Iterator[list[Any]]:
        # !!omap and !!pairs build a list of (key, value) tuples, one per item.
        built: Iterator[list[Any]] = (
            self.construct_yaml_omap(node)
            if node.tag == _OMAP_TAG
            else self.construct_yaml_pairs(node)
        )
        data = next(built)
        self.record_items(data, node)
        yield data
        for _ in built:  # finish filling it
            pass

    def record_items(self, data: list[Any], node: Node) -> None:
        self.lines[id(data)] = _line(node)
        if isinstance(node, SequenceNode):
            for i, item in enumerate(node.value):
                self.lines[(id(data), i)] = _line(item)


LocatingLoader.add_constructor(_MAP_TAG, LocatingLoader.construct_located_mapping)
LocatingLoader.add_constructor(_SEQ_TAG, LocatingLoader.construct_located_sequence)
LocatingLoader.add_constructor(_OMAP_TAG, LocatingLoader.construct_located_pairs)
LocatingLoader.add_constructor(_PAIRS_TAG, LocatingLoader.construct_located_pairs)


def _line(node: Node) -> int:
    return int(node.start_mark.line) + 1
