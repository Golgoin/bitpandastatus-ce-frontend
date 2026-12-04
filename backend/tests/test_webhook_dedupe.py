import logging

import pytest

import api
from api import _build_webhook_event_key


def test_webhook_event_key_component_update():
    payload = {"component_update": {"id": "cu-123"}}
    assert _build_webhook_event_key(payload) == "component_update:cu-123"


def test_webhook_event_key_incident_update_uses_updated_at_when_available():
    payload = {
        "incident": {
            "updated_at": "2026-02-24T12:45:00.531+01:00",
            "incident_updates": [{"id": "iu-1", "updated_at": "2026-02-24T12:44:44.078+01:00"}],
        }
    }
    assert _build_webhook_event_key(payload) == "incident_update:iu-1:2026-02-24T12:44:44.078+01:00"


def test_webhook_event_key_incident_update_falls_back_to_id_only():
    payload = {"incident": {"incident_updates": [{"id": "iu-1"}]}}
    assert _build_webhook_event_key(payload) == "incident_update:iu-1"


def test_webhook_event_key_incident_update_changes_when_update_timestamp_changes():
    first_payload = {
        "incident": {
            "incident_updates": [{"id": "iu-1", "updated_at": "2026-02-17T14:39:17.290+01:00"}]
        }
    }
    second_payload = {
        "incident": {
            "incident_updates": [{"id": "iu-1", "updated_at": "2026-02-24T12:44:44.078+01:00"}]
        }
    }

    assert _build_webhook_event_key(first_payload) != _build_webhook_event_key(second_payload)


def test_webhook_event_key_payload_hash_stable():
    payload = {"foo": "bar", "count": 1}
    key1 = _build_webhook_event_key(payload)
    key2 = _build_webhook_event_key({"count": 1, "foo": "bar"})
    assert key1 == key2
    assert key1.startswith("payload:")


@pytest.mark.asyncio
@pytest.mark.parametrize(("recorded", "expected_status"), [(True, "ok"), (False, "duplicate")])
async def test_webhook_logs_event_type_without_private_payload(monkeypatch, caplog, recorded, expected_status):
    unsubscribe_url = "https://status.example.com/unsubscribe?token=private-test-value"
    payload = {
        "page": {"id": "test-page"},
        "meta": {"unsubscribe": unsubscribe_url},
        "component": {"name": "Trading"},
        "component_update": {"id": "update-1", "new_status": "degraded_performance"},
    }
    monkeypatch.setattr(api, "WEBHOOK_TOKEN", "test-token")
    monkeypatch.setattr(api, "STATUSPAGE_PAGE_ID", "test-page")
    monkeypatch.setattr(api.Database, "record_statuspage_event", lambda *args, **kwargs: recorded)

    with caplog.at_level(logging.INFO, logger="api"):
        result = await api.handle_webhook("test-token", payload)

    assert result == {"status": expected_status}
    assert "Received webhook event: type=component_update" in caplog.messages
    if not recorded:
        assert "Duplicate webhook ignored: type=component_update" in caplog.messages
    assert "private-test-value" not in caplog.text
    assert "update-1" not in caplog.text
