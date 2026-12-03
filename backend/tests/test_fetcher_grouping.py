from contextlib import contextmanager

import pytest

import fetcher as fetcher_module
from fetcher import BitpandaFetcher


class FakeDatabase:
    upsert_calls = []
    enqueue_calls = []
    store_updates_calls = []

    @classmethod
    def reset(cls):
        cls.upsert_calls = []
        cls.enqueue_calls = []
        cls.store_updates_calls = []

    @classmethod
    def upsert_assets_batch(cls, items, conn=None):
        cls.upsert_calls.append(items)

    @classmethod
    @contextmanager
    def transaction(cls):
        yield object()

    @classmethod
    def enqueue_notification(cls, component_name, new_status, description=None, source=None):
        cls.enqueue_calls.append(
            {
                "component_name": component_name,
                "new_status": new_status,
                "description": description,
                "source": source,
            }
        )

    @classmethod
    def enqueue_notifications_batch(cls, notifications, conn=None):
        for item in notifications:
            cls.enqueue_notification(
                item["component_name"],
                item["new_status"],
                item.get("description"),
                item.get("source"),
            )

    @classmethod
    def store_updates_batch(cls, updates, conn=None):
        cls.store_updates_calls.append(updates)

    @classmethod
    def update_fetcher_status(cls, fetcher_name, conn=None):
        pass


@pytest.mark.asyncio
async def test_process_and_notify_groups_updates(monkeypatch):
    FakeDatabase.reset()
    monkeypatch.setattr(fetcher_module, "Database", FakeDatabase)

    fetcher = BitpandaFetcher()
    changes = [
        {
            "pid": "pid1",
            "name": "Beta",
            "symbol": "BBB",
            "changes": {"is_maintenance": True},
            "transitions": {"is_maintenance": {"old": False, "new": True}},
            "old_vals": {},
        },
        {
            "pid": "pid2",
            "name": "Alpha",
            "symbol": "AAA",
            "changes": {"is_maintenance": True},
            "transitions": {"is_maintenance": {"old": False, "new": True}},
            "old_vals": {},
        },
        {
            "pid": "pid3",
            "name": "Gamma",
            "symbol": "GGG",
            "changes": {"is_maintenance": False},
            "transitions": {"is_maintenance": {"old": True, "new": False}},
            "old_vals": {},
        },
    ]

    await fetcher._process_and_notify(changes, {}, "settings")

    assert len(FakeDatabase.upsert_calls) == 1
    upserts = sorted(FakeDatabase.upsert_calls[0], key=lambda item: item["pid"])
    expected = sorted(
        [
            {"pid": "pid1", "updates": {"is_maintenance": True}},
            {"pid": "pid2", "updates": {"is_maintenance": True}},
            {"pid": "pid3", "updates": {"is_maintenance": False}},
        ],
        key=lambda item: item["pid"],
    )
    assert upserts == expected

    assert len(FakeDatabase.store_updates_calls) == 1
    stored = FakeDatabase.store_updates_calls[0]
    assert len(stored) == 2

    multi = next(item for item in stored if item["component_name"].startswith("Multiple Assets"))
    assert multi["component_name"] == "Multiple Assets (2)"
    assert multi["new_status"] == {"maintenance": True}
    assert multi["description"]["affected_assets"] == ["Alpha (AAA)", "Beta (BBB)"]

    single = next(item for item in stored if item["component_name"].startswith("Gamma"))
    assert single["component_name"] == "Gamma (GGG)"
    assert single["new_status"] == {"maintenance": False}
    assert single["description"] == {}

    assert len(FakeDatabase.enqueue_calls) == 2
    multi_notice = next(call for call in FakeDatabase.enqueue_calls if call["component_name"] == "Multiple Assets")
    assert multi_notice["new_status"] == {"maintenance": {"old": False, "new": True}}
    assert multi_notice["description"]["affected_assets"] == ["Alpha (AAA)", "Beta (BBB)"]
    assert multi_notice["source"] == "fetcher"

    single_notice = next(call for call in FakeDatabase.enqueue_calls if call["component_name"] == "Gamma (GGG)")
    assert single_notice["new_status"] == {"maintenance": {"old": True, "new": False}}
    assert single_notice["description"] is None
    assert single_notice["source"] == "fetcher"


def test_map_update_keys_margin_fields():
    fetcher = BitpandaFetcher()

    mapped = fetcher._map_update_keys({
        "is_margin_enabled": False,
        "max_leverage": 0,
        "is_maintenance": True,
    })

    assert mapped == {
        "margin_enabled": False,
        "margin": 0,
        "maintenance": True,
    }
