"""Graticule: configuration resolved by coordinates."""

from importlib.metadata import PackageNotFoundError, version

from graticule.ambient import ambient_from_env
from graticule.check import Ambiguity, CheckReport, DeadRule, Gap, InvalidRef, UnknownScheme
from graticule.engine import Graticule
from graticule.errors import (
    AmbientOverrideError,
    AmbiguityError,
    DuplicateSchemeError,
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
from graticule.explain import BeatenRule, Explanation, Outcome, UnmatchedRule
from graticule.model import Dimension, Ref, Rule, Schema, SourceLocation
from graticule.resolvers import Query, Resolver, Secret
from graticule.schema import parse_schema

try:
    __version__ = version("graticule")
except PackageNotFoundError:  # pragma: no cover - only when running from an uninstalled tree
    __version__ = "0.0.0"

__all__ = [
    "AmbientOverrideError",
    "Ambiguity",
    "AmbiguityError",
    "BeatenRule",
    "CheckReport",
    "DeadRule",
    "Dimension",
    "DuplicateSchemeError",
    "Explanation",
    "Gap",
    "Graticule",
    "GraticuleError",
    "IncompleteQueryError",
    "InvalidRef",
    "Outcome",
    "Query",
    "RebindError",
    "Ref",
    "RefError",
    "Resolver",
    "ResolverError",
    "Rule",
    "Schema",
    "SchemaError",
    "SchemaProblem",
    "Secret",
    "SourceLocation",
    "UndefinedError",
    "UnknownDimensionError",
    "UnknownKeyError",
    "UnknownScheme",
    "UnknownSchemeError",
    "UnmatchedRule",
    "__version__",
    "ambient_from_env",
    "parse_schema",
]
