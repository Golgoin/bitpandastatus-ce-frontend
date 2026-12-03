import json
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import fetcher as fetcher_module
from fetcher import BitpandaFetcher, PUBLIC_ASSET_UNSUPPORTED

BTC = "b86c034b-efe3-11eb-b56f-0691764446a7"
NVDA = "1f0ea510-2798-66ca-8218-a75745b0972c"
ETH = "b86c113a-efe3-11eb-b56f-0691764446a7"


def leverage_payload(pid, steps):
    return {"data": {"asset_id": pid, "leverage_multipliers": steps}}


def asset(pid, symbol, maximum=0, last_check=None):
    return {
        "pid": pid, "name": symbol, "symbol": symbol,
        "is_margin_enabled": maximum > 0, "max_leverage": maximum,
        "last_attempt_at": last_check, "last_success_at": last_check,
    }


@pytest.fixture
def fetcher(monkeypatch):
    last_check = datetime.now(timezone.utc) - timedelta(minutes=20)
    db = SimpleNamespace(
        get_margin_poll_candidates=Mock(return_value=[
            asset(NVDA, "NVDA"),
            asset(BTC, "BTC", 10, last_check),
            asset(ETH, "ETH", 5, last_check),
        ]),
        transaction=lambda: nullcontext("transaction-connection"),
        record_margin_poll_attempts=Mock(),
        upsert_assets_batch=Mock(),
        store_updates_batch=Mock(),
        enqueue_notifications_batch=Mock(),
        update_fetcher_status=Mock(),
    )
    monkeypatch.setattr(fetcher_module, "Database", db)
    monkeypatch.setattr(fetcher_module.config.fetchers, "margin", True)
    instance = BitpandaFetcher()
    instance.broker_api_key = "test-key"
    instance.official_api_session = object()
    instance._notify_fetcher_error = Mock()
    instance._notify_fetcher_recovered = Mock()
    return instance


@pytest.mark.asyncio
async def test_silent_initial_values_and_alerts_for_real_changes(fetcher):
    async def lookup(method, url, job, **kwargs):
        assert (method, url, job) == ("GET", "https://api.public.bitpanda.com/v1/margin/leverage-multipliers", "margin")
        assert kwargs["headers"] == {"x-api-key": "test-key"}
        assert kwargs["request_session"] is fetcher.official_api_session
        assert kwargs["allow_redirects"] is False
        assert kwargs["public_read"] is True
        assert kwargs["params"]["direction"] == "LONG"
        pid = kwargs["params"]["margin_asset_id"]
        return {
            BTC: leverage_payload(BTC, [1.2, 2, 2.5]),
            NVDA: leverage_payload(NVDA, [1.2, 20, 2]),
            ETH: PUBLIC_ASSET_UNSUPPORTED,
        }[pid]

    fetcher._request_json = AsyncMock(side_effect=lookup)
    await fetcher.fetch_margin()

    db = fetcher_module.Database
    updates = db.upsert_assets_batch.call_args.args[0]
    assert {row["pid"]: row["updates"] for row in updates} == {
        BTC: {"max_leverage": 2.5},
        NVDA: {"is_margin_enabled": True, "max_leverage": 20},
        ETH: {"is_margin_enabled": False, "max_leverage": 0},
    }
    notifications = {n["component_name"]: n["new_status"] for n in db.enqueue_notifications_batch.call_args.args[0]}
    assert notifications == {
        "BTC (BTC)": {"margin": {"old": 10, "new": 2.5}},
        "ETH (ETH)": {"margin_enabled": {"old": True, "new": False}, "margin": {"old": 5, "new": 0}},
    }
    assert all(attempt is not None and check == attempt for _, attempt, check in db.record_margin_poll_attempts.call_args.args[0])
    db.update_fetcher_status.assert_called_once_with("margin", conn="transaction-connection")
    fetcher._notify_fetcher_error.assert_not_called()


@pytest.mark.parametrize("response", [None, leverage_payload(BTC, []), leverage_payload(ETH, [False]), {"data": {}}])
@pytest.mark.asyncio
async def test_margin_keeps_previous_value_for_failed_lookup(fetcher, response):
    fetcher._request_json = AsyncMock(side_effect=[leverage_payload(BTC, [10]), response, leverage_payload(NVDA, [20])])
    await fetcher.fetch_margin()

    db = fetcher_module.Database
    assert db.upsert_assets_batch.call_args.args[0] == [
        {"pid": NVDA, "updates": {"is_margin_enabled": True, "max_leverage": 20}},
    ]
    attempts = {pid: checked for pid, _, checked in db.record_margin_poll_attempts.call_args.args[0]}
    assert attempts[ETH] is None and attempts[BTC] is not None and attempts[NVDA] is not None
    db.enqueue_notifications_batch.assert_not_called()
    db.update_fetcher_status.assert_not_called()
    fetcher._notify_fetcher_error.assert_called_once()


