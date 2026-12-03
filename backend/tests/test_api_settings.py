import pytest

import api as api_module
from api import get_settings


class FakeDatabase:
    @staticmethod
    def get_all_assets():
        return [
            {
                "pid": "asset-1",
                "name": "Asset One",
                "symbol": "A1",
                "asset_type": "crypto",
                "asset_group": "core",
                "buy_active": False,
                "sell_active": True,
                "withdraw_active": False,
                "deposit_active": None,
                "limit_order_enabled": 0,
                "is_maintenance": False,
                "is_stakeable": False,
                "staking_interest": 0,
                "max_leverage": "3",
                "is_fusion_enabled": True,
            }
        ]

    @staticmethod
    def get_networks_map_for_assets(pids):
        return {}


@pytest.mark.asyncio
async def test_get_settings_omits_false_and_zero(monkeypatch):
    monkeypatch.setattr(api_module, "Database", FakeDatabase)

    result = await get_settings()

    assert result == [
        {
            "pid": "asset-1",
            "name": "Asset One",
            "symbol": "A1",
            "asset_type": "crypto",
            "asset_group": "core",
            "sell_active": True,
            "max_leverage": 3,
            "is_fusion_enabled": True,
        }
    ]
