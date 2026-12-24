from __future__ import annotations

from types import SimpleNamespace

import pytest

from orderweave.config import Settings
from orderweave.db import connect
from orderweave.seed import seed_demo


FIXED_NOW = "2026-03-10T10:00:00+08:00"


@pytest.fixture
def test_env(tmp_path, monkeypatch):
    db = tmp_path / "orderweave-test.db"
    monkeypatch.setenv("ORDERWEAVE_NOW", FIXED_NOW)
    monkeypatch.setenv("ORDERWEAVE_DB", str(db))
    seed_demo(db, reset=True)
    settings = Settings(
        llm_provider="offline",
        db_path=str(db),
        openai_api_key="",
        max_model_calls_per_turn=10,
        max_handoffs=3,
        pending_ttl_seconds=900,
    )
    return SimpleNamespace(db=str(db), settings=settings)


def count(db: str, sql: str, params: tuple = ()) -> int:
    conn = connect(db)
    try:
        return int(conn.execute(sql, params).fetchone()[0])
    finally:
        conn.close()
