"""The YAML loader: Graticule.load and graticule.loader.load_schema (DESIGN.md §4).

PyYAML is in the test dependency group, so these tests always run rather than skip
(DECISIONS.md D21).
"""

import io
import itertools
import pickle
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from graticule import (
    Graticule,
    GraticuleError,
    Ref,
    SchemaError,
    SchemaProblem,
    SourceLocation,
    parse_schema,
)
from graticule.loader import load_schema

FIXTURE = Path(__file__).parent / "fixtures" / "design_example.yaml"

# The DESIGN.md §4 example, as the plain data it describes.
DESIGN_EXAMPLE: dict[str, Any] = {
    "dimensions": {
        "env": {"values": ["staging", "production"], "ambient": True},
        "site": {"values": ["onprem", "cloud"], "ambient": True},
        "connection": {"values": ["pooler", "direct"]},
        "component": {"values": ["worker", "manager", "migrator"]},
    },
    "keys": {
        "db.user": [
            {"when": {}, "value": "app_ro"},
            {"when": {"component": "manager"}, "value": "app_rw"},
            {"when": {"component": "migrator", "env": "production"}, "value": "app_owner"},
            {"when": {"component": "migrator", "env": "staging"}, "value": "app_owner_staging"},
        ],
        "db.host": [
            {"when": {"site": "onprem"}, "value": "db01.corp"},
            {"when": {"site": "cloud"}, "value": "db.cloud.internal"},
            {
                "when": {"site": "cloud", "connection": "pooler"},
                "value": "pgbouncer.cloud.internal",
            },
        ],
        "db.password": [
            {
                "when": {"component": "worker"},
                "value": {"ref": "vault:secret/data/db/app_ro#password"},
            },
            {
                "when": {"component": "manager"},
                "value": {"ref": "vault:secret/data/db/app_rw#password"},
            },
            {
                "when": {"component": "migrator"},
                "value": {"ref": "vault:secret/data/db/owner#password"},
            },
        ],
    },
}


def write(tmp_path: Path, text: str, name: str = "graticule.yaml") -> Path:
    path = tmp_path / name
    path.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")
    return path


def problems(source: Any) -> list[tuple[int | None, str, str]]:
    """(line, location, message) for each problem loading ``source`` reports."""
    with pytest.raises(SchemaError) as info:
        load_schema(source)
    return [
        (p.source.line if p.source is not None else None, p.location, p.message)
        for p in info.value.problems
    ]


def outcome(engine: Graticule, key: str, cell: dict[str, str]) -> object:
    try:
        return engine.resolve(key, **cell)
    except GraticuleError as exc:
        return (type(exc), str(exc))


# -- the design example ------------------------------------------------------------------------


def test_design_example_matches_from_dict() -> None:
    assert load_schema(FIXTURE) == parse_schema(DESIGN_EXAMPLE)

    loaded = Graticule.load(FIXTURE)
    built = Graticule.from_dict(DESIGN_EXAMPLE)
    assert loaded.dimensions == built.dimensions
    assert loaded.keys == built.keys
    names = list(built.dimensions)
    for values in itertools.product(*(d.values for d in built.dimensions.values())):
        cell = dict(zip(names, values, strict=True))
        for key in built.keys:
            assert outcome(loaded, key, cell) == outcome(built, key, cell)


def test_design_example_with_ambient_values() -> None:
    g = Graticule.load(FIXTURE, ambient={"env": "production", "site": "cloud"})
    assert g.resolve("db.host", component="worker", connection="pooler") == (
        "pgbouncer.cloud.internal"
    )
    assert g.resolve("db.password", component="manager", connection="direct") == Ref(
        "vault", "secret/data/db/app_rw#password"
    )


