"""Reading a configuration document from a YAML file (DESIGN.md §4).

PyYAML is an optional dependency (the ``graticule[yaml]`` extra). It is imported only when a file
is loaded, so ``import graticule`` works without it.
"""

from __future__ import annotations

import os
from typing import IO, TYPE_CHECKING

from graticule.errors import SchemaError, SchemaProblem
from graticule.model import Schema, SourceLocation
from graticule.schema import parse_schema

if TYPE_CHECKING:
    from graticule._yamlloader import LocatingLoader

__all__ = ["YamlSource", "load_schema"]

#: A path to a YAML file, or an open stream (text or binary) to read it from.
YamlSource = str | os.PathLike[str] | IO[str] | IO[bytes]


def load_schema(source: YamlSource) -> Schema:
    """Read a YAML configuration document and validate it, recording where each rule was written.

    ``source`` is a path or an open stream. Only PyYAML's safe loader is used. Raise
    :class:`SchemaError` if the file is not valid YAML or the document is invalid; every problem
    carries the file and line it was found at. Raise :class:`ImportError` if PyYAML is missing.
    """
    loader_class = _loader_class()
    if isinstance(source, str | os.PathLike):
        with open(source, "rb") as stream:
            return _load(loader_class, stream, os.fspath(source))
    name = getattr(source, "name", None)
    return _load(loader_class, source, name if isinstance(name, str) else "<stream>")


def _loader_class() -> type[LocatingLoader]:
    """Import PyYAML, on every call, so a missing install is always reported clearly."""
    try:
        import yaml  # noqa: F401
    except ImportError as exc:
        raise ImportError(
            "reading YAML configuration needs PyYAML; "
            "install it with: pip install 'graticule[yaml]'"
        ) from exc
    from graticule._yamlloader import LocatingLoader

    return LocatingLoader


def _load(loader_class: type[LocatingLoader], stream: IO[str] | IO[bytes], name: str) -> Schema:
    from yaml import MarkedYAMLError, YAMLError

    loader: LocatingLoader | None = None
    try:
        # Creating the loader already reads and checks the start of the stream, so it can fail.
        loader = loader_class(stream, name)
        data = loader.get_single_data()
        found = loader.problems()
    except MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        source = SourceLocation(name, mark.line + 1) if mark is not None else None
        message = "; ".join(m for m in (exc.context, exc.problem) if m) or str(exc)
        raise SchemaError([SchemaProblem("", f"invalid YAML: {message}", source)]) from None
    except YAMLError as exc:  # e.g. a byte that is not allowed in YAML; it has no line
        raise SchemaError([SchemaProblem("", f"invalid YAML in {name}: {exc}")]) from None
    except RecursionError:
        message = f"invalid YAML in {name}: nested too deeply to read"
        raise SchemaError([SchemaProblem("", message)]) from None
    finally:
        if loader is not None:
            loader.dispose()

    try:
        schema = parse_schema(data, locate=loader.locate)
    except SchemaError as exc:
        raise SchemaError(_in_line_order([*found, *exc.problems])) from None
    if found:
        raise SchemaError(_in_line_order(found))
    return schema


def _in_line_order(problems: list[SchemaProblem]) -> list[SchemaProblem]:
    # Stable, so problems on the same line keep the order they were found in.
    return sorted(problems, key=lambda p: p.source.line if p.source is not None else 0)
