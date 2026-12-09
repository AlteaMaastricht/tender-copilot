"""Database settings and engines.

The URL is read like a provider key (`llm.env.read_key`): the process environment first, then the
repository's `.env`, only for the requested variable. It holds a password, so it is never printed,
logged or put in an error message.
"""

from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa

from llm.env import read_key

DATABASE_URL_ENV = "DATABASE_URL"  # postgresql+psycopg://user:pass@host:5432/db
TEST_DATABASE_URL_ENV = "TEST_DATABASE_URL"
APPLICATION_NAME = "tender-copilot"


def database_url(env: str = DATABASE_URL_ENV, env_file: Path | None = None) -> str:
    """The URL held by the variable `env`. The error names the variable, never a value."""
    value = read_key(env, env_file)
    if not value:
        raise RuntimeError(f"{env} is not set (process environment or .env)")
    return value


def _connect_args(connect_timeout: int | None, extra: object = None) -> dict[str, object]:
    args: dict[str, object] = {"application_name": APPLICATION_NAME}
    if connect_timeout is not None:
        args["connect_timeout"] = connect_timeout
    if isinstance(extra, dict):
        args.update(extra)
    return args


def make_engine(
    url: str, *, connect_timeout: int | None = None, **kwargs: object
) -> sa.engine.Engine:
    """A pooled engine with `pool_pre_ping`. Extra keywords go to `create_engine`."""
    return sa.create_engine(
        url,
        pool_pre_ping=True,
        connect_args=_connect_args(connect_timeout, kwargs.pop("connect_args", None)),
        **kwargs,
    )


def autocommit_engine(
    url: str, *, connect_timeout: int | None = None, **kwargs: object
) -> sa.engine.Engine:
    """An engine whose statements commit at once, for `llm_calls` (plan rule 4)."""
    return sa.create_engine(
        url,
        pool_pre_ping=True,
        isolation_level="AUTOCOMMIT",
        connect_args=_connect_args(connect_timeout, kwargs.pop("connect_args", None)),
        **kwargs,
    )


def check_test_database_url(url: str, env: str = TEST_DATABASE_URL_ENV) -> None:
    """Raise unless the database named by `url` ends in `_test`. The error names `env` only."""
    database = sa.engine.make_url(url).database or ""
    if not database.endswith("_test"):
        raise ValueError(f"{env} must name a database whose name ends in _test")
