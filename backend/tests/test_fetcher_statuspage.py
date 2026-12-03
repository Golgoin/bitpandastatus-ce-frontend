import asyncio
from datetime import datetime, timezone

import pytest

import fetcher as fetcher_module
from fetcher import BitpandaFetcher


class FakeDatabase:
    recent_updates = []
    registered_events = []
    stored_updates = []
    notifications = []
    status_updates = []

    @classmethod
    def reset(cls):
        cls.recent_updates = []
        cls.registered_events = []
        cls.stored_updates = []
        cls.notifications = []
        cls.status_updates = []

    @classmethod
    def get_recent_updates(cls, limit=5000):
        return cls.recent_updates

    @classmethod
    def register_webhook_event(cls, event_key):
        if event_key in cls.registered_events:
            return False
        cls.registered_events.append(event_key)
        return True

    @classmethod
    def store_updates_batch(cls, updates):
        cls.stored_updates.extend(updates)

    @classmethod
    def enqueue_notification(cls, component_name, new_status, description, source):
        cls.notifications.append((component_name, new_status, description, source))

    @classmethod
    def update_fetcher_status(cls, fetcher_name):
        cls.status_updates.append(fetcher_name)


@pytest.mark.asyncio
async def test_statuspage_reconciliation_repairs_missed_resolution(monkeypatch):
    FakeDatabase.reset()
    FakeDatabase.recent_updates = [{
        "component_name": "Old incident name",
        "new_status": {"status": "monitoring"},
        "description": {"shortlink": "https://stspg.io/example", "body": "Monitoring"},
        "changed_at": datetime(2026, 8, 13, tzinfo=timezone.utc),
    }]
    monkeypatch.setattr(fetcher_module, "Database", FakeDatabase)
    monkeypatch.setattr(fetcher_module.config.fetchers, "statuspage_reconciliation", True)
    monkeypatch.setattr(fetcher_module.config.notifications, "enabled", False)

    fetcher = BitpandaFetcher()
    fetcher.official_api_session = object()

    async def fake_request_json(*args, **kwargs):
        return {
            "incidents": [{
                "id": "incident-1",
                "name": "Renamed incident",
                "status": "resolved",
                "impact": "minor",
                "shortlink": "https://stspg.io/example",
                "components": [{"name": "Trading"}],
                "incident_updates": [{
                    "id": "update-2",
                    "status": "resolved",
                    "body": "The issue has been resolved.",
                    "updated_at": "2026-08-14T08:38:40.267+02:00",
                }],
            }]
        }

    fetcher._request_json = fake_request_json
    await fetcher.fetch_statuspage_incidents()

    assert FakeDatabase.registered_events == [
        "incident_update:update-2:2026-08-14T08:38:40.267+02:00"
    ]
    assert len(FakeDatabase.stored_updates) == 1
    stored = FakeDatabase.stored_updates[0]
    assert stored["component_name"] == "Renamed incident"
    assert stored["new_status"] == {"status": "resolved"}
    assert stored["description"]["incident_id"] == "incident-1"
    assert stored["description"]["incident_update_id"] == "update-2"
    assert FakeDatabase.notifications == []
    assert FakeDatabase.status_updates == ["statuspage_reconciliation"]


@pytest.mark.asyncio
async def test_statuspage_reconciliation_skips_matching_latest_update(monkeypatch):
    FakeDatabase.reset()
    FakeDatabase.recent_updates = [{
        "component_name": "Incident",
        "new_status": {"status": "resolved"},
        "description": {
            "shortlink": "https://stspg.io/example",
            "body": "Resolved",
        },
    }]
    monkeypatch.setattr(fetcher_module, "Database", FakeDatabase)
    monkeypatch.setattr(fetcher_module.config.fetchers, "statuspage_reconciliation", True)

    fetcher = BitpandaFetcher()
    fetcher.official_api_session = object()

    async def fake_request_json(*args, **kwargs):
        return {
            "incidents": [{
                "id": "incident-1",
                "name": "Incident",
                "status": "resolved",
                "shortlink": "https://stspg.io/example",
                "incident_updates": [{
                    "id": "update-1",
                    "status": "resolved",
                    "body": "Resolved",
                    "updated_at": "2026-08-14T08:38:40.267+02:00",
                }],
            }]
        }

    fetcher._request_json = fake_request_json
    await fetcher.fetch_statuspage_incidents()

    assert FakeDatabase.registered_events == []
    assert FakeDatabase.stored_updates == []
    assert FakeDatabase.status_updates == ["statuspage_reconciliation"]


