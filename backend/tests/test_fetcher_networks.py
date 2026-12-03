from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import fetcher as fetcher_module
from fetcher import BitpandaFetcher, PUBLIC_ASSET_UNSUPPORTED

BTC = "b86c034b-efe3-11eb-b56f-0691764446a7"
USDC = "b86c8f28-efe3-11eb-b56f-0691764446a7"
ETH = "b86c113a-efe3-11eb-b56f-0691764446a7"


def networks_payload(pid, networks):
    return {"data": [{"asset_id": pid, "networks": networks}]}


@pytest.fixture
def setup(monkeypatch):
    @contextmanager
    def transaction():
        yield conn

    conn = object()
    db = SimpleNamespace(
        get_assets_map=lambda: {
            BTC: {"asset_type": "cryptocoin"},
            USDC: {"asset_type": "cryptocoin"},
            ETH: {"asset_type": "cryptocoin"},
            "stock": {"asset_type": "equity"},
        },
        get_networks_catalog=lambda: [{"id": "net-eth", "name": "Ethereum"}],
        transaction=transaction,
        upsert_networks_batch=Mock(),
        replace_asset_networks_snapshot=Mock(),
        update_fetcher_status=Mock(),
    )
    monkeypatch.setattr(fetcher_module, "Database", db)
    monkeypatch.setattr(fetcher_module.config.fetchers, "networks", True)
    monkeypatch.setattr(fetcher_module, "PUBLIC_ASSET_REQUEST_SPACING_SECONDS", 0)
    fetcher = BitpandaFetcher()
    fetcher.broker_api_key = "test-key"
    fetcher.official_api_session = object()
    fetcher._notify_fetcher_error = Mock()
    fetcher._notify_fetcher_recovered = Mock()
    return fetcher, db, conn


def network(name, **overrides):
    return {
        "name": name, "is_operational": True, "is_deposit_allowed": True,
        "is_withdraw_allowed": False, "is_default": False,
        **overrides,
    }


@pytest.mark.asyncio
async def test_networks_uses_public_fees_preserves_ids_and_clears_empty_results(setup):
    fetcher, db, conn = setup

    async def lookup(method, url, job, **kwargs):
        assert (method, url, job) == ("GET", "https://api.public.bitpanda.com/v1/crypto-networks", "networks")
        assert kwargs["headers"] == {"x-api-key": "test-key"}
        assert kwargs["request_session"] is fetcher.official_api_session
        assert kwargs["allow_redirects"] is False
        pid = kwargs["params"]["asset_id"]
        return {
            BTC: PUBLIC_ASSET_UNSUPPORTED,
            USDC: networks_payload(USDC, [
                network(" ethereum ", min_deposit_amount="1.14", min_fee_free_deposit_amount="1.14",
                        deposit_fee="0", withdrawal_fee="0.1999988", min_withdrawal_amount="0.1",
                        max_withdrawal_amount="0", max_withdrawal_amount_24h="50000", is_default=True),
                network("Solana", is_operational=False, withdrawal_fee=None, max_withdrawal_amount_24h=None),
            ]),
            ETH: networks_payload(ETH, []),
        }[pid]

    fetcher._request_json = AsyncMock(side_effect=lookup)
    await fetcher.fetch_networks()

    (new_networks,), _ = db.upsert_networks_batch.call_args
    assert len(new_networks) == 1
    assert new_networks[0]["name"] == "Solana"
    new_id = new_networks[0]["id"]
    db.upsert_networks_batch.assert_called_once_with([{"id": new_id, "name": "Solana"}], conn=conn)
    db.replace_asset_networks_snapshot.assert_called_once_with([
        {
            "pid": USDC, "network_id": "net-eth", "is_operational": True,
            "is_deposit_allowed": True, "is_withdraw_allowed": False,
            "minimum_deposit_amount": "1.14", "free_deposit_min_threshold": "1.14",
            "wallet_deposit_fee": "0", "wallet_withdrawal_fee": "0.1999988",
            "minimum_withdrawal_amount": "0.1", "max_withdrawal_amount": "0",
            "max_withdrawal_amount_24h": "50000", "is_default": True,
        },
        {
            "pid": USDC, "network_id": new_id, "is_operational": False,
            "is_deposit_allowed": True, "is_withdraw_allowed": False,
            "minimum_deposit_amount": None, "free_deposit_min_threshold": None,
            "wallet_deposit_fee": None, "wallet_withdrawal_fee": None,
            "minimum_withdrawal_amount": None, "max_withdrawal_amount": None,
            "max_withdrawal_amount_24h": None, "is_default": False,
        },
    ], [BTC, USDC, ETH], conn=conn)
    db.update_fetcher_status.assert_called_once_with("networks", conn=conn)
    fetcher._notify_fetcher_error.assert_not_called()

    await fetcher.fetch_networks()
    assert db.upsert_networks_batch.call_args.args[0][0]["id"] == new_id


@pytest.mark.parametrize("bad_payload", [
    None, {"data": []}, networks_payload(BTC, []),
    networks_payload(USDC, [network("Solana", is_operational="false")]),
    networks_payload(USDC, [network("Solana"), network("solana")]),
    networks_payload(USDC, [network("Solana", withdrawal_fee="NaN")]),
    networks_payload(USDC, [network("Solana", is_default="false")]),
    networks_payload(USDC, [network("Solana", max_withdrawal_amount_24h="-5")]),
])
@pytest.mark.asyncio
async def test_networks_never_replaces_snapshot_on_request_or_payload_failure(setup, bad_payload):
    fetcher, db, _ = setup
    fetcher._request_json = AsyncMock(side_effect=[networks_payload(BTC, []), bad_payload, networks_payload(ETH, [])])
    await fetcher.fetch_networks()

    db.upsert_networks_batch.assert_not_called()
    db.replace_asset_networks_snapshot.assert_not_called()
    db.update_fetcher_status.assert_not_called()
    fetcher._notify_fetcher_error.assert_called_once()
    fetcher._notify_fetcher_recovered.assert_not_called()
