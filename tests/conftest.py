"""Shared test setup."""

from __future__ import annotations

import importlib
import importlib.util
import os
import uuid

import pytest
import sqlalchemy as sa

import llm.env
from db.engine import TEST_DATABASE_URL_ENV, autocommit_engine, check_test_database_url, make_engine


@pytest.fixture(autouse=True)
def no_real_env_file(tmp_path_factory, monkeypatch):
    """No test may read the real `.env`: a key found there could reach a live API."""
    monkeypatch.setattr(llm.env, "ENV_FILE", tmp_path_factory.mktemp("env") / "absent.env")


def _run_migrations(engine) -> None:
    """Apply every migration. Zero migrations exist until database.md B2 adds `db/migrate.py`."""
    if importlib.util.find_spec("db.migrate") is not None:
        importlib.import_module("db.migrate").apply(engine)


@pytest.fixture(scope="session")
def pg_engine():
    """An engine on a throwaway schema `test_<uuid4 hex>` of the TEST_DATABASE_URL database.

    Skips when the variable is unset. Fails, naming the variable and not its value, unless the
    database name ends in `_test`. The vector extension lives in `public`; the search path is the
    test schema, then public. The schema is dropped with CASCADE at the end. Never DATABASE_URL.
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
        conn.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector SCHEMA public"))
        conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
    engine = make_engine(url, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        _run_migrations(engine)
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture
def clean_db(pg_engine):
    """The test schema with every table empty (schema_migrations excepted) before the test."""
    with pg_engine.begin() as conn:
        schema = conn.execute(sa.text("SELECT current_schema()")).scalar_one()
        names = (
            conn.execute(
                sa.text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = :s AND table_type = 'BASE TABLE' "
                    "AND table_name <> 'schema_migrations'"
                ),
                {"s": schema},
            )
            .scalars()
            .all()
        )
        if names:
            listed = ", ".join(f'"{schema}"."{n}"' for n in names)
            conn.execute(sa.text(f"TRUNCATE {listed} RESTART IDENTITY CASCADE"))
    return pg_engine


@pytest.fixture
def autocommit_pg_engine(pg_engine):
    """An autocommit engine on the same test schema as ``pg_engine``.

    Built with the same ``search_path`` connect arg so writes land in the right schema.
    Disposed after each test.
    """
    with pg_engine.connect() as conn:
        schema = conn.execute(sa.text("SELECT current_schema()")).scalar_one()
    url = pg_engine.url.render_as_string(hide_password=False)
    engine = autocommit_engine(url, connect_args={"options": f"-csearch_path={schema},public"})
    yield engine
    engine.dispose()
