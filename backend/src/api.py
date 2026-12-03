from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from typing import Any, List, Optional
from pydantic import BaseModel
from datetime import datetime, date, timezone
from contextlib import asynccontextmanager
from collections import deque
from threading import Lock
import asyncio
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import hashlib
import hmac
import time
from decimal import Decimal, InvalidOperation

import aiohttp

from db import Database
from utils import convert_to_readable_timestamp

# Setup Logger
logger = logging.getLogger("api")
logger.setLevel(logging.INFO)
os.makedirs("logs", exist_ok=True)
file_handler = RotatingFileHandler("logs/api.log", maxBytes=10*1024*1024, backupCount=5)
file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
logger.addHandler(file_handler)


class ApiLatencyTracker:
    def __init__(self, tracked_paths: set[str], window_size: int = 1000, log_every: int = 100):
        self.tracked_paths = set(tracked_paths)
        self.window_size = max(10, int(window_size))
        self.log_every = max(1, int(log_every))
        self._durations = {path: deque(maxlen=self.window_size) for path in self.tracked_paths}
        self._totals = {path: 0 for path in self.tracked_paths}
        self._errors = {path: 0 for path in self.tracked_paths}
        self._since_last_log = {path: 0 for path in self.tracked_paths}
        self._lock = Lock()

    @staticmethod
    def _percentile(values: list[float], percentile: float) -> float:
        if not values:
            return 0.0

        sorted_values = sorted(values)
        if percentile <= 0:
            return sorted_values[0]
        if percentile >= 100:
            return sorted_values[-1]

        rank = (percentile / 100.0) * (len(sorted_values) - 1)
        lower = int(rank)
        upper = min(lower + 1, len(sorted_values) - 1)
        if lower == upper:
            return float(sorted_values[lower])

        fraction = rank - lower
        return float(sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * fraction)

    def should_track(self, method: str, path: str) -> bool:
        return method.upper() == "GET" and path in self.tracked_paths

    def record(self, path: str, status_code: int, duration_ms: float):
        samples = None
        p50_ms = p95_ms = error_rate = 0.0
        total = errors = 0

        with self._lock:
            if path not in self._durations:
                return

            self._durations[path].append(duration_ms)
            self._totals[path] += 1
            if status_code >= 500:
                self._errors[path] += 1
            self._since_last_log[path] += 1

            logger.debug("api_latency endpoint=%s status=%s duration_ms=%.2f", path, status_code, duration_ms)

            if self._since_last_log[path] < self.log_every:
                return

            self._since_last_log[path] = 0
            samples = list(self._durations[path])
            p50_ms = self._percentile(samples, 50)
            p95_ms = self._percentile(samples, 95)
            total = self._totals[path]
            errors = self._errors[path]
            error_rate = (errors / total) * 100 if total else 0.0

        logger.info(
            "api_latency_summary endpoint=%s samples=%s p50_ms=%.2f p95_ms=%.2f total=%s errors=%s error_rate=%.2f%%",
            path,
            len(samples or []),
            p50_ms,
            p95_ms,
            total,
            errors,
            error_rate,
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    Database.initialize()
    Database.ensure_pinned_ohlc_assets(PINNED_OHLC_ASSET_PIDS, quote=SUPPORTED_OHLC_QUOTE)
    try:
        yield
    finally:
        Database.close()

app = FastAPI(title="Bitpanda Status API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "OPTIONS"],
    allow_headers=["Accept", "Content-Type"],
    max_age=3600,
)

LATENCY_TRACKER = ApiLatencyTracker(
    tracked_paths={"/api/settings", "/api/status", "/api/updates"},
    window_size=1000,
    log_every=100,
)


@app.middleware("http")
async def measure_api_latency(request: Request, call_next):
    path = request.url.path
    if not LATENCY_TRACKER.should_track(request.method, path):
        return await call_next(request)

    started_at = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    except Exception:
        status_code = 500
        raise
    finally:
        duration_ms = (time.perf_counter() - started_at) * 1000
        LATENCY_TRACKER.record(path, status_code, duration_ms)


WEBHOOK_TOKEN = os.getenv("WEBHOOK_TOKEN")
STATUSPAGE_PAGE_ID = os.getenv("STATUSPAGE_PAGE_ID")
BITPANDA_OHLC_URL_TEMPLATE = "https://api.bitpanda.com/v3/ohlc/{pid}/{quote}/year"
SUPPORTED_OHLC_QUOTE = "eur"
OHLC_REFRESH_TTL_SECONDS = 6 * 60 * 60
PINNED_OHLC_ASSET_PIDS = [
    "1f051b7c-5980-6dda-9d3d-cf107d8d4bfb",  # VSN
    "b86c034b-efe3-11eb-b56f-0691764446a7",  # BTC
    "b86c113a-efe3-11eb-b56f-0691764446a7",  # ETH
    "1f0f1320-ec88-67f4-a683-4d0158d3ebe9",  # SXR8
    "b86c88d4-efe3-11eb-b56f-0691764446a7",  # XAU
]

def _internal_error(log_context: str) -> HTTPException:
    logger.exception(log_context)
    return HTTPException(status_code=500, detail="Internal server error")

def _decimal_text(value: Any) -> str:
    if value is None:
        raise ValueError("Missing decimal value")

    try:
        decimal_value = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid decimal value: {value}") from exc

    if not decimal_value.is_finite() or decimal_value <= 0:
        raise ValueError(f"Invalid non-positive decimal value: {value}")

    return format(decimal_value, "f")


def _parse_bitpanda_ohlc_candles(payload: dict) -> list[dict]:
    candles = []
    entries = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return candles

    for entry in entries:
        attributes = entry.get("attributes") if isinstance(entry, dict) else None
        time_info = attributes.get("time") if isinstance(attributes, dict) else None
        if not isinstance(time_info, dict):
            continue

        try:
            unix = int(str(time_info.get("unix") or ""))
            candle_time = datetime.fromtimestamp(unix, tz=timezone.utc)
            candles.append({
                "candle_date": candle_time.date(),
                "candle_time": candle_time,
                "open": _decimal_text(attributes.get("open")),
                "high": _decimal_text(attributes.get("high")),
                "low": _decimal_text(attributes.get("low")),
                "close": _decimal_text(attributes.get("close")),
                "source": "bitpanda",
            })
        except (OverflowError, TypeError, ValueError):
            continue

    return candles


async def _fetch_bitpanda_ohlc(pid: str, quote: str) -> tuple[list[dict], str | None]:
    url = BITPANDA_OHLC_URL_TEMPLATE.format(pid=pid, quote=quote)
    timeout = aiohttp.ClientTimeout(total=20, connect=5, sock_read=15)

    try:
        async with aiohttp.ClientSession(timeout=timeout) as http_session:
            async with http_session.get(url, headers={"accept": "application/json"}) as response:
                if response.status < 200 or response.status >= 300:
                    body = await response.text()
                    return [], f"Bitpanda OHLC HTTP {response.status}: {body[:500]}"

                payload = await response.json()
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        return [], f"Bitpanda OHLC request failed: {type(exc).__name__}: {exc}"

    candles = _parse_bitpanda_ohlc_candles(payload)
    if not candles:
        return [], "Bitpanda OHLC response contained no usable candles"

    return candles, None


def _format_ohlc_rows(rows) -> dict:
    data = []
    for row in rows or []:
        candle_time = row.get("candle_time")
        if isinstance(candle_time, datetime):
            if candle_time.tzinfo is None:
                candle_time = candle_time.replace(tzinfo=timezone.utc)
            unix = int(candle_time.timestamp())
            date_iso8601 = candle_time.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        else:
            candle_date = row.get("candle_date")
            if isinstance(candle_date, date):
                fallback_time = datetime(candle_date.year, candle_date.month, candle_date.day, tzinfo=timezone.utc)
                unix = int(fallback_time.timestamp())
                date_iso8601 = fallback_time.isoformat().replace("+00:00", "Z")
            else:
                continue

        data.append({
            "type": "candle",
            "attributes": {
                "open": str(row.get("open")),
                "high": str(row.get("high")),
                "low": str(row.get("low")),
                "close": str(row.get("close")),
                "time": {
                    "date_iso8601": date_iso8601,
                    "unix": str(unix),
                },
            },
        })

    return {"data": data}


def _should_refresh_ohlc(rows, tracking) -> bool:
    if not rows:
        return True

    now = datetime.now(timezone.utc)
    last_refreshed_at = tracking.get("last_refreshed_at") if tracking else None
    if isinstance(last_refreshed_at, datetime):
        if last_refreshed_at.tzinfo is None:
            last_refreshed_at = last_refreshed_at.replace(tzinfo=timezone.utc)
        if (now - last_refreshed_at).total_seconds() < OHLC_REFRESH_TTL_SECONDS:
            return False

    latest_date = rows[-1].get("candle_date")
    if isinstance(latest_date, datetime):
        latest_date = latest_date.date()

    return isinstance(latest_date, date) and latest_date < now.date()


def _build_webhook_event_key(payload: dict) -> str:
    if isinstance(payload.get("component_update"), dict):
        update_id = payload["component_update"].get("id")
        if update_id:
            return f"component_update:{update_id}"

    if isinstance(payload.get("incident"), dict):
        incident = payload["incident"]
        incident_updated_at = incident.get("updated_at")

        updates = incident.get("incident_updates") or []
        if updates and isinstance(updates[0], dict):
            update = updates[0]
            update_id = update.get("id")
            update_updated_at = update.get("updated_at") or incident_updated_at
            if update_id and update_updated_at:
                return f"incident_update:{update_id}:{update_updated_at}"
            if update_id:
                return f"incident_update:{update_id}"

        incident_id = incident.get("id")
        if incident_id and incident_updated_at:
            return f"incident:{incident_id}:{incident_updated_at}"
        if incident_id:
            return f"incident:{incident_id}"

    if isinstance(payload.get("component"), dict):
        component = payload["component"]
        component_id = component.get("id")
        updated_at = component.get("updated_at")
        if component_id and updated_at:
            return f"component:{component_id}:{updated_at}"
        if component_id:
            return f"component:{component_id}"

    payload_dump = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(payload_dump.encode("utf-8")).hexdigest()
    return f"payload:{digest}"

# Models for response
class SettingsNetworkItem(BaseModel):
    id: str
    name: str
    logo_dark: Optional[str] = None
    is_deposit_allowed: Optional[bool] = None
    is_withdraw_allowed: Optional[bool] = None
    is_operational: Optional[bool] = None
    free_deposit_min_threshold: Optional[str] = None
    wallet_deposit_fee: Optional[str] = None
    minimum_deposit_amount: Optional[str] = None
    wallet_withdrawal_fee: Optional[str] = None
    minimum_withdrawal_amount: Optional[str] = None
    max_withdrawal_amount: Optional[str] = None
    max_withdrawal_amount_24h: Optional[str] = None
    is_default: Optional[bool] = None

class AssetSettings(BaseModel):
    pid: str
    name: str
    symbol: str
    asset_type: Optional[str]
    asset_group: Optional[str]
    buy_active: Optional[bool] = None
    sell_active: Optional[bool] = None
    withdraw_active: Optional[bool] = None
    deposit_active: Optional[bool] = None
    limit_order_enabled: Optional[bool] = None
    is_maintenance: Optional[bool] = None
    is_stakeable: Optional[bool] = None
    staking_interest: Optional[float] = None
    max_leverage: Optional[int | float] = None
    is_fusion_enabled: Optional[bool] = None
    networks: Optional[List[SettingsNetworkItem]] = None

class ComponentUpdate(BaseModel):
    id: int
    component_name: str
    new_status: dict
    description: Optional[dict]
    changed_at: datetime

class FetcherStatus(BaseModel):
    fetcher_name: str
    last_success_at: datetime

class NetworkItem(BaseModel):
    id: str
    name: str
    logo_dark: Optional[str] = None
    is_deposit_allowed: bool
    is_withdraw_allowed: bool
    is_operational: bool
    free_deposit_min_threshold: Optional[str] = None
    wallet_deposit_fee: Optional[str] = None
    minimum_deposit_amount: Optional[str] = None
    wallet_withdrawal_fee: Optional[str] = None
    minimum_withdrawal_amount: Optional[str] = None
    max_withdrawal_amount: Optional[str] = None
    max_withdrawal_amount_24h: Optional[str] = None
    is_default: Optional[bool] = None

class AssetNetworks(BaseModel):
    pid: str
    name: str
    symbol: str
    networks: List[NetworkItem]

@app.get("/api/broker-catalog")
@app.get("/internal/broker-catalog", include_in_schema=False)
async def get_internal_broker_catalog():
    """Minimal buy-active Broker catalogue for loopback service consumers."""
    try:
        assets = []
        for row in Database.get_broker_catalog():
            item = dict(row)
            if not item.get("isin"):
                item.pop("isin", None)
            assets.append(item)
        return {"assets": assets}
    except Exception:
        raise _internal_error("Internal Broker catalogue API error")

@app.get("/internal/ohlc/{pid}")
async def get_internal_ohlc(
    pid: str,
    quote: str = Query(default=SUPPORTED_OHLC_QUOTE),
    days: Optional[int] = Query(default=None, ge=1),
):
    normalized_pid = pid.strip()
    normalized_quote = quote.strip().lower()

    if not normalized_pid:
        raise HTTPException(status_code=400, detail="Missing asset pid")
    if normalized_quote != SUPPORTED_OHLC_QUOTE:
        raise HTTPException(status_code=400, detail="Only EUR OHLC history is supported")

    try:
        asset = Database.get_asset_by_pid(normalized_pid)
        if not asset:
            raise HTTPException(status_code=404, detail="Asset not found")

        Database.mark_asset_ohlc_requested(normalized_pid, normalized_quote)
        rows = Database.get_asset_ohlc_daily(normalized_pid, normalized_quote, days=days)
        tracking = Database.get_asset_ohlc_tracking(normalized_pid, normalized_quote)

        if _should_refresh_ohlc(rows, tracking):
            candles, error = await _fetch_bitpanda_ohlc(normalized_pid, normalized_quote)
            if error:
                Database.mark_asset_ohlc_refreshed(normalized_pid, normalized_quote, error=error)
                if not rows:
                    raise HTTPException(status_code=502, detail="OHLC history unavailable")
            else:
                Database.upsert_asset_ohlc_daily(normalized_pid, normalized_quote, candles)
                Database.mark_asset_ohlc_refreshed(normalized_pid, normalized_quote)
                rows = Database.get_asset_ohlc_daily(normalized_pid, normalized_quote, days=days)

        return _format_ohlc_rows(rows)
    except HTTPException:
        raise
    except Exception:
        raise _internal_error("Internal OHLC API error")

@app.get("/api/settings", response_model=List[AssetSettings], response_model_exclude_none=True)
async def get_settings():
    try:
        data = Database.get_all_assets()
        response = []
        bool_fields = [
            "buy_active",
            "sell_active",
            "withdraw_active",
            "deposit_active",
            "limit_order_enabled",
            "is_maintenance",
            "is_stakeable",
            "is_fusion_enabled",
        ]

        def _has_non_zero_numeric(value) -> bool:
            if value is None:
                return False
            text = str(value).strip()
            if text == "":
                return False
            try:
                return float(text) != 0
            except (TypeError, ValueError):
                return True

        pids = [row["pid"] for row in data if row.get("pid")]
        networks_map = Database.get_networks_map_for_assets(pids)

        for row in data:
            item = {
                "pid": row["pid"],
                "name": row["name"],
                "symbol": row["symbol"],
                "asset_type": row.get("asset_type"),
                "asset_group": row.get("asset_group"),
            }
            for field in bool_fields:
                if row.get(field):
                    item[field] = True

            staking_interest = float(row.get("staking_interest") or 0)
            if staking_interest > 0:
                item["staking_interest"] = staking_interest

            try:
                max_leverage = Decimal(str(row.get("max_leverage") or 0))
            except InvalidOperation:
                max_leverage = Decimal(0)
            if max_leverage.is_finite() and max_leverage > 0:
                integer = int(max_leverage)
                item["max_leverage"] = integer if max_leverage == integer else float(max_leverage)

            network_rows = networks_map.get(row["pid"]) or []
            if network_rows:
                networks_payload = []
                for network_row in network_rows:
                    network_item = {
                        "id": network_row["id"],
                        "name": network_row.get("name") or network_row["id"],
                    }

                    if network_row.get("logo_dark"):
                        network_item["logo_dark"] = network_row["logo_dark"]

                    for bool_field in ("is_deposit_allowed", "is_withdraw_allowed", "is_operational", "is_default"):
                        if network_row.get(bool_field):
                            network_item[bool_field] = True

                    for amount_field in [
                        "free_deposit_min_threshold",
                        "wallet_deposit_fee",
                        "minimum_deposit_amount",
                        "wallet_withdrawal_fee",
                        "minimum_withdrawal_amount",
                    ]:
                        raw_value = network_row.get(amount_field)
                        if _has_non_zero_numeric(raw_value):
                            network_item[amount_field] = str(raw_value)

                    # Unlike fees and minimums, a zero cap means "unlimited".
                    for cap_field in ("max_withdrawal_amount", "max_withdrawal_amount_24h"):
                        raw_cap = network_row.get(cap_field)
                        if raw_cap is None:
                            continue
                        cap_text = str(raw_cap)
                        try:
                            cap = Decimal(cap_text)
                        except InvalidOperation:
                            continue
                        if cap.is_finite() and cap >= 0:
                            network_item[cap_field] = "0" if cap.is_zero() else cap_text

                    networks_payload.append(network_item)

                if networks_payload:
                    item["networks"] = networks_payload

            response.append(item)
        return response
    except HTTPException:
        raise
    except Exception:
        raise _internal_error("Settings API error")

@app.get("/api/status", response_model=List[FetcherStatus])
async def get_fetcher_status():
    try:
        return Database.get_fetcher_status()
    except HTTPException:
        raise
    except Exception:
        raise _internal_error("Status API error")

@app.get("/api/updates", response_model=List[ComponentUpdate])
async def get_updates(limit: int = 1000):
    try:
        data = Database.get_recent_updates(limit)
        formatted = []
        for row in data:
            formatted.append({
                "id": row['id'],
                "component_name": row['component_name'],
                "new_status": json.loads(row['new_status']) if isinstance(row['new_status'], str) else row['new_status'],
                "description": json.loads(row['description']) if isinstance(row['description'], str) else row['description'],
                "changed_at": row['changed_at']
            })
        return formatted
    except HTTPException:
        raise
    except Exception:
        raise _internal_error("Updates API error")

@app.get("/api/networks", response_model=List[AssetNetworks])
async def get_networks():
    try:
        return Database.get_assets_with_networks()
    except HTTPException:
        raise
    except Exception:
        raise _internal_error("Networks API error")

@app.get("/api/networks/{pid}", response_model=AssetNetworks)
async def get_networks_for_asset(pid: str):
    try:
        data = Database.get_networks_for_asset(pid)
        if not data:
            raise HTTPException(status_code=404, detail="Asset not found")
        return data
    except HTTPException:
        raise
    except Exception:
        raise _internal_error("Networks by pid API error")

@app.post("/api/webhook/{webhook_token}")
async def handle_webhook(webhook_token: str, payload: dict, notification_source: Optional[str] = None):
    try:
        if not WEBHOOK_TOKEN or not hmac.compare_digest(webhook_token, WEBHOOK_TOKEN):
            raise HTTPException(status_code=404, detail="Not found")

        page_id = (payload.get("page") or {}).get("id")
        if page_id != STATUSPAGE_PAGE_ID:
            logger.warning(f"Webhook rejected due to page id mismatch: {page_id}")
            raise HTTPException(status_code=400, detail="Invalid page id")

        event_key = _build_webhook_event_key(payload)
        logger.info(f"Received webhook event: {json.dumps(payload)}")
        if not Database.register_webhook_event(event_key):
            logger.info(f"Duplicate webhook ignored: {event_key}")
            return {"status": "duplicate"}

        data = payload.copy()
        
        if 'component' in data:
            c = data['component']
            c['created_at'] = convert_to_readable_timestamp(c.get('created_at'))
            c['updated_at'] = convert_to_readable_timestamp(c.get('updated_at'))
        if 'incident' in data:
            inc = data['incident']
            inc['created_at'] = convert_to_readable_timestamp(inc.get('created_at'))
            inc['updated_at'] = convert_to_readable_timestamp(inc.get('updated_at'))
            inc['scheduled_for'] = convert_to_readable_timestamp(inc.get('scheduled_for'))
            inc['scheduled_until'] = convert_to_readable_timestamp(inc.get('scheduled_until'))
            for u in inc.get('incident_updates', []):
                u['created_at'] = convert_to_readable_timestamp(u.get('created_at'))

        component_name, new_status, description = "Unknown", {}, {}

        if 'component' in data and 'component_update' in data:
            component_name = data['component'].get('name', 'Unknown')
            new_status = {"status": data['component_update'].get('new_status')}
            description = {
                "body": data['component'].get('description'),
                "old_status": data['component_update'].get('old_status')
            }
        elif 'incident' in data:
            inc = data['incident']
            component_name = inc.get('name', 'Incident')
            new_status = {"status": inc.get('status')}
            updates = inc.get('incident_updates', [])
            latest_body = updates[0].get('body') if updates else ""
            description = {
                "body": latest_body,
                "shortlink": inc.get('shortlink'),
                "impact": inc.get('impact'),
                "scheduled_for": inc.get('scheduled_for'),
                "scheduled_until": inc.get('scheduled_until'),
                "affected_components": [c.get('name') for c in inc.get('components', [])],
                "incident_id": inc.get('id'),
                "incident_update_id": updates[0].get('id') if updates else None
            }

        source = "api"
        if notification_source and notification_source.strip().lower() == "test":
            source = "test"

        if source != "test":
            Database.store_update(component_name, new_status, description)
        else:
            logger.info("Test webhook received; skipping component_updates write.")

        Database.enqueue_notification(component_name, new_status, description, source=source)
        return {"status": "ok"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Webhook error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Internal error")
