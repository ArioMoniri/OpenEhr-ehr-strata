"""The migration files themselves (issue 20): numbered, plain SQL, packaged.

These checks need no database. What the files do when they run is tested in
``tests/integration/test_index_schema.py``.
"""

from __future__ import annotations

import hashlib
import re
from importlib import resources
from pathlib import Path
from typing import get_args

import pytest

from ehr_strata.contracts import EdgeType
from ehr_strata.index import migrations

FILE_NAME = re.compile(r"^(?P<version>[0-9]{4})_(?P<name>[a-z0-9_]+)\.sql$")


def _sql_files() -> dict[str, str]:
    package = resources.files("ehr_strata.index.migrations")
    return {
        entry.name: entry.read_text(encoding="utf-8")
        for entry in package.iterdir()
        if entry.name.endswith(".sql")
    }


def test_migrations_are_numbered_from_one_without_gaps() -> None:
    loaded = migrations.load_migrations()
    assert loaded, "there is no migration"
    assert [m.version for m in loaded] == list(range(1, len(loaded) + 1))


def test_every_numbered_file_is_loaded_and_nothing_else() -> None:
    numbered = {name: sql for name, sql in _sql_files().items() if FILE_NAME.match(name)}
    loaded = migrations.load_migrations()
    assert {f"{m.version:04d}_{m.name}.sql" for m in loaded} == set(numbered)
    for migration in loaded:
        sql = numbered[f"{migration.version:04d}_{migration.name}.sql"]
        assert migration.sql == sql
        assert migration.checksum == hashlib.sha256(sql.encode("utf-8")).hexdigest()


def test_the_other_sql_files_are_the_three_the_runner_names() -> None:
    others = {name for name in _sql_files() if not FILE_NAME.match(name)}
    assert others == {"check_roles.sql", "drop_all.sql", "schema_migrations.sql"}


def test_migrations_are_read_as_package_resources() -> None:
    # importlib.resources, not a path relative to the repository: the files
    # must be found in an installed wheel.
    package = resources.files("ehr_strata.index.migrations")
    assert package.joinpath("0001_tiers.sql").is_file()
    assert package.joinpath("drop_all.sql").is_file()


def test_sql_files_carry_no_python_placeholders() -> None:
    # Plain SQL: parameters reach a migration as settings, never by string
    # substitution in Python.
    for name, sql in _sql_files().items():
        assert not re.search(r"\{[a-z_]+\}|%\([a-z_]+\)s|\$\{", sql), name


def test_magnitude_is_double_precision_with_a_units_column() -> None:
    sql = _sql_files()["0001_tiers.sql"]
    assert re.search(r"magnitude\s+double precision\s+NOT NULL", sql)
    assert re.search(r"units\s+text\s+NOT NULL", sql)


def test_edge_types_in_sql_are_the_contract_values() -> None:
    sql = _sql_files()["0001_tiers.sql"]
    lists = re.findall(r"edge_type\s+text\s+NOT NULL\s+CHECK\s*\(edge_type IN \(([^)]*)\)\)", sql)
    assert lists, "no CHECK on edge_type"
    for values in lists:
        assert re.findall(r"'([a-z_]+)'", values) == list(get_args(EdgeType))


def test_role_and_schema_names_are_the_ones_in_the_spec() -> None:
    assert migrations.TIER_SCHEMAS == ("tier0", "tier1", "tier2")
    assert (migrations.ROLE_WRITER, migrations.ROLE_READER, migrations.ROLE_READER_T2) == (
        "strata_writer",
        "strata_reader",
        "strata_reader_t2",
    )


@pytest.mark.parametrize("dim", [0, -1, 4001, True, 2.0, "256"])
def test_embedding_type_refuses_dimensions_hnsw_cannot_index(dim: object) -> None:
    with pytest.raises(ValueError, match="dim"):
        migrations.embedding_type(dim)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("dim", "expected"), [(1, "vector"), (2000, "vector"), (2001, "halfvec"), (4000, "halfvec")]
)
def test_embedding_type_follows_the_hnsw_limits(dim: int, expected: str) -> None:
    assert migrations.embedding_type(dim) == expected


def test_sql_files_are_checked_out_with_unix_line_ends(repo_root: Path) -> None:
    # The checksum of an applied migration is compared with its file, so a
    # checkout that rewrites line ends would make every migration look edited.
    attributes = (repo_root / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "*.sql text eol=lf" in attributes
    for name, sql in _sql_files().items():
        assert "\r" not in sql, name


@pytest.mark.parametrize("fts_config", ["", " english", "English", "english;", "a b", 7, None])
def test_fts_config_must_be_a_plain_name(fts_config: object) -> None:
    with pytest.raises(ValueError, match="fts_config"):
        migrations.check_fts_config(fts_config)  # type: ignore[arg-type]


@pytest.mark.parametrize("fts_config", ["english", "simple", "pg_catalog_x"])
def test_fts_config_accepts_a_configuration_name(fts_config: str) -> None:
    assert migrations.check_fts_config(fts_config) == fts_config
