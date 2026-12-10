"""Graticule: configuration resolved by coordinates."""

from importlib.metadata import PackageNotFoundError, version

from graticule.ambient import ambient_from_env
from graticule.engine import Graticule
from graticule.errors import (
    AmbientOverrideError,
    AmbiguityError,
    GraticuleError,
    IncompleteQueryError,
    RebindError,
    RefError,
    ResolverError,
    SchemaError,
    SchemaProblem,
    UndefinedError,
    UnknownDimensionError,
    UnknownKeyError,
    UnknownSchemeError,
)
from graticule.model import Dimension, Ref, Rule, Schema, SourceLocation
from graticule.schema import parse_schema

try:
    __version__ = version("graticule")
except PackageNotFoundError:  # pragma: no cover - only when running from an uninstalled tree
    __version__ = "0.0.0"

__all__ = [
    "AmbientOverrideError",
    "AmbiguityError",
    "Dimension",
    "Graticule",
    "GraticuleError",
    "IncompleteQueryError",
    "RebindError",
    "Ref",
    "RefError",
    "ResolverError",
    "Rule",
    "Schema",
    "SchemaError",
    "SchemaProblem",
    "SourceLocation",
    "UndefinedError",
    "UnknownDimensionError",
    "UnknownKeyError",
    "UnknownSchemeError",
    "__version__",
    "ambient_from_env",
    "parse_schema",
]
