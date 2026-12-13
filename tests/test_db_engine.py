"""db/engine.py: settings, engines, the connection fixture and the package boundary."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import sqlalchemy as sa

from db.engine import (
    DATABASE_URL_ENV,
    autocommit_engine,
    check_test_database_url,
    database_url,
    make_engine,
)

ROOT = Path(__file__).resolve().parent.parent
SECRET = "s3cret-pw-not-for-errors"
CLOSED_PORT_URL = f"postgresql+psycopg://user:{SECRET}@127.0.0.1:1/some_db"


def test_database_url_from_environment(monkeypatch, tmp_path):
    monkeypatch.setenv(DATABASE_URL_ENV, "postgresql+psycopg://u:p@h/d")
    assert database_url(env_file=tmp_path / "absent.env") == "postgresql+psycopg://u:p@h/d"


def test_database_url_falls_back_to_env_file(monkeypatch, tmp_path):
    monkeypatch.delenv(DATABASE_URL_ENV, raising=False)
    env_file = tmp_path / "test.env"
    env_file.write_text(f'DATABASE_URL="postgresql+psycopg://u:{SECRET}@h/d"\n', encoding="utf-8")
    assert database_url(env_file=env_file).endswith("@h/d")


def test_database_url_unset_names_the_variable(monkeypatch, tmp_path):
    monkeypatch.delenv(DATABASE_URL_ENV, raising=False)
    monkeypatch.delenv("OTHER_DB_URL", raising=False)
    with pytest.raises(RuntimeError, match=DATABASE_URL_ENV):
        database_url(env_file=tmp_path / "absent.env")
    with pytest.raises(RuntimeError, match="OTHER_DB_URL"):
        database_url("OTHER_DB_URL", env_file=tmp_path / "absent.env")


def test_engines_are_configured_without_connecting():
    pooled = make_engine(CLOSED_PORT_URL, connect_args={"options": "-csearch_path=x"})
    assert pooled.pool._pre_ping is True
    auto = autocommit_engine(CLOSED_PORT_URL)
    assert auto.get_execution_options() == {} and auto.dialect.name == "postgresql"
    assert auto.pool._pre_ping is True


def test_url_is_not_in_a_failed_connection_error():
    engine = make_engine(CLOSED_PORT_URL, connect_timeout=1)
    with pytest.raises(sa.exc.OperationalError) as caught, engine.connect():
        pass
    text = str(caught.value) + repr(caught.value)
    assert SECRET not in text
    assert CLOSED_PORT_URL not in text


@pytest.mark.db
def test_select_one(pg_engine):
    with pg_engine.connect() as conn:
        assert conn.execute(sa.text("SELECT 1")).scalar_one() == 1
        name = conn.execute(sa.text("SHOW application_name")).scalar_one()
        schema = conn.execute(sa.text("SELECT current_schema()")).scalar_one()
    assert name == "tender-copilot"
    assert re.fullmatch(r"test_[0-9a-f]{32}", schema)


@pytest.mark.db
def test_vector_extension_is_available_in_public(pg_engine):
    with pg_engine.connect() as conn:
        found = conn.execute(
            sa.text(
                "SELECT n.nspname FROM pg_extension e JOIN pg_namespace n "
                "ON n.oid = e.extnamespace WHERE e.extname = 'vector'"
            )
        ).scalar_one()
        assert found == "public"
        assert conn.execute(sa.text("SELECT '[1,2,3]'::vector(3)::text")).scalar_one() == "[1,2,3]"


@pytest.fixture
def scratch_rows(pg_engine):
    with pg_engine.begin() as conn:
        conn.execute(
            sa.text("CREATE TABLE IF NOT EXISTS scratch (id bigserial PRIMARY KEY, v text)")
        )
        conn.execute(sa.text("INSERT INTO scratch (v) VALUES ('a')"))
    yield
    with pg_engine.begin() as conn:
        conn.execute(sa.text("DROP TABLE scratch"))


@pytest.mark.db
def test_clean_db_truncates_tables_of_the_test_schema(scratch_rows, clean_db):
    with clean_db.connect() as conn:
        assert conn.execute(sa.text("SELECT count(*) FROM scratch")).scalar_one() == 0


@pytest.mark.parametrize("name", ["prod", "tender_copilot", "test_x", ""])
def test_database_not_named_test_is_rejected(name):
    url = f"postgresql+psycopg://u:{SECRET}@127.0.0.1:1/{name}"
    with pytest.raises(ValueError) as caught:
        check_test_database_url(url)
    assert "TEST_DATABASE_URL" in str(caught.value)
    assert SECRET not in str(caught.value)
    assert url not in str(caught.value)


def test_database_named_test_is_accepted():
    check_test_database_url("postgresql+psycopg:///tender_copilot_test")


def test_only_db_imports_sqlalchemy_or_psycopg():
    pattern = re.compile(r"^\s*(?:import|from)\s+(sqlalchemy|psycopg|pgvector)\b", re.M)
    offenders = []
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT)
        top = rel.parts[0]
        excluded = {"db", "tests", "scripts", ".venv", "tender_copilot.egg-info"}
        if top in excluded or top.startswith("."):
            continue
        if pattern.search(path.read_text(encoding="utf-8")):
            offenders.append(str(rel))
    assert offenders == []
