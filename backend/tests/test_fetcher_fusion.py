import pytest

import fetcher as fetcher_module
from fetcher import BitpandaFetcher


class FakeDatabase:
    @classmethod
    def get_assets_map(cls):
        return {
            "pid-btc": {
                "pid": "pid-btc",
                "name": "Bitcoin",
                "symbol": "BTC",
                "asset_type": "crypto",
                "asset_group": "cryptocoin",
                "is_fusion_enabled": False,
            },
            "pid-old": {
                "pid": "pid-old",
                "name": "Old Coin",
                "symbol": "OLD",
                "asset_type": "crypto",
                "asset_group": "cryptocoin",
                "is_fusion_enabled": True,
            },
            "pid-eur": {
                "pid": "pid-eur",
                "name": "Euro",
                "symbol": "EUR",
                "asset_type": "fiat",
                "asset_group": "fiat",
                "is_fusion_enabled": False,
            },
        }


@pytest.mark.asyncio
async def test_fetch_fusion_uses_active_pairs_snapshot(monkeypatch):
    monkeypatch.setattr(fetcher_module, "Database", FakeDatabase)
    monkeypatch.setattr(fetcher_module.config.fetchers, "fusion_api", True)
    monkeypatch.setenv("FUSION_API_KEY", "test-key")
    fetcher = BitpandaFetcher()

    request = {}

    async def fake_request_json(method, url, fetcher_name, **kwargs):
        request.update(method=method, url=url, fetcher_name=fetcher_name, kwargs=kwargs)
        return [
            {"pair": "BTC-EUR", "baseAsset": "BTC", "quoteAsset": "EUR"},
            *[
                {"pair": f"ASSET{i}-EUR", "baseAsset": f"ASSET{i}", "quoteAsset": "EUR"}
                for i in range(11)
            ],
        ]

    captured_changes = []

    async def fake_process_and_notify(changes, label, fetcher_name=None):
        captured_changes.extend(changes)

    monkeypatch.setattr(fetcher, "_request_json", fake_request_json)
    monkeypatch.setattr(fetcher, "_process_and_notify", fake_process_and_notify)

    await fetcher.fetch_fusion()

    assert request == {
        "method": "GET",
        "url": "https://api.fusion.bitpanda.com/v1/pairs",
        "fetcher_name": "fusion",
        "kwargs": {
            "headers": {"x-api-key": "test-key"},
            "request_session": None,
        },
    }
    assert [(change["pid"], change["changes"]) for change in captured_changes] == [
        ("pid-btc", {"is_fusion_enabled": True}),
        ("pid-old", {"is_fusion_enabled": False}),
    ]
