"""Helpers for supplying ambient dimension values (DESIGN.md §6)."""

from __future__ import annotations

import os
from collections.abc import Mapping

from graticule.errors import IncompleteQueryError

__all__ = ["ambient_from_env"]


def ambient_from_env(
    variables: Mapping[str, str], environ: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Read ambient values from environment variables.

    ``variables`` maps each dimension to the variable holding its value, for example
    ``{"env": "APP_ENV", "site": "APP_SITE"}``. ``environ`` defaults to :data:`os.environ`.

    Raise :class:`IncompleteQueryError` naming every variable that is unset or empty. Values are
    not checked against the schema here; building the engine does that.
    """
    if environ is None:
        environ = os.environ
    missing = [f"{var} (for {dim})" for dim, var in variables.items() if not environ.get(var)]
    if missing:
        noun = "variable is" if len(missing) == 1 else "variables are"
        raise IncompleteQueryError(
            f"ambient: environment {noun} unset or empty: {', '.join(missing)}"
        )
    return {dim: environ[var] for dim, var in variables.items()}
