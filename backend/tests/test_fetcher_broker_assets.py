from contextlib import contextmanager

import pytest

import fetcher as fetcher_module
from fetcher import BitpandaFetcher


class FakeDatabase:
    metadata_rows = []

    @classmethod
    def get_assets_map(cls):
        return {
            "pid-common": {
                "pid": "pid-common",
                "bitpanda_id": "123",
                "name": "Legacy Display Name",
                "symbol": "COMMON",
                "asset_type": "security",
                "asset_group": "stock",
                "available": True,
                "buy_active": True,
                "sell_active": True,
                "withdraw_active": False,
                "deposit_active": False,
            },
            "pid-db-only": {
                "pid": "pid-db-only",
                "bitpanda_id": "456",
                "name": "Legacy Only",
                "symbol": "OLD",
                "asset_type": "security",
                "asset_group": "stock",
                "available": True,
                "buy_active": True,
                "sell_active": True,
                "withdraw_active": True,
                "deposit_active": True,
            },
        }

    @classmethod
    def get_fetcher_status(cls):
        return []

    @classmethod
    @contextmanager
    def transaction(cls):
        yield object()

    @classmethod
    def upsert_assets_metadata_batch(cls, rows, conn=None):
        cls.metadata_rows = rows


@pytest.mark.asyncio
async def test_broker_assets_initial_sync_is_silent_and_authoritative(monkeypatch):
    FakeDatabase.metadata_rows = []
    monkeypatch.setattr(fetcher_module, "Database", FakeDatabase)
    monkeypatch.setattr(fetcher_module.config.fetchers, "broker_assets", True)
    monkeypatch.setattr(fetcher_module, "BROKER_ASSETS_MIN_SNAPSHOT_SIZE", 2)
    monkeypatch.setattr(fetcher_module, "BROKER_ASSETS_PAGE_DELAY_SECONDS", 0)
    monkeypatch.setenv("BITPANDA_API_KEY", "broker-test-key")
    fetcher = BitpandaFetcher()

    payloads = [
        {
            "data": [
                {
                    "id": "pid-common",
                    "name": "Official Legal Name Inc",
                    "symbol": "COMMON",
                    "type": "security",
                    "group": "stock",
                    "available": False,
                    "buy_active": False,
                    "sell_active": True,
                    "withdrawal_active": True,
                    "deposit_active": False,
                },
                {
                    "id": "pid-new",
                    "name": "New Asset",
                    "symbol": "NEW",
                    "type": "equity_security",
                    "group": "equity_stock",
                    "available": True,
                    "buy_active": True,
                    "sell_active": True,
                    "withdrawal_active": False,
                    "deposit_active": True,
                },
            ],
            "has_next_page": True,
            "next_cursor": "cursor-2",
        },
        {
            "data": [
                {
                    "id": "pid-new-2",
                    "name": "New Asset 2",
                    "symbol": "NEW2",
                    "type": "cryptocoin",
                    "group": "token",
                    "buy_active": False,
                    "sell_active": False,
                    "withdrawal_active": False,
                    "deposit_active": False,
                }
            ],
            "has_next_page": False,
        },
    ]
    requests = []

    async def fake_request_json(method, url, fetcher_name, **kwargs):
        requests.append((method, url, fetcher_name, kwargs))
        return payloads.pop(0)

    persisted = {}

    def fake_persist(payload, fetcher_name=None, conn=None):
        persisted.update(payload=payload, fetcher_name=fetcher_name)

    monkeypatch.setattr(fetcher, "_request_json", fake_request_json)
    monkeypatch.setattr(fetcher, "_persist_change_payload", fake_persist)

    await fetcher.fetch_broker_assets()

    assert [request[3]["params"] for request in requests] == [
        {"page_size": 100},
        {"page_size": 100, "cursor": "cursor-2"},
    ]
    rows = {row["pid"]: row for row in FakeDatabase.metadata_rows}
    assert rows["pid-common"]["bitpanda_id"] == "123"
    assert rows["pid-common"]["name"] == "Official Legal Name Inc"
    assert rows["pid-common"]["buy_active"] is False
    assert rows["pid-common"]["sell_active"] is True
    assert rows["pid-common"]["withdraw_active"] is True
    assert rows["pid-common"]["deposit_active"] is False
    assert rows["pid-new"]["asset_type"] == "equity"
    assert rows["pid-new"]["asset_group"] == "stock"
    assert rows["pid-db-only"]["buy_active"] is False
    assert rows["pid-db-only"]["sell_active"] is False
    assert rows["pid-db-only"]["withdraw_active"] is False
    assert rows["pid-db-only"]["deposit_active"] is False
    assert persisted["fetcher_name"] == "broker_assets"
    assert persisted["payload"]["asset_updates"] == [
        {"pid": "pid-common", "updates": {"available": False}},
        {"pid": "pid-new", "updates": {"available": True}},
    ]
    assert persisted["payload"]["component_updates"] == []
    assert persisted["payload"]["notifications"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("availability", [{"available": False}, {}, {"available": "false"}])
async def test_broker_assets_updates_availability_only_from_explicit_booleans(monkeypatch, availability):
    row = FakeDatabase.get_assets_map()["pid-common"]
    monkeypatch.setattr(FakeDatabase, "get_assets_map", lambda: {row["pid"]: row})
    monkeypatch.setattr(FakeDatabase, "get_fetcher_status", lambda: [{"fetcher_name": "broker_assets"}])
    monkeypatch.setattr(fetcher_module, "Database", FakeDatabase)
    monkeypatch.setattr(fetcher_module.config.fetchers, "broker_assets", True)
    monkeypatch.setattr(fetcher_module, "BROKER_ASSETS_MIN_SNAPSHOT_SIZE", 1)
    fetcher = BitpandaFetcher()

    async def fake_request_json(*args, **kwargs):
        return {"data": [{
            "id": row["pid"],
            "name": row["name"],
            "symbol": row["symbol"],
            "type": row["asset_type"],
            "group": row["asset_group"],
            "buy_active": row["buy_active"],
            "sell_active": row["sell_active"],
            "withdrawal_active": row["withdraw_active"],
            "deposit_active": row["deposit_active"],
            **availability,
        }]}

    payloads = []
    monkeypatch.setattr(fetcher, "_request_json", fake_request_json)
    monkeypatch.setattr(fetcher, "_persist_change_payload", lambda payload, **kwargs: payloads.append(payload))

    await fetcher.fetch_broker_assets()

    [payload] = payloads
    if availability.get("available") is False:
        assert payload["asset_updates"] == [{"pid": row["pid"], "updates": {"available": False}}]
        assert payload["notifications"][0]["new_status"] == {"available": {"old": True, "new": False}}
    else:
        assert payload == {"asset_updates": [], "component_updates": [], "notifications": []}


@pytest.mark.asyncio
async def test_settings_does_not_override_broker_availability_or_transfer_status(monkeypatch):
    monkeypatch.setattr(fetcher_module, "Database", FakeDatabase)
    monkeypatch.setattr(fetcher_module.config.fetchers, "settings", True)
    fetcher = BitpandaFetcher()

    async def fake_request_json(method, url, fetcher_name, **kwargs):
        return {
            "data": [
                {
                    "attributes": {
                        "pid": "pid-common",
                        "available": False,
                        "automated_order_active": True,
                        "maintenance_enabled": False,
                        "withdraw_active": False,
                        "deposit_active": True,
                    }
                }
            ]
        }

    captured = []

    async def fake_process_and_notify(changes, label, fetcher_name=None):
        captured.extend(changes)

    monkeypatch.setattr(fetcher, "_request_json", fake_request_json)
    monkeypatch.setattr(fetcher, "_process_and_notify", fake_process_and_notify)

    await fetcher.fetch_settings()

    assert len(captured) == 1
    assert set(captured[0]["changes"]) == {
        "limit_order_enabled",
        "is_maintenance",
    }