@pytest.fixture
def missing_incident_fetcher(monkeypatch):
    FakeDatabase.reset()
    FakeDatabase.recent_updates = [{
        "component_name": "Crypto Transfers Delayed",
        "new_status": {"status": "investigating"},
        "description": {
            "shortlink": "https://stspg.io/0v4ppxt98qyb",
            "incident_id": "3cfg4g94lpd6",
            "incident_update_id": "old-update",
            "body": "Investigating",
        },
        "changed_at": datetime(2026, 11, 4, tzinfo=timezone.utc),
    }]
    monkeypatch.setattr(fetcher_module, "Database", FakeDatabase)
    monkeypatch.setattr(fetcher_module.config.fetchers, "statuspage_reconciliation", True)
    # Removal must never enqueue even when public notifications are enabled.
    monkeypatch.setattr(fetcher_module.config.notifications, "enabled", True)
    return BitpandaFetcher()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", sorted(fetcher_module.STATUSPAGE_ACTIVE_STATUSES))
async def test_missing_incident_confirmed_404_is_removed_once(missing_incident_fetcher, status):
    fetcher = missing_incident_fetcher
    FakeDatabase.recent_updates[0]["new_status"] = {"status": status}
    calls = []

    async def fake_request_json(method, url, name, **kwargs):
        calls.append(url)
        if url == fetcher.STATUSPAGE_INCIDENTS_URL:
            return {"incidents": []}
        assert url == "https://status.bitpanda.com/api/v2/incidents/3cfg4g94lpd6.json"
        assert kwargs["allow_redirects"] is False
        return kwargs["not_found_result"]

    fetcher._request_json = fake_request_json
    await fetcher.fetch_statuspage_incidents()

    assert len(FakeDatabase.stored_updates) == 1
    stored = FakeDatabase.stored_updates[0]
    assert stored["new_status"] == {"status": "removed"}
    assert stored["description"]["shortlink"] == "https://stspg.io/0v4ppxt98qyb"
    assert stored["description"]["incident_id"] == "3cfg4g94lpd6"
    assert stored["description"]["previous_status"] == status
    assert stored["description"]["reconciliation_reason"] == "official_incident_not_found"
    assert "incident_update_id" not in stored["description"]
    assert "does not confirm a resolution" in stored["description"]["body"]
    assert stored["changed_at"] > FakeDatabase.recent_updates[0]["changed_at"]
    assert FakeDatabase.notifications == []
    assert FakeDatabase.registered_events == []
    assert FakeDatabase.recent_updates[0]["new_status"] == {"status": status}

    FakeDatabase.recent_updates = [stored]
    await fetcher.fetch_statuspage_incidents()
    assert len(FakeDatabase.stored_updates) == 1
    assert calls.count("https://status.bitpanda.com/api/v2/incidents/3cfg4g94lpd6.json") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("detail", [None, {}, {"id": "wrong"}, {"id": "3cfg4g94lpd6", "shortlink": "wrong"}])
async def test_missing_incident_request_failure_or_invalid_detail_keeps_active(missing_incident_fetcher, detail):
    fetcher = missing_incident_fetcher

    async def fake_request_json(method, url, name, **kwargs):
        return {"incidents": []} if url == fetcher.STATUSPAGE_INCIDENTS_URL else detail

    fetcher._request_json = fake_request_json
    await fetcher.fetch_statuspage_incidents()
    assert FakeDatabase.stored_updates == []
    assert FakeDatabase.notifications == []