def test_rule_sources_are_the_lines_of_the_fixture() -> None:
    schema = load_schema(FIXTURE)
    lines = {key: [rule.source for rule in rules] for key, rules in schema.keys.items()}
    name = str(FIXTURE)
    assert lines == {
        "db.user": [SourceLocation(name, n) for n in (9, 11, 13, 15)],
        "db.host": [SourceLocation(name, n) for n in (19, 21, 23)],
        "db.password": [SourceLocation(name, n) for n in (27, 29, 31)],
    }
    # Each recorded line really is where that rule starts.
    text = FIXTURE.read_text(encoding="utf-8").splitlines()
    for rules in schema.keys.values():
        for rule in rules:
            assert rule.source is not None
            assert text[rule.source.line - 1].lstrip().startswith("- when:")


def test_ambiguity_error_names_the_lines(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        dimensions:
          a: { values: [x, y] }
          b: { values: [x, y] }
        keys:
          k:
            - when: { a: x }
              value: 1
            - when: { b: x }
              value: 2
        """,
    )
    with pytest.raises(GraticuleError) as info:
        Graticule.load(path).resolve("k", a="x", b="x")
    assert f"{path}:6" in str(info.value)
    assert f"{path}:8" in str(info.value)


# -- sources -----------------------------------------------------------------------------------


def test_load_from_a_string_path_keeps_the_path_as_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path, FIXTURE.read_text(encoding="utf-8"))
    monkeypatch.chdir(tmp_path)
    rule = load_schema("graticule.yaml").keys["db.host"][2]
    assert str(rule.source) == "graticule.yaml:23"


def test_load_from_a_text_stream() -> None:
    stream = io.StringIO(FIXTURE.read_text(encoding="utf-8"))
    schema = load_schema(stream)
    assert schema == parse_schema(DESIGN_EXAMPLE)
    assert schema.keys["db.user"][0].source == SourceLocation("<stream>", 9)


def test_load_from_an_open_file_uses_its_name() -> None:
    with open(FIXTURE, encoding="utf-8") as stream:
        schema = load_schema(stream)
    assert schema.keys["db.user"][1].source == SourceLocation(str(FIXTURE), 11)


def test_load_from_a_binary_stream() -> None:
    schema = load_schema(io.BytesIO(FIXTURE.read_bytes()))
    assert schema == parse_schema(DESIGN_EXAMPLE)


def test_missing_file_raises_os_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        Graticule.load(tmp_path / "nope.yaml")


def test_loaded_engine_pickles_with_sources() -> None:
    g = Graticule.load(FIXTURE)
    copy = pickle.loads(pickle.dumps(g))
    cell = {"env": "staging", "site": "cloud", "connection": "direct", "component": "worker"}
    assert copy.resolve("db.user", **cell) == "app_ro"
    assert copy.keys == g.keys


# -- validation problems point at lines ----------------------------------------------------------


def test_validation_problems_carry_lines(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        dimensions:
          env: { values: [staging, production], ambient: true }
          component:
            values: [worker, worker]
        keys:
          db.user:
            - when: {}
              value: app_ro
            - when: { env: prod }
              value: x
            - when: { env: staging }
              valeu: y
            - when: {}
              value: z
          db.port: []
        """,
    )
    assert problems(path) == [
        (4, "dimensions.component.values[1]", "duplicate value 'worker'"),
        (9, "keys.db.user[1].when.env", "'prod' is not a value of dimension 'env' "
            "(expected one of: staging, production)"),
        (11, "keys.db.user[2].value", "required field is missing"),
        (12, "keys.db.user[2].valeu", "unknown field (expected one of: value, when)"),
        (13, "keys.db.user[3].when", "duplicates the when of keys.db.user[0]"),
        (15, "keys.db.port", "a key must have at least one rule"),
    ]  # fmt: skip


def test_problem_str_includes_file_and_line(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        dimensions: {}
        keys:
          k:
            - when: { nope: x }
              value: 1
        """,
    )
    with pytest.raises(SchemaError) as info:
        load_schema(path)
    (problem,) = info.value.problems
    assert problem == SchemaProblem(
        "keys.k[0].when.nope", "unknown dimension 'nope'", SourceLocation(str(path), 4)
    )
    assert f"{path}:4: keys.k[0].when.nope: unknown dimension 'nope'" in str(info.value)


def test_missing_top_level_field_points_at_the_document(tmp_path: Path) -> None:
    path = write(tmp_path, "# header\ndimensions: {}\n")
    assert problems(path) == [(2, "keys", "required field is missing")]


def test_unquoted_boolean_in_when_is_reported_at_its_line(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        dimensions:
          flag: { values: ["yes", "no"] }
        keys:
          k:
            - when: { flag: yes }
              value: 1
        """,
    )
    ((line, location, message),) = problems(path)
    assert (line, location) == (5, "keys.k[0].when.flag")
    assert "quote" in message


