import pytest
from fastapi import HTTPException

import api as api_module
from api import AssetNetworks, get_networks, get_networks_for_asset


class FakeDatabase:
    @staticmethod
    def get_assets_with_networks():
        return [
            {
                "pid": "pid-1",
                "name": "Asset One",
                "symbol": "A1",
                "networks": [
                    {
                        "id": "net-eth",
                        "name": "Ethereum",
                        "logo_dark": "https://example.com/eth.png",
                        "coin_network_id": "coin-net-1",
                        "is_default": False,
                        "max_withdrawal_amount": "0",
                        "max_withdrawal_amount_24h": None,
                        "is_deposit_allowed": True,
                        "is_withdraw_allowed": True,
                        "is_operational": True,
                        "min_deposit_threshold": "0.1",
                        "small_deposit_threshold": "1",
                        "small_deposit_fee": "0.01",
                    }
                ],
            }
        ]

    @staticmethod
    def get_networks_for_asset(pid: str):
        if pid == "pid-1":
            return {
                "pid": "pid-1",
                "name": "Asset One",
                "symbol": "A1",
                "networks": [],
            }
        if pid == "pid-2":
            return {**FakeDatabase.get_assets_with_networks()[0], "pid": pid}
        return None


@pytest.mark.asyncio
async def test_get_networks_returns_grouped_assets(monkeypatch):
    monkeypatch.setattr(api_module, "Database", FakeDatabase)

    result = await get_networks()

    assert result[0]["pid"] == "pid-1"
    assert result[0]["networks"][0]["id"] == "net-eth"
    assert result[0]["networks"][0]["is_default"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("single_asset", [False, True])
async def test_networks_response_model_preserves_caps_and_default_flag(monkeypatch, single_asset):
    monkeypatch.setattr(api_module, "Database", FakeDatabase)
    asset = await get_networks_for_asset("pid-2") if single_asset else (await get_networks())[0]
    network = AssetNetworks.model_validate(asset).model_dump()["networks"][0]
    assert network["max_withdrawal_amount"] == "0"
    assert network["max_withdrawal_amount_24h"] is None
    assert network["is_default"] is False


@pytest.mark.asyncio
async def test_get_networks_for_asset_404(monkeypatch):
    monkeypatch.setattr(api_module, "Database", FakeDatabase)

    with pytest.raises(HTTPException) as exc:
        await get_networks_for_asset("missing-pid")

    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_get_networks_for_asset_can_return_empty_networks(monkeypatch):
    monkeypatch.setattr(api_module, "Database", FakeDatabase)

    result = await get_networks_for_asset("pid-1")

    assert result == {
        "pid": "pid-1",
        "name": "Asset One",
        "symbol": "A1",
        "networks": [],
    }
