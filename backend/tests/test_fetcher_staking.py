import pytest

import fetcher as fetcher_module
from fetcher import BitpandaFetcher


class FakeDatabase:
    @classmethod
    def get_assets_map(cls):
        return {
            "pid-active": {
                "pid": "pid-active",
                "name": "Active Coin",
                "symbol": "ACTIVE",
                "is_stakeable": False,
                "staking_interest": 0,
            },
            "pid-soldout": {
                "pid": "pid-soldout",
                "name": "Sold Out Coin",
                "symbol": "SOLD",
                "is_stakeable": True,
                "staking_interest": 15.16,
            },
            "pid-removed": {
                "pid": "pid-removed",
                "name": "Removed Coin",
                "symbol": "REMOVED",
                "is_stakeable": True,
                "staking_interest": 3.0,
            },
        }


@pytest.mark.asyncio
async def test_fetch_staking_normalizes_broker_earn_snapshot(monkeypatch):
    monkeypatch.setattr(fetcher_module, "Database", FakeDatabase)
    monkeypatch.setattr(fetcher_module.config.fetchers, "staking", True)
    monkeypatch.setenv("BITPANDA_API_KEY", "broker-test-key")
    fetcher = BitpandaFetcher()

    requests = []

    async def fake_request_json(method, url, fetcher_name, **kwargs):
        requests.append((method, url, fetcher_name, kwargs))
        return {
            "data": [
                {
                    "asset_id": "pid-active",
                    "annual_percentage_rate": 0.0544,
                    "enabled": True,
                    "soldout": False,
                },
                {
                    "asset_id": "pid-soldout",
                    "annual_percentage_rate": 0.1516,
                    "enabled": True,
                    "soldout": True,
                },
                *[
                    {
                        "asset_id": f"pid-filler-{index}",
                        "annual_percentage_rate": 0.01,
                        "enabled": True,
                        "soldout": False,
                    }
                    for index in range(9)
                ],
            ],
            "has_next_page": False,
            "next_cursor": None,
        }

    captured_changes = []

    async def fake_process_and_notify(changes, label, fetcher_name=None):
        captured_changes.extend(changes)

    monkeypatch.setattr(fetcher, "_request_json", fake_request_json)
    monkeypatch.setattr(fetcher, "_process_and_notify", fake_process_and_notify)

    await fetcher.fetch_staking()

    assert requests == [
        (
            "GET",
            "https://api.public.bitpanda.com/v1/earn/configs",
            "staking",
            {
                "headers": {"x-api-key": "broker-test-key"},
                "params": {"page_size": 100},
                "request_session": None,
                "public_read": True,
            },
        )
    ]
    assert [(change["pid"], change["changes"]) for change in captured_changes] == [
        (
            "pid-active",
            {"is_stakeable": True, "staking_interest": 5.44},
        ),
        (
            "pid-soldout",
            {"is_stakeable": False},
        ),
        (
            "pid-removed",
            {"is_stakeable": False, "staking_interest": 0.0},
        ),
    ]