def test_empty_file(tmp_path: Path) -> None:
    path = write(tmp_path, "")
    assert problems(path) == [(None, "", "the document must be a mapping, not null")]


# -- YAML-level problems -----------------------------------------------------------------------


def test_duplicate_keys_are_errors_not_last_wins(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        dimensions:
          env: { values: [a, b] }
        keys:
          db.host:
            - when: {}
              value: one
          db.host:
            - when: {}
              value: two
              value: three
        """,
    )
    assert problems(path) == [
        (7, "keys.db.host", "duplicate key 'db.host'"),
        (10, "keys.db.host[0].value", "duplicate key 'value'"),
    ]


def test_duplicate_keys_are_reported_with_validation_problems(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        dimensions:
          env: { values: [a, b] }
          env: { values: [a, b] }
        keys:
          k:
            - when: { env: c }
              value: 1
        """,
    )
    assert [(line, location) for line, location, _ in problems(path)] == [
        (3, "dimensions.env"),
        (6, "keys.k[0].when.env"),
    ]


def test_merge_keys_are_not_duplicates(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        dimensions:
          env: { values: [a, b] }
        base: &base { when: {}, value: 1 }
        keys:
          k:
            - <<: *base
              value: 2
        """,
    )
    # The merge itself is fine; only the stray top-level `base` is an error.
    assert problems(path) == [(3, "base", "unknown field (expected one of: dimensions, keys)")]


def test_merged_rule_loads(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        dimensions:
          env: { values: [a, b] }
        keys:
          k: &rules
            - when: {}
              value: 1
          j: *rules
        """,
    )
    schema = load_schema(path)
    assert schema.keys["j"][0].value == 1
    assert schema.keys["j"][0].source == SourceLocation(str(path), 5)


def test_syntax_error_is_a_schema_error_with_a_line(tmp_path: Path) -> None:
    path = write(tmp_path, "dimensions: {}\nkeys:\n  k: [\n")
    ((line, location, message),) = problems(path)
    assert line == 4
    assert location == ""
    assert message.startswith("invalid YAML: ")


def test_several_documents_are_an_error(tmp_path: Path) -> None:
    path = write(tmp_path, "dimensions: {}\nkeys: {}\n---\ndimensions: {}\nkeys: {}\n")
    ((line, _, message),) = problems(path)
    assert line == 3
    assert "single document" in message


def test_only_the_safe_loader_is_used(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        dimensions: {}
        keys:
          k:
            - when: {}
              value: !!python/object/apply:os.system ["echo pwned"]
        """,
    )
    ((line, _, message),) = problems(path)
    assert line == 5
    assert "python/object/apply" in message


def test_recursive_alias_does_not_hang(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        dimensions: {}
        keys:
          k:
            - when: {}
              value: &loop [*loop]
        """,
    )
    value = load_schema(path).keys["k"][0].value
    assert value[0] is value


# -- without PyYAML ----------------------------------------------------------------------------


def test_load_without_pyyaml_says_how_to_install_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "yaml", None)  # makes `import yaml` raise ImportError
    with pytest.raises(ImportError, match=r"pip install 'graticule\[yaml\]'"):
        Graticule.load(FIXTURE)


def test_import_graticule_does_not_need_pyyaml() -> None:
    code = (
        "import sys; sys.modules['yaml'] = None\n"
        "import graticule\n"
        "doc = {'dimensions': {}, 'keys': {'k': [{'when': {}, 'value': 1}]}}\n"
        "assert graticule.Graticule.from_dict(doc).resolve('k') == 1\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
