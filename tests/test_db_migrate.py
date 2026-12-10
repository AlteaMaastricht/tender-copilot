"""Tests for db/migrate.py.

Uses a dedicated `migrate_engine` fixture (not `pg_engine`) so that this test module has full
control over which migrations have been applied; the shared `pg_engine` already applies
0001_init.sql before the tests run.

Each test receives a fresh throwaway schema inside the TEST_DATABASE_URL database.
"""

from __future__ import annotations

import os
import uuid

import pytest
import sqlalchemy as sa

from db.engine import TEST_DATABASE_URL_ENV, check_test_database_url, make_engine
from db.migrate import apply, pending

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_migration(tmp_dir, name: str, sql: str) -> None:
    """Write a migration SQL file into *tmp_dir*."""
    (tmp_dir / name).write_text(sql, encoding="utf-8")


def _schema_migrations_rows(engine: sa.engine.Engine) -> list[str]:
    """Return the list of recorded migration names in the order they were applied."""
    with engine.connect() as conn:
        return (
            conn.execute(sa.text("SELECT name FROM schema_migrations ORDER BY applied_at, name"))
            .scalars()
            .all()
        )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrate_engine():
    """An engine on a fresh throwaway schema that has NO migrations applied yet.

    The schema contains only `schema_migrations` (created directly, not via 0001_init.sql)
    so the migration runner has a tracking table to write to.

    The schema is dropped with CASCADE at the end of the module.
    """
    url = os.environ.get(TEST_DATABASE_URL_ENV)
    if not url:
        pytest.skip(f"{TEST_DATABASE_URL_ENV} is not set; database tests need a Postgres")
    try:
        check_test_database_url(url)
    except ValueError as exc:
        pytest.fail(str(exc), pytrace=False)

    schema = f"test_{uuid.uuid4().hex}"
    admin = make_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
        # Create only schema_migrations so the runner can record applied files.
        conn.execute(sa.text(f'SET search_path = "{schema}"'))
        conn.execute(
            sa.text(
                """
                CREATE TABLE schema_migrations (
                    name       text        PRIMARY KEY,
                    sha256     char(64)    NOT NULL,
                    applied_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
        )

    engine = make_engine(url, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture()
def bootstrap_engine():
    """An engine on a fresh throwaway schema with NO schema_migrations table at all.

    Used to verify that apply() bootstraps the tracking table on a truly fresh database.
    The schema is dropped with CASCADE at the end of each test.
    """
    url = os.environ.get(TEST_DATABASE_URL_ENV)
    if not url:
        pytest.skip(f"{TEST_DATABASE_URL_ENV} is not set; database tests need a Postgres")
    try:
        check_test_database_url(url)
    except ValueError as exc:
        pytest.fail(str(exc), pytrace=False)

    schema = f"test_{uuid.uuid4().hex}"
    admin = make_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        # Create a completely empty schema — no schema_migrations table.
        conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))

    engine = make_engine(url, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture()
def clean_migrate_engine(migrate_engine):
    """Clear schema_migrations before each test so tests are independent."""
    with migrate_engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM schema_migrations"))
    yield migrate_engine


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_two_migrations_applied_in_order(clean_migrate_engine, tmp_path, monkeypatch):
    """Both migrations are applied in numeric order on the first run."""
    _create_migration(tmp_path, "0001_first.sql", "CREATE TABLE t1 (id int);")
    _create_migration(tmp_path, "0002_second.sql", "CREATE TABLE t2 (id int);")

    monkeypatch.setattr("db.migrate.MIGRATIONS_DIR", tmp_path)
    names = apply(clean_migrate_engine)

    assert names == ["0001_first.sql", "0002_second.sql"]
    assert _schema_migrations_rows(clean_migrate_engine) == ["0001_first.sql", "0002_second.sql"]


@pytest.mark.db
def test_second_run_applies_nothing(clean_migrate_engine, tmp_path, monkeypatch):
    """Running apply twice does not re-apply already-recorded migrations."""
    _create_migration(tmp_path, "0001_first.sql", "CREATE TABLE t3 (id int);")

    monkeypatch.setattr("db.migrate.MIGRATIONS_DIR", tmp_path)
    apply(clean_migrate_engine)
    names = apply(clean_migrate_engine)  # second run

    assert names == []
    assert _schema_migrations_rows(clean_migrate_engine) == ["0001_first.sql"]


@pytest.mark.db
def test_changed_applied_file_raises_with_name(clean_migrate_engine, tmp_path, monkeypatch):
    """Modifying a migration file after it has been applied raises RuntimeError naming the file."""
    sql_file = tmp_path / "0001_stable.sql"
    sql_file.write_text("CREATE TABLE t4 (id int);", encoding="utf-8")

    monkeypatch.setattr("db.migrate.MIGRATIONS_DIR", tmp_path)
    apply(clean_migrate_engine)

    # Tamper with the file after it has been applied.
    sql_file.write_text("CREATE TABLE t4_modified (id int);", encoding="utf-8")

    with pytest.raises(RuntimeError) as exc_info:
        apply(clean_migrate_engine)

    assert "0001_stable.sql" in str(exc_info.value)


@pytest.mark.db
def test_failing_second_file_leaves_first_applied(clean_migrate_engine, tmp_path, monkeypatch):
    """When the second migration fails, the first remains applied and the second is absent."""
    _create_migration(tmp_path, "0001_good.sql", "CREATE TABLE t5 (id int);")
    _create_migration(tmp_path, "0002_bad.sql", "THIS IS NOT VALID SQL;")

    monkeypatch.setattr("db.migrate.MIGRATIONS_DIR", tmp_path)

    with pytest.raises(sa.exc.ProgrammingError):
        apply(clean_migrate_engine)

    recorded = _schema_migrations_rows(clean_migrate_engine)
    assert recorded == ["0001_good.sql"]
    assert "0002_bad.sql" not in recorded


@pytest.mark.db
def test_badly_named_file_stops_before_anything_runs(clean_migrate_engine, tmp_path, monkeypatch):
    """A filename that does not match NNNN_<name>.sql raises ValueError before any SQL runs."""
    _create_migration(tmp_path, "0001_good.sql", "CREATE TABLE t6 (id int);")
    _create_migration(tmp_path, "bad_name.sql", "CREATE TABLE t7 (id int);")

    monkeypatch.setattr("db.migrate.MIGRATIONS_DIR", tmp_path)

    with pytest.raises(ValueError) as exc_info:
        apply(clean_migrate_engine)

    assert "bad_name.sql" in str(exc_info.value)
    # Nothing should have been applied.
    assert _schema_migrations_rows(clean_migrate_engine) == []


@pytest.mark.db
def test_pending_returns_unapplied_in_order(clean_migrate_engine, tmp_path, monkeypatch):
    """pending() returns only the unapplied files, in numeric order."""
    # Start with only the first migration file so apply() records only that one.
    _create_migration(tmp_path, "0001_a.sql", "CREATE TABLE t8 (id int);")

    monkeypatch.setattr("db.migrate.MIGRATIONS_DIR", tmp_path)
    apply(clean_migrate_engine)

    # Now add the second migration file (simulates a new migration arriving after the first run).
    _create_migration(tmp_path, "0002_b.sql", "CREATE TABLE t9 (id int);")

    with clean_migrate_engine.connect() as conn:
        unapplied = pending(conn)

    assert [p.name for p in unapplied] == ["0002_b.sql"]


@pytest.mark.db
def test_apply_bootstraps_schema_migrations_on_fresh_db(bootstrap_engine, tmp_path, monkeypatch):
    """apply() creates schema_migrations automatically when it does not exist yet.

    This exercises the bootstrap path: a truly fresh database (no schema_migrations table)
    must not raise UndefinedTable; apply() must create the table and record the migration.
    """
    _create_migration(tmp_path, "0001_bootstrap.sql", "CREATE TABLE t_bootstrap (id int);")

    monkeypatch.setattr("db.migrate.MIGRATIONS_DIR", tmp_path)

    # Must not raise even though schema_migrations does not exist yet.
    names = apply(bootstrap_engine)

    assert names == ["0001_bootstrap.sql"]

    # The tracking table was created and the migration was recorded.
    with bootstrap_engine.connect() as conn:
        recorded = conn.execute(sa.text("SELECT name FROM schema_migrations")).scalars().all()
    assert recorded == ["0001_bootstrap.sql"]

    # Running apply() a second time is idempotent: nothing applied again.
    names_second = apply(bootstrap_engine)
    assert names_second == []