@pytest.mark.asyncio
async def test_alerts_when_discovery_finds_new_support_after_baseline(fetcher):
    db = fetcher_module.Database
    db.get_margin_poll_candidates.return_value = [asset(NVDA, "NVDA", 0, datetime.now(timezone.utc) - timedelta(days=1))]
    fetcher._request_json = AsyncMock(return_value=leverage_payload(NVDA, [1.5]))
    await fetcher.fetch_margin()
    notifications = db.enqueue_notifications_batch.call_args.args[0]
    assert notifications[0]["new_status"] == {
        "margin_enabled": {"old": False, "new": True},
        "margin": {"old": 0, "new": 1.5},
    }


def test_select_margin_poll_assets_bounds_known_and_discovery_independently(monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(fetcher_module, "MARGIN_ACTIVE_BATCH_SIZE", 1)
    monkeypatch.setattr(fetcher_module, "MARGIN_DISCOVERY_BATCH_SIZE", 2)
    rows = [
        asset("unknown-1", "U1"),
        asset("active-old", "A1", 5, now - timedelta(days=1)),
        asset("unknown-old", "U2", 0, now - timedelta(days=1)),
        asset("active-due", "A2", 5, now - timedelta(minutes=15)),
        asset("unknown-recent", "U3", 0, now - timedelta(hours=1)),
        asset("active-recent", "A3", 5, now - timedelta(minutes=14)),
        asset("unknown-failed", "U4", 0, now - timedelta(minutes=15)) | {"last_success_at": None},
    ]
    chosen = BitpandaFetcher._select_margin_poll_assets(rows, now)
    assert [row["pid"] for row in chosen] == ["active-old", "unknown-1", "unknown-old"]
    monkeypatch.setattr(fetcher_module, "MARGIN_DISCOVERY_BATCH_SIZE", 100)
    assert BitpandaFetcher._select_margin_poll_assets(rows, now)[-1]["pid"] == "unknown-failed"


@pytest.mark.parametrize("status, code, expected", [
    (422, "margin_asset_not_supported", PUBLIC_ASSET_UNSUPPORTED),
    (404, "margin_asset_not_found", PUBLIC_ASSET_UNSUPPORTED),
    (404, "crypto_asset_not_found", None),
    (422, "unsupported_direction", None),
    (401, "margin_asset_not_supported", None),
])
@pytest.mark.asyncio
async def test_request_json_only_recognizes_expected_asset_error_codes(fetcher, status, code, expected):
    class Response:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def text(self):
            return json.dumps({"error": {"code": code}})

    response = Response()
    response.status = status
    session = SimpleNamespace(request=Mock(return_value=response))
    result = await fetcher._request_json(
        "GET", fetcher.MARGIN_URL, "margin", request_session=session,
        expected_asset_errors=fetcher_module.MARGIN_UNSUPPORTED_ERRORS, report_result=False,
    )
    assert result is expected
    session.request.assert_called_once()
    fetcher._notify_fetcher_error.assert_not_called()


@pytest.mark.asyncio
async def test_public_asset_lookup_honors_retry_after(fetcher, monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr(fetcher_module.asyncio, "sleep", sleep)
    fetcher.request_max_attempts = 2
    fetcher._pace_public_read = AsyncMock()
    fetcher.request_backoff_seconds = 1

    limited = AsyncMock()
    limited.__aenter__.return_value = limited
    limited.status = 429
    limited.headers = {"Retry-After": "3"}
    limited.text.return_value = '{"error":{"code":"too_many_requests"}}'
    success = AsyncMock()
    success.__aenter__.return_value = success
    success.status = 200
    success.json.return_value = leverage_payload(BTC, [10])
    session = SimpleNamespace(request=Mock(side_effect=[limited, success]))

    assert await fetcher._request_json(
        "GET", fetcher.MARGIN_URL, "margin", request_session=session,
        expected_asset_errors=fetcher_module.MARGIN_UNSUPPORTED_ERRORS, report_result=False, public_read=True,
    ) == leverage_payload(BTC, [10])
    sleep.assert_awaited_once_with(3)
    assert fetcher._pace_public_read.await_count == 2  # Including the retry.
    assert fetcher._next_public_asset_request >= fetcher_module.time.monotonic() + 2
    fetcher._notify_fetcher_error.assert_not_called()
