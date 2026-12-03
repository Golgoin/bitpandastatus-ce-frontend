import pytest

import api as api_module
from api import get_settings


class FakeDatabaseWithNetworks:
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
                "deposit_active": False,
                "limit_order_enabled": False,
                "is_maintenance": False,
                "is_stakeable": False,
                "staking_interest": 0,
                "max_leverage": 0,
                "is_fusion_enabled": False,
            },
            {
                "pid": "asset-2",
                "name": "Asset Two",
                "symbol": "A2",
                "asset_type": "crypto",
                "asset_group": "core",
                "buy_active": False,
                "sell_active": False,
                "withdraw_active": False,
                "deposit_active": False,
                "limit_order_enabled": False,
                "is_maintenance": False,
                "is_stakeable": False,
                "staking_interest": 0,
                "max_leverage": 0,
                "is_fusion_enabled": False,
            },
        ]

    @staticmethod
    def get_networks_map_for_assets(pids):
        return {
            "asset-1": [
                {
                    "id": "net-eth",
                    "name": "Ethereum",
                    "logo_dark": "https://example.com/eth-dark.png",
                    "is_deposit_allowed": True,
                    "is_withdraw_allowed": False,
                    "is_operational": True,
                    "free_deposit_min_threshold": "0",
                    "wallet_deposit_fee": None,
                    "minimum_deposit_amount": None,
                    "wallet_withdrawal_fee": "10.500",
                    "minimum_withdrawal_amount": "0.000",
                    "max_withdrawal_amount": "0",
                    "max_withdrawal_amount_24h": "50000",
                    "is_default": True,
                }
            ]
        }


@pytest.mark.asyncio
async def test_get_settings_includes_networks_only_when_present(monkeypatch):
    monkeypatch.setattr(api_module, "Database", FakeDatabaseWithNetworks)

    result = await get_settings()

    first = next(item for item in result if item["pid"] == "asset-1")
    second = next(item for item in result if item["pid"] == "asset-2")

    # Existing fields stay sparse; zero caps are included as "unlimited".
    assert "networks" in first
    assert first["networks"] == [
        {
            "id": "net-eth",
            "name": "Ethereum",
            "logo_dark": "https://example.com/eth-dark.png",
            "is_deposit_allowed": True,
            "is_operational": True,
            # free_deposit_min_threshold "0" → excluded (zero)
            # wallet_deposit_fee None → excluded
            # minimum_deposit_amount None → excluded
            "wallet_withdrawal_fee": "10.500",
            "max_withdrawal_amount": "0",
            "max_withdrawal_amount_24h": "50000",
            "is_default": True,
            # minimum_withdrawal_amount "0.000" → excluded (zero)
            # is_withdraw_allowed False → excluded
        }
    ]

    # asset-2 has no network mapping — key must be absent entirely
    assert "networks" not in second


@pytest.mark.asyncio
async def test_settings_omits_unconfigured_cap_but_preserves_zero_24h_cap(monkeypatch):
    def networks(pids):
        return {"asset-1": [{
            "id": "net-eth",
            "name": "Ethereum",
            "max_withdrawal_amount": None,
            "max_withdrawal_amount_24h": "0.000",
            "is_default": False,
        }]}

    monkeypatch.setattr(api_module, "Database", FakeDatabaseWithNetworks)
    monkeypatch.setattr(FakeDatabaseWithNetworks, "get_networks_map_for_assets", staticmethod(networks))

    asset = (await get_settings())[0]
    payload = api_module.AssetSettings.model_validate(asset).model_dump(exclude_none=True)
    assert payload["networks"] == [{"id": "net-eth", "name": "Ethereum", "max_withdrawal_amount_24h": "0"}]