@pytest.mark.asyncio
async def test_missing_incident_outside_list_window_can_be_resolved(missing_incident_fetcher):
    fetcher = missing_incident_fetcher

    async def fake_request_json(method, url, name, **kwargs):
        if url == fetcher.STATUSPAGE_INCIDENTS_URL:
            return {"incidents": []}
        return {
            "id": "3cfg4g94lpd6",
            "name": "Renamed incident",
            "shortlink": "https://stspg.io/0v4ppxt98qyb",
            "status": "resolved",
            "incident_updates": [{
                "id": "resolved-update",
                "status": "resolved",
                "body": "Resolved by Bitpanda",
                "updated_at": "2026-01-01T00:00:00Z",
            }],
        }

    fetcher._request_json = fake_request_json
    await fetcher.fetch_statuspage_incidents()
    assert len(FakeDatabase.stored_updates) == 1
    assert FakeDatabase.stored_updates[0]["new_status"] == {"status": "resolved"}
    assert FakeDatabase.stored_updates[0]["description"]["body"] == "Resolved by Bitpanda"
    assert FakeDatabase.notifications == []


@pytest.mark.asyncio
async def test_missing_incident_still_active_outside_list_window(missing_incident_fetcher):
    fetcher = missing_incident_fetcher

    async def fake_request_json(method, url, name, **kwargs):
        if url == fetcher.STATUSPAGE_INCIDENTS_URL:
            return {"incidents": []}
        return {
            "id": "3cfg4g94lpd6",
            "shortlink": "https://stspg.io/0v4ppxt98qyb",
            "incident_updates": [{"status": "investigating", "updated_at": "2026-11-04T17:15:12Z"}],
        }

    fetcher._request_json = fake_request_json
    await fetcher.fetch_statuspage_incidents()
    assert FakeDatabase.stored_updates == []


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [None, {}, {"incidents": None}, {"incidents": {}}])
async def test_invalid_incident_list_never_triggers_removal(missing_incident_fetcher, payload):
    fetcher = missing_incident_fetcher

    async def fake_request_json(method, url, name, **kwargs):
        assert url == fetcher.STATUSPAGE_INCIDENTS_URL
        return payload

    fetcher._request_json = fake_request_json
    await fetcher.fetch_statuspage_incidents()
    assert FakeDatabase.stored_updates == []
    assert FakeDatabase.status_updates == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status,incident_id", [
    ("resolved", "3cfg4g94lpd6"),
    ("completed", "3cfg4g94lpd6"),
    ("removed", "3cfg4g94lpd6"),
    ("investigating", None),
    ("investigating", "../../untrusted"),
])
async def test_terminal_or_unidentifiable_incidents_are_not_probed(missing_incident_fetcher, status, incident_id):
    fetcher = missing_incident_fetcher
    FakeDatabase.recent_updates[0]["new_status"] = {"status": status}
    FakeDatabase.recent_updates[0]["description"]["incident_id"] = incident_id

    async def fake_request_json(method, url, name, **kwargs):
        assert url == fetcher.STATUSPAGE_INCIDENTS_URL
        return {"incidents": []}

    fetcher._request_json = fake_request_json
    await fetcher.fetch_statuspage_incidents()
    assert FakeDatabase.stored_updates == []


@pytest.mark.asyncio
@pytest.mark.parametrize("http_status", [404, 403, 429, 500, 302, "timeout"])
async def test_detail_http_404_is_distinct_from_failures(monkeypatch, http_status):
    fetcher = BitpandaFetcher()
    fetcher.request_max_attempts = 1
    alerts = []
    monkeypatch.setattr(fetcher, "_notify_fetcher_error", lambda *args: alerts.append(args))

    class Response:
        status = http_status

        async def __aenter__(self):
            if http_status == "timeout":
                raise asyncio.TimeoutError()
            return self

        async def __aexit__(self, *args):
            return False

        async def text(self):
            return "error"

    class Session:
        def request(self, *args, **kwargs):
            return Response()

    result = await fetcher._request_json(
        "GET", "https://status.bitpanda.com/api/v2/incidents/3cfg4g94lpd6.json",
        "statuspage_reconciliation_detail", request_session=Session(),
        not_found_result=fetcher_module.STATUSPAGE_INCIDENT_NOT_FOUND,
        allow_redirects=False,
    )
    if http_status == 404:
        assert result is fetcher_module.STATUSPAGE_INCIDENT_NOT_FOUND
        assert alerts == []
    else:
        assert result is None
        assert len(alerts) == 1
