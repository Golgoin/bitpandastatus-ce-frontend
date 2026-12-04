import os
from uuid import uuid4

import psycopg2
import pytest
from fastapi import HTTPException
from psycopg2 import sql
from psycopg2.pool import ThreadedConnectionPool

import api
from db import Database


@pytest.fixture
def statuspage_database(monkeypatch):
    dsn = os.getenv("TEST_DATABASE_DSN")
    if not dsn:
        pytest.skip("Set TEST_DATABASE_DSN to an isolated PostgreSQL test database")
    schema = f"test_statuspage_{uuid4().hex}"
    admin = psycopg2.connect(dsn)
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            cur.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        pool = ThreadedConnectionPool(1, 1, dsn=dsn, options=f"-c search_path={schema}")
        monkeypatch.setattr(Database, "_pool", pool)
        monkeypatch.setattr(api, "WEBHOOK_TOKEN", "test-token")
        monkeypatch.setattr(api, "STATUSPAGE_PAGE_ID", "test-page")
        try:
            Database.create_tables()
            yield
        finally:
            pool.closeall()
    finally:
        try:
            with admin.cursor() as cur:
                cur.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
        finally:
            admin.close()


def component_event():
    return {
        "page": {"id": "test-page"},
        "component": {"name": "Trading"},
        "component_update": {"id": "update-1", "new_status": "degraded_performance"},
    }


def event_row_counts():
    with Database.get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT (SELECT count(*) FROM webhook_events),
                   (SELECT count(*) FROM component_updates),
                   (SELECT count(*) FROM notification_outbox)
        """)
        return cur.fetchone()


@pytest.mark.asyncio
async def test_failed_outbox_insert_rolls_back_event_and_update_then_retry_succeeds(statuspage_database):
    with Database.transaction() as conn, conn.cursor() as cur:
        cur.execute("ALTER TABLE notification_outbox ADD CONSTRAINT reject_api CHECK (source <> 'api')")

    with pytest.raises(HTTPException) as exc:
        await api.handle_webhook("test-token", component_event())
    assert exc.value.status_code == 500
    assert event_row_counts() == (0, 0, 0)

    with Database.transaction() as conn, conn.cursor() as cur:
        cur.execute("ALTER TABLE notification_outbox DROP CONSTRAINT reject_api")

    assert await api.handle_webhook("test-token", component_event()) == {"status": "ok"}
    assert await api.handle_webhook("test-token", component_event()) == {"status": "duplicate"}
    assert event_row_counts() == (1, 1, 1)


@pytest.mark.asyncio
async def test_test_webhook_is_deduplicated_and_only_enqueues_notification(statuspage_database):
    assert await api.handle_webhook("test-token", component_event(), "test") == {"status": "ok"}
    assert await api.handle_webhook("test-token", component_event(), "test") == {"status": "duplicate"}
    assert event_row_counts() == (1, 0, 1)
    assert Database.get_pending_notifications()[0]["source"] == "test"
