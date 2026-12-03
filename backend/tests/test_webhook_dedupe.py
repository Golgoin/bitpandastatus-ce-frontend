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
