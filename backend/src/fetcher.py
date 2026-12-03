import asyncio
import aiohttp
import logging
import json
import os
import time
import re
import hashlib
import psycopg2
import psycopg2.extras
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import NAMESPACE_URL, uuid5
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from db import Database
from config import config

logger = logging.getLogger("fetcher")

# Setup Logger
logger.setLevel(logging.DEBUG)
os.makedirs("logs", exist_ok=True)
from logging.handlers import RotatingFileHandler
file_handler = RotatingFileHandler("logs/fetcher.log", maxBytes=10*1024*1024, backupCount=5)
file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
logger.addHandler(file_handler)
stream_handler = logging.StreamHandler()
stream_handler.setFormatter(logging.Formatter('%(levelname)s: %(message)s'))
logger.addHandler(stream_handler)

PINNED_OHLC_ASSET_PIDS = [
    "1f051b7c-5980-6dda-9d3d-cf107d8d4bfb",  # VSN
    "b86c034b-efe3-11eb-b56f-0691764446a7",  # BTC
    "b86c113a-efe3-11eb-b56f-0691764446a7",  # ETH
    "1f0f1320-ec88-67f4-a683-4d0158d3ebe9",  # SXR8
    "b86c88d4-efe3-11eb-b56f-0691764446a7",  # XAU
]
SUPPORTED_OHLC_QUOTE = "eur"
OHLC_REQUESTS_PER_SECOND = 2
OHLC_REFRESH_LIMIT = 1000
OHLC_RECENT_DAYS = 90
BROKER_ASSETS_PAGE_SIZE = 100
BROKER_ASSETS_MIN_SNAPSHOT_SIZE = 10000
BROKER_ASSETS_PAGE_DELAY_SECONDS = 0.12
PUBLIC_ASSET_REQUEST_SPACING_SECONDS = 0.125  # Shared across Bitpanda Public API reads
PUBLIC_ASSET_CONCURRENCY = 8  # Per sweep
MARGIN_ACTIVE_REFRESH_SECONDS = 15 * 60
MARGIN_DISCOVERY_REFRESH_SECONDS = 24 * 60 * 60
MARGIN_ACTIVE_BATCH_SIZE = 100  # Per minute
MARGIN_DISCOVERY_BATCH_SIZE = 10  # Per minute
PUBLIC_ASSET_UNSUPPORTED = object()
MARGIN_UNSUPPORTED_ERRORS = {404: "margin_asset_not_found", 422: "margin_asset_not_supported"}
NETWORKS_UNSUPPORTED_ERRORS = {404: "crypto_asset_not_found"}
NETWORK_AMOUNT_FIELDS = {
    "free_deposit_min_threshold": "min_fee_free_deposit_amount",
    "wallet_deposit_fee": "deposit_fee",
    "minimum_deposit_amount": "min_deposit_amount",
    "wallet_withdrawal_fee": "withdrawal_fee",
    "minimum_withdrawal_amount": "min_withdrawal_amount",
    "max_withdrawal_amount": "max_withdrawal_amount",
    "max_withdrawal_amount_24h": "max_withdrawal_amount_24h",
}
NETWORK_FLAG_FIELDS = ("is_deposit_allowed", "is_withdraw_allowed", "is_operational", "is_default")
STATUSPAGE_INCIDENTS_URL = "https://status.bitpanda.com/api/v2/incidents.json"
STATUSPAGE_INCIDENT_URL = "https://status.bitpanda.com/api/v2/incidents/{incident_id}.json"
STATUSPAGE_INCIDENT_NOT_FOUND = object()
STATUSPAGE_ACTIVE_STATUSES = {"investigating", "identified", "monitoring", "scheduled", "in_progress", "in progress", "verifying"}
STATUSPAGE_NEW_INCIDENT_MAX_AGE_SECONDS = 24 * 60 * 60
STATUSPAGE_NOTIFICATION_MAX_AGE_SECONDS = 15 * 60

class BitpandaFetcher:
    def __init__(self):
        scheduler_defaults = {
            "max_instances": config.scheduler.max_instances,
            "coalesce": config.scheduler.coalesce,
            "misfire_grace_time": config.scheduler.misfire_grace_time,
        }
        self.scheduler = AsyncIOScheduler(job_defaults=scheduler_defaults)
        self.session = None
        self.official_api_session = None
        self.access_token = os.getenv("BITPANDA_ACCESS_TOKEN")
        self.broker_api_key = os.getenv("BITPANDA_API_KEY")
        self.fusion_api_key = os.getenv("FUSION_API_KEY")

        network = config.fetcher_network
        self.request_timeout = aiohttp.ClientTimeout(
            total=network.timeout_total,
            connect=network.timeout_connect,
            sock_read=network.timeout_sock_read,
        )
        self.request_max_attempts = max(1, int(network.max_attempts))
        self.request_backoff_seconds = max(0.0, float(network.backoff_seconds))
        self.error_alert_cooldown_seconds = max(0.0, float(network.error_alert_cooldown_seconds))
        self.recovery_alerts_enabled = bool(network.recovery_alerts_enabled)
        self._fetcher_alert_state = {}
        self._public_asset_pace_lock = asyncio.Lock()
        self._next_public_asset_request = 0.0

        self.SETTINGS_URL = "https://api.bitpanda.com/v1/assets/settings"
        self.EARN_CONFIGS_URL = "https://api.public.bitpanda.com/v1/earn/configs"
        self.BROKER_ASSETS_URL = "https://api.public.bitpanda.com/v1/assets"
        self.MARGIN_URL = "https://api.public.bitpanda.com/v1/margin/leverage-multipliers"
        self.FUSION_PAIRS_URL = "https://api.fusion.bitpanda.com/v1/pairs"
        self.NETWORKS_URL = "https://api.public.bitpanda.com/v1/crypto-networks"
        self.OHLC_URL_TEMPLATE = "https://api.bitpanda.com/v3/ohlc/{pid}/{quote}/year"
        self.STATUSPAGE_INCIDENTS_URL = STATUSPAGE_INCIDENTS_URL

    async def start(self):
        Database.initialize()
        self.base_headers = {
            "accept": "application/json, text/plain, */*",
            "accept-language": "deu",
            "access-token": self.access_token or "",
            "content-type": "application/json",
            "x-bitpanda-app-web": "web5.16.0",
            "x-currency": "EUR",
            "Referer": "https://web.bitpanda.com/",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        }
        self.session = aiohttp.ClientSession(headers=self.base_headers, timeout=self.request_timeout)
        # Official Fusion/Public APIs use x-api-key authentication. Keep them on a
        # session without the legacy access-token header, which Fusion rejects.
        self.official_api_session = aiohttp.ClientSession(timeout=self.request_timeout)
        
        # Schedule only enabled polling tasks
        job_specs = [
            ("settings", self.fetch_settings, config.fetchers.settings, config.intervals.settings),
            ("staking", self.fetch_staking, config.fetchers.staking, config.intervals.staking),
            ("margin", self.fetch_margin, config.fetchers.margin, config.intervals.margin),
            ("fusion", self.fetch_fusion, config.fetchers.fusion_api, config.intervals.fusion),
            ("broker_assets", self.fetch_broker_assets, config.fetchers.broker_assets, config.intervals.broker_assets),
            ("networks", self.fetch_networks, config.fetchers.networks, config.intervals.networks),
            ("ohlc_history", self.fetch_ohlc_history, config.fetchers.ohlc_history, config.intervals.ohlc_history),
            (
                "statuspage_reconciliation",
                self.fetch_statuspage_incidents,
                config.fetchers.statuspage_reconciliation,
                config.intervals.statuspage_reconciliation,
            ),
        ]

        enabled_jobs = 0
        for job_name, job_func, enabled, interval_seconds in job_specs:
            if not enabled:
                logger.info("scheduler_job_skipped job=%s reason=disabled", job_name)
                continue

            self.scheduler.add_job(job_func, "interval", seconds=interval_seconds)
            enabled_jobs += 1
            logger.info("scheduler_job_registered job=%s interval_s=%s", job_name, interval_seconds)

        self.scheduler.start()
        logger.info("Fetcher scheduler started with %s enabled jobs.", enabled_jobs)

        try:
            while True: await asyncio.sleep(3600)
        except (KeyboardInterrupt, SystemExit, asyncio.CancelledError):
            await self.stop()

    async def stop(self):
        self.scheduler.shutdown()
        if self.session: await self.session.close()
        if self.official_api_session: await self.official_api_session.close()
        Database.close()
        logger.info("Fetcher stopped.")

    def _notify_fetcher_error(self, fetcher_name: str, url: str, error_message: str):
        error_short = (error_message or "Unknown error").strip()
        if len(error_short) > 500:
            error_short = error_short[:500] + "..."

        state = self._fetcher_alert_state.setdefault(
            fetcher_name,
            {
                "in_error": False,
                "last_error_signature": None,
                "last_alert_at": None,
            },
        )

        error_signature = f"{url}|{error_short}"
        now = time.monotonic()
        should_alert = (not state.get("in_error")) or (state.get("last_error_signature") != error_signature)

        if not should_alert:
            if self.error_alert_cooldown_seconds <= 0:
                should_alert = True
            else:
                last_alert_at = state.get("last_alert_at")
                should_alert = (
                    last_alert_at is None
                    or (now - float(last_alert_at)) >= self.error_alert_cooldown_seconds
                )

        state["in_error"] = True
        state["last_error_signature"] = error_signature

        if should_alert:
            message = (
                f"{fetcher_name} request failed after retry.\n"
                f"URL: {url}\n"
                f"Error: {error_short}"
            )
            Database.enqueue_notification(
                f"Fetcher: {fetcher_name}",
                {"status": "error"},
                {"message": message},
                source="test",
            )
            state["last_alert_at"] = now
            logger.error(f"{fetcher_name} request failed after retry: {error_short}")
            return

        remaining = 0.0
        last_alert_at = state.get("last_alert_at")
        if last_alert_at is not None and self.error_alert_cooldown_seconds > 0:
            elapsed = now - float(last_alert_at)
            remaining = max(0.0, self.error_alert_cooldown_seconds - elapsed)

        logger.warning(
            f"{fetcher_name} request failed after retry (alert suppressed, cooldown {self.error_alert_cooldown_seconds:.0f}s, "
            f"{remaining:.0f}s remaining): {error_short}"
        )

    def _notify_fetcher_recovered(self, fetcher_name: str, url: str):
        state = self._fetcher_alert_state.get(fetcher_name)
        if not state or not state.get("in_error"):
            return

        state["in_error"] = False
        if not self.recovery_alerts_enabled:
            logger.info(f"{fetcher_name} request recovered (recovery alert disabled)")
            return

        message = (
            f"{fetcher_name} request recovered.\n"
            f"URL: {url}"
        )
        Database.enqueue_notification(
            f"Fetcher: {fetcher_name}",
            {"status": "recovered"},
            {"message": message},
            source="test",
        )
        logger.info(f"{fetcher_name} request recovered")

    def _sanitize_log_value(self, value):
        if value is None:
            return "-"

        text = str(value).strip().replace("\n", "\\n").replace("\r", "\\r")
        text = re.sub(r"\s+", " ", text)
        if len(text) > 500:
            text = text[:500] + "..."
        return text

    def _log_structured(self, level: str, event: str, **fields):
        payload = " ".join(
            f"{key}={self._sanitize_log_value(value)}"
            for key, value in sorted(fields.items())
        )
        message = f"{event} {payload}".strip()
        getattr(logger, level)(message)

    async def _pace_public_read(self):
        async with self._public_asset_pace_lock:
            while (wait := self._next_public_asset_request - time.monotonic()) > 0:
                await asyncio.sleep(wait)
            self._next_public_asset_request = time.monotonic() + PUBLIC_ASSET_REQUEST_SPACING_SECONDS

    async def _request_json(
        self, method: str, url: str, fetcher_name: str, request_session=None,
        not_found_result=None, expected_asset_errors=None, report_result=True, public_read=False, **kwargs,
    ):
        last_error = ""
        session = request_session or self.session
        for attempt in range(1, self.request_max_attempts + 1):
            delay = self.request_backoff_seconds
            if public_read:
                await self._pace_public_read()
            try:
                async with session.request(method, url, **kwargs) as resp:
                    # Only callers explicitly checking resource removal opt in.
                    # Keep 404 distinct from transport/server failures (None).
                    if resp.status == 404 and not_found_result is not None:
                        return not_found_result
                    if resp.status == 200:
                        payload = await resp.json()
                        if report_result:
                            self._notify_fetcher_recovered(fetcher_name, url)
                        return payload

                    response_text = await resp.text()
                    expected_code = (expected_asset_errors or {}).get(resp.status)
                    if expected_code:
                        try:
                            if json.loads(response_text)["error"]["code"] == expected_code:
                                return PUBLIC_ASSET_UNSUPPORTED
                        except (ValueError, TypeError, KeyError):
                            pass
                    retryable = resp.status == 429 or resp.status >= 500
                    if resp.status == 429 and public_read:
                        retry_after = resp.headers.get("Retry-After", "")
                        if retry_after.isascii() and retry_after.isdecimal():
                            delay = max(delay, int(retry_after))
                        # Other requests using this key also share the cooldown.
                        self._next_public_asset_request = max(
                            self._next_public_asset_request, time.monotonic() + max(delay, 1.0)
                        )
                    last_error = f"HTTP {resp.status}: {response_text.strip()}"
                    self._log_structured(
                        "warning" if retryable else "error",
                        "request_failed",
                        fetcher=fetcher_name,
                        method=method,
                        url=url,
                        endpoint=url,
                        attempt=attempt,
                        max_attempts=self.request_max_attempts,
                        http_status=resp.status,
                        retryable=retryable,
                        error=last_error,
                    )
                    if expected_asset_errors is not None and not retryable:
                        break
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                last_error = f"{type(e).__name__}: {e}"
                self._log_structured(
                    "warning",
                    "request_failed",
                    fetcher=fetcher_name,
                    method=method,
                    url=url,
                    endpoint=url,
                    attempt=attempt,
                    max_attempts=self.request_max_attempts,
                    retryable=True,
                    error_type=type(e).__name__,
                    error=last_error,
                )

            if attempt < self.request_max_attempts:
                self._log_structured(
                    "info",
                    "request_retry_scheduled",
                    fetcher=fetcher_name,
                    method=method,
                    url=url,
                    endpoint=url,
                    attempt=attempt,
                    max_attempts=self.request_max_attempts,
                    backoff_seconds=delay,
                )
                await asyncio.sleep(delay)

        self._log_structured(
            "error",
            "request_final_failure",
            fetcher=fetcher_name,
            method=method,
            url=url,
            endpoint=url,
            max_attempts=self.request_max_attempts,
            error=last_error,
        )
        if report_result:
            self._notify_fetcher_error(fetcher_name, url, last_error)
        return None

    async def _public_asset_snapshots(
        self, pids, url, fetcher_name, params_for_pid, expected_errors, *, allow_partial=False,
    ):
        if not self.broker_api_key:
            raise ValueError("BITPANDA_API_KEY is required")
        if self.official_api_session is None:
            raise RuntimeError("Public API session is not initialized")
        if not pids:
            raise ValueError("No eligible assets in the database; run broker_assets first")

        async def lookup(pid):
            return await self._request_json(
                "GET", url, fetcher_name,
                params=params_for_pid(pid),
                headers={"x-api-key": self.broker_api_key},
                request_session=self.official_api_session,
                allow_redirects=False,
                expected_asset_errors=expected_errors,
                report_result=False,  # Report failures/recovery for the sweep, not individual assets.
                public_read=True,
            )

        # All request attempts share the rate limiter; also cap in-flight requests per job.
        for offset in range(0, len(pids), PUBLIC_ASSET_CONCURRENCY):
            batch = pids[offset:offset + PUBLIC_ASSET_CONCURRENCY]
            results = await asyncio.gather(*(lookup(pid) for pid in batch), return_exceptions=True)
            for pid, payload in zip(batch, results):
                if allow_partial and isinstance(payload, Exception):
                    logger.warning("%s lookup failed for %s: %s", fetcher_name, pid, payload)
                    payload = None
                if isinstance(payload, BaseException):
                    raise payload
                if payload is None and not allow_partial:
                    raise ValueError(f"Public API lookup failed for {pid}; see request log")
                yield pid, payload

    def _log_fetch_duration(self, job_name: str, started_at: float, status: str):
        duration_ms = (time.perf_counter() - started_at) * 1000
        logger.info("fetch_run job=%s status=%s duration_ms=%.2f", job_name, status, duration_ms)

    @staticmethod
    def _decimal_text(value):
        if value is None:
            raise ValueError("Missing decimal value")

        decimal_value = Decimal(str(value))
        if not decimal_value.is_finite() or decimal_value <= 0:
            raise ValueError(f"Invalid decimal value: {value}")

        return format(decimal_value, "f")

    def _parse_ohlc_candles(self, payload):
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
                    "open": self._decimal_text(attributes.get("open")),
                    "high": self._decimal_text(attributes.get("high")),
                    "low": self._decimal_text(attributes.get("low")),
                    "close": self._decimal_text(attributes.get("close")),
                    "source": "bitpanda",
                })
            except (InvalidOperation, OverflowError, TypeError, ValueError):
                continue

        return candles

    @staticmethod
    def _parse_statuspage_timestamp(value):
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _latest_statuspage_updates_by_shortlink(rows):
        latest = {}
        for row in rows or []:
            description = row.get("description")
            if not isinstance(description, dict):
                continue
            shortlink = description.get("shortlink")
            if shortlink and shortlink not in latest:
                latest[shortlink] = row
        return latest

    # --- Fetcher Methods ---

    async def fetch_statuspage_incidents(self):
        """Repair incident transitions that were missed by the webhook."""
        if not config.fetchers.statuspage_reconciliation:
            return

        payload = await self._request_json(
            "GET",
            self.STATUSPAGE_INCIDENTS_URL,
            "statuspage_reconciliation",
            request_session=self.official_api_session,
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("incidents"), list):
            return

        now = datetime.now(timezone.utc)
        local_by_shortlink = self._latest_statuspage_updates_by_shortlink(
            Database.get_recent_updates(limit=5000)
        )
        incidents = list(payload["incidents"])
        listed_ids = {incident.get("id") for incident in incidents if isinstance(incident, dict)}
        listed_links = {incident.get("shortlink") for incident in incidents if isinstance(incident, dict)}
        repaired = 0

        # The public list is paginated. Absence alone is not proof of removal:
        # confirm each missing, locally active incident via its fixed-origin URL.
        for shortlink, local in local_by_shortlink.items():
            description = local["description"]
            incident_id = description.get("incident_id")
            local_status = local.get("new_status")
            if isinstance(local_status, dict):
                local_status = local_status.get("status")
            if str(local_status or "").strip().lower() not in STATUSPAGE_ACTIVE_STATUSES:
                continue
            if not isinstance(incident_id, str) or not re.fullmatch(r"[a-z0-9]{12}", incident_id):
                continue
            if incident_id in listed_ids or shortlink in listed_links:
                continue

            detail_url = STATUSPAGE_INCIDENT_URL.format(incident_id=incident_id)
            detail = await self._request_json(
                "GET",
                detail_url,
                "statuspage_reconciliation_detail",
                request_session=self.official_api_session,
                not_found_result=STATUSPAGE_INCIDENT_NOT_FOUND,
                allow_redirects=False,
            )
            if detail is STATUSPAGE_INCIDENT_NOT_FOUND:
                # Append an auditable terminal state, never fabricate a resolution
                # or send a public notification for a locally inferred removal.
                removed_description = {
                    **description,
                    "body": (
                        "This incident is no longer available on the official Bitpanda status page "
                        "(incident API returned HTTP 404). This does not confirm a resolution."
                    ),
                    "reconciliation_reason": "official_incident_not_found",
                    "checked_at": now.isoformat(),
                    "previous_status": local_status,
                }
                removed_description.pop("incident_update_id", None)
                Database.store_updates_batch([{
                    "component_name": local["component_name"],
                    "new_status": {"status": "removed"},
                    "description": removed_description,
                    "changed_at": now,
                }])
                repaired += 1
                logger.info("statuspage incident marked removed incident_id=%s shortlink=%s", incident_id, shortlink)
            elif isinstance(detail, dict) and detail.get("id") == incident_id and detail.get("shortlink") == shortlink:
                # A record outside the list window may still exist or be resolved.
                incidents.append(detail)

        for incident in incidents:
            if not isinstance(incident, dict):
                continue

            shortlink = incident.get("shortlink")
            updates = incident.get("incident_updates") or []
            if not shortlink or not updates or not isinstance(updates[0], dict):
                continue

            update = updates[0]
            status = str(update.get("status") or incident.get("status") or "").strip().lower()
            body = str(update.get("body") or "").strip()
            updated_at_raw = update.get("updated_at") or incident.get("updated_at")
            updated_at = self._parse_statuspage_timestamp(updated_at_raw)
            if not status or updated_at is None:
                continue

            local = local_by_shortlink.get(shortlink)
            local_status_value = local.get("new_status") if local else {}
            local_status = (
                local_status_value.get("status")
                if isinstance(local_status_value, dict)
                else local_status_value
            )
            if str(local_status or "").strip().lower() == status:
                continue

            age_seconds = max(0.0, (now - updated_at.astimezone(timezone.utc)).total_seconds())
            if local is None and age_seconds > STATUSPAGE_NEW_INCIDENT_MAX_AGE_SECONDS:
                continue

            update_id = update.get("id")
            event_key = (
                f"incident_update:{update_id}:{updated_at_raw}"
                if update_id
                else f"incident:{incident.get('id')}:{updated_at_raw}"
            )
            if not Database.register_webhook_event(event_key):
                continue

            description = {
                "body": body,
                "shortlink": shortlink,
                "impact": incident.get("impact"),
                "scheduled_for": incident.get("scheduled_for"),
                "scheduled_until": incident.get("scheduled_until"),
                "affected_components": [
                    component.get("name")
                    for component in incident.get("components") or []
                    if isinstance(component, dict) and component.get("name")
                ],
                "incident_id": incident.get("id"),
                "incident_update_id": update_id,
            }
            component_name = incident.get("name") or "Incident"
            new_status = {"status": status}
            Database.store_updates_batch([{
                "component_name": component_name,
                "new_status": new_status,
                "description": description,
                "changed_at": updated_at,
            }])

            if config.notifications.enabled and age_seconds <= STATUSPAGE_NOTIFICATION_MAX_AGE_SECONDS:
                Database.enqueue_notification(
                    component_name,
                    new_status,
                    description,
                    source="statuspage_reconciliation",
                )

            local_by_shortlink[shortlink] = {
                "new_status": new_status,
                "description": description,
            }
            repaired += 1

        Database.update_fetcher_status("statuspage_reconciliation")
        logger.info("statuspage reconciliation repaired %s incident update(s)", repaired)

    async def fetch_ohlc_history(self):
        if not config.fetchers.ohlc_history:
            return

        started_at = time.perf_counter()
        status = "ok"
        refreshed_count = 0
        error_count = 0
        delay_seconds = 1 / OHLC_REQUESTS_PER_SECOND

        try:
            Database.ensure_pinned_ohlc_assets(PINNED_OHLC_ASSET_PIDS, quote=SUPPORTED_OHLC_QUOTE)
            tracked_assets = Database.get_tracked_ohlc_assets(
                quote=SUPPORTED_OHLC_QUOTE,
                recent_days=OHLC_RECENT_DAYS,
                limit=OHLC_REFRESH_LIMIT,
            )

            if not tracked_assets:
                logger.info("no tracked OHLC assets")
                Database.update_fetcher_status("ohlc_history")
                return

            logger.info("refreshing OHLC history for %s tracked assets", len(tracked_assets))
            for asset in tracked_assets:
                pid = asset["pid"]
                quote = asset.get("quote") or SUPPORTED_OHLC_QUOTE
                url = self.OHLC_URL_TEMPLATE.format(pid=pid, quote=quote)

                try:
                    payload = await self._request_json("GET", url, "ohlc_history")
                    candles = self._parse_ohlc_candles(payload or {})
                    if not candles:
                        error_count += 1
                        Database.mark_asset_ohlc_refreshed(pid, quote, error="No usable OHLC candles returned")
                        logger.warning("OHLC refresh returned no candles for %s", pid)
                    else:
                        Database.upsert_asset_ohlc_daily(pid, quote, candles)
                        Database.mark_asset_ohlc_refreshed(pid, quote)
                        refreshed_count += 1
                except Exception as e:
                    error_count += 1
                    Database.mark_asset_ohlc_refreshed(pid, quote, error=str(e))
                    logger.error("OHLC refresh failed for %s: %s", pid, e)

                await asyncio.sleep(delay_seconds)

            Database.update_fetcher_status("ohlc_history")
            logger.info("OHLC history refresh complete: refreshed=%s errors=%s", refreshed_count, error_count)
        except Exception as e:
            status = "error"
            logger.error(f"Error in fetch_ohlc_history: {e}")
        finally:
            self._log_fetch_duration("ohlc_history", started_at, status)

    async def fetch_settings(self):
        if not config.fetchers.settings:
            return

        started_at = time.perf_counter()
        status = "ok"
        try:
            raw = await self._request_json("GET", self.SETTINGS_URL, "settings")
            if not raw:
                return
            db_state = Database.get_assets_map()
            all_changes = []
            for item in raw.get('data', []):
                attr = item.get('attributes', {})
                pid = attr.get('pid')
                if pid in db_state:
                    new_vals = {
                        # Broker /v1/assets owns availability and trade/transfer status.
                        "limit_order_enabled": attr.get('automated_order_active', False),
                        "is_maintenance": attr.get('maintenance_enabled', False)
                    }
                    change = self._detect_changes(pid, new_vals, db_state)
                    if change: all_changes.append(change)
            await self._process_and_notify(all_changes, "setting", fetcher_name="settings")
        except Exception as e:
            status = "error"
            logger.error(f"Error in fetch_settings: {e}")
        finally:
            self._log_fetch_duration("settings", started_at, status)

    async def fetch_staking(self):
        if not config.fetchers.staking:
            return

        started_at = time.perf_counter()
        status = "ok"
        try:
            cursor = None
            configs_by_pid = {}
            while True:
                params = {"page_size": 100}
                if cursor:
                    params["cursor"] = cursor
                data = await self._request_json(
                    "GET",
                    self.EARN_CONFIGS_URL,
                    "staking",
                    headers={"x-api-key": self.broker_api_key or ""},
                    params=params,
                    request_session=self.official_api_session,
                    public_read=True,
                )
                if data is None:
                    return
                if not isinstance(data, dict) or not isinstance(data.get("data"), list):
                    raise ValueError("Broker earn configs response has an unexpected shape")

                for earn_config in data["data"]:
                    if not isinstance(earn_config, dict):
                        continue
                    pid = earn_config.get("asset_id") or earn_config.get("assetId")
                    if not pid:
                        continue
                    configs_by_pid.setdefault(str(pid), []).append(earn_config)

                has_next_page = data.get("has_next_page", data.get("hasNextPage", False))
                if not has_next_page:
                    break
                cursor = data.get("next_cursor") or data.get("nextCursor")
                if not cursor:
                    raise ValueError("Broker earn configs response is missing its next cursor")

            # A partial/empty snapshot must never disable staking for every asset.
            if len(configs_by_pid) < 10:
                raise ValueError(f"Broker earn configs response is unexpectedly small ({len(configs_by_pid)} assets)")

            db_state = Database.get_assets_map()
            all_changes = []
            for pid, row in db_state.items():
                asset_configs = configs_by_pid.get(pid, [])
                is_stakeable = any(
                    bool(item.get("enabled")) and not bool(item.get("soldout"))
                    for item in asset_configs
                )
                annual_rates = [
                    Decimal(str(item.get("annual_percentage_rate", item.get("annualPercentageRate", 0)) or 0)) * 100
                    for item in asset_configs
                ]
                staking_interest = float(max(annual_rates, default=Decimal("0")))

                if asset_configs or row.get("is_stakeable") or row.get("staking_interest"):
                    change = self._detect_changes(
                        pid,
                        {
                            "is_stakeable": is_stakeable,
                            "staking_interest": staking_interest,
                        },
                        db_state,
                    )
                    if change:
                        all_changes.append(change)

            await self._process_and_notify(all_changes, "staking", fetcher_name="staking")
        except (InvalidOperation, ValueError) as e:
            status = "error"
            logger.error(f"Invalid Broker staking response: {e}")
        except Exception as e:
            status = "error"
            logger.error(f"Error in fetch_staking: {e}")
        finally:
            self._log_fetch_duration("staking", started_at, status)

    @staticmethod
    def _select_margin_poll_assets(candidates, now):
        known, discovery = [], []
        for row in candidates:
            active = bool(row["is_margin_enabled"] or (row["max_leverage"] or 0) > 0)
            refresh_seconds = MARGIN_ACTIVE_REFRESH_SECONDS if active else MARGIN_DISCOVERY_REFRESH_SECONDS
            last_attempt = row["last_attempt_at"]
            # Retry failures sooner than a daily discovery refresh, but not each tick.
            if last_attempt and (not row["last_success_at"] or last_attempt > row["last_success_at"]):
                refresh_seconds = MARGIN_ACTIVE_REFRESH_SECONDS
            if last_attempt is None or (now - last_attempt).total_seconds() >= refresh_seconds:
                (known if active else discovery).append(row)
        # The database returns oldest attempts first, including never-checked assets.
        return known[:MARGIN_ACTIVE_BATCH_SIZE] + discovery[:MARGIN_DISCOVERY_BATCH_SIZE]

    @staticmethod
    def _margin_max_leverage(pid, payload):
        if payload is PUBLIC_ASSET_UNSUPPORTED:
            return 0
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or data.get("asset_id") != pid:
            raise ValueError("Missing or mismatched margin asset")
        steps = data.get("leverage_multipliers")
        if not isinstance(steps, list) or not all(
            type(step) in (int, float) and 1 <= step <= 2_147_483_647 for step in steps
        ):
            raise ValueError("Invalid leverage multipliers")
        maximum = max(steps, default=0)
        return int(maximum) if maximum == int(maximum) else maximum

    async def fetch_margin(self):
        if not config.fetchers.margin:
            return

        started_at = time.perf_counter()
        status = "ok"
        try:
            now = datetime.now(timezone.utc)
            candidates = Database.get_margin_poll_candidates()
            if not candidates:
                raise ValueError("No eligible assets in the database; run broker_assets first")
            selected = self._select_margin_poll_assets(candidates, now)
            if not selected:
                return

            db_state = {row["pid"]: row for row in selected}
            all_changes, silent_updates, attempts = [], [], []
            failures = 0
            async for pid, payload in self._public_asset_snapshots(
                list(db_state), self.MARGIN_URL, "margin",
                lambda pid: {"margin_asset_id": pid, "direction": "LONG"},
                MARGIN_UNSUPPORTED_ERRORS, allow_partial=True,
            ):
                try:
                    maximum = self._margin_max_leverage(pid, payload)
                except ValueError as exc:
                    failures += 1
                    attempts.append((pid, now, None))
                    logger.warning("Margin lookup left previous values unchanged for %s: %s", pid, exc)
                    continue

                # First observations replace legacy/stale values without raising a change alert.
                attempts.append((pid, now, now))
                change = self._detect_changes(pid, {"is_margin_enabled": maximum > 0, "max_leverage": maximum}, db_state)
                if change:
                    if db_state[pid]["last_success_at"] is None:
                        silent_updates.append({"pid": pid, "updates": change["changes"]})
                    else:
                        all_changes.append(change)

            updates = self._build_change_payload(all_changes)
            updates["asset_updates"].extend(silent_updates)
            with Database.transaction() as conn:
                Database.record_margin_poll_attempts(attempts, conn=conn)
                self._persist_change_payload(updates, fetcher_name=None if failures else "margin", conn=conn)

            logger.info(
                "margin_poll checked=%s failed=%s baseline_updates=%s changes=%s",
                len(attempts), failures, len(silent_updates), len(all_changes),
            )
            if failures:
                status = "partial" if failures < len(attempts) else "error"
                self._notify_fetcher_error("margin", self.MARGIN_URL, "Some margin lookups failed; see fetcher log")
            else:
                self._notify_fetcher_recovered("margin", self.MARGIN_URL)
        except Exception as e:
            status = "error"
            logger.error(f"Error in fetch_margin: {e}")
            self._notify_fetcher_error("margin", self.MARGIN_URL, str(e))
        finally:
            self._log_fetch_duration("margin", started_at, status)

    async def fetch_fusion(self):
        if not config.fetchers.fusion_api:
            return

        started_at = time.perf_counter()
        status = "ok"
        try:
            pairs = await self._request_json(
                "GET",
                self.FUSION_PAIRS_URL,
                "fusion",
                headers={"x-api-key": self.fusion_api_key or ""},
                request_session=self.official_api_session,
            )
            if pairs is None:
                return
            if not isinstance(pairs, list):
                raise ValueError("Fusion pairs response is not a list")

            # The assets endpoint contains the full supported catalogue, including
            # assets without an active market. Derive availability from active pairs.
            fusion_symbols = {
                str(pair.get(field) or "").upper()
                for pair in pairs
                if isinstance(pair, dict)
                for field in ("baseAsset", "quoteAsset")
            }
            fusion_symbols.discard("")
            if len(fusion_symbols) <= 10:
                raise ValueError(f"Fusion pairs response is unexpectedly small ({len(fusion_symbols)} assets)")

            db_state = Database.get_assets_map()
            crypto_state = {pid: row for pid, row in db_state.items() if self._is_crypto_asset(row)}
            all_changes = []
            for pid, row in crypto_state.items():
                symbol = str(row.get("symbol") or "").upper()
                is_enabled = symbol in fusion_symbols
                if is_enabled or row.get("is_fusion_enabled"):
                    change = self._detect_changes(pid, {"is_fusion_enabled": is_enabled}, db_state)
                    if change:
                        all_changes.append(change)

            await self._process_and_notify(all_changes, "fusion", fetcher_name="fusion")
        except Exception as e:
            status = "error"
            logger.error(f"Error in fetch_fusion: {e}")
        finally:
            self._log_fetch_duration("fusion", started_at, status)

    @staticmethod
    def _normalize_broker_asset_classification(asset_type, asset_group):
        asset_type = str(asset_type or "").lower()
        asset_group = str(asset_group or "").lower()
        if asset_type != "equity_security":
            return asset_type, asset_group

        group_map = {
            "equity_stock": "stock",
            "equity_etf": "etf",
            "equity_complex_etc": "etc",
            "equity_complex_etf": "etf",
        }
        return "equity", group_map.get(asset_group, asset_group)

    async def fetch_broker_assets(self):
        """Synchronize asset discovery, availability, and trade/transfer status."""
        if not config.fetchers.broker_assets:
            return

        started_at = time.perf_counter()
        status = "ok"
        try:
            cursor = None
            seen_cursors = set()
            snapshot = {}
            row_count = 0
            page_count = 0

            while True:
                params = {"page_size": BROKER_ASSETS_PAGE_SIZE}
                if cursor:
                    params["cursor"] = cursor
                payload = await self._request_json(
                    "GET",
                    self.BROKER_ASSETS_URL,
                    "broker_assets",
                    headers={"x-api-key": self.broker_api_key or ""},
                    params=params,
                    request_session=self.official_api_session,
                    public_read=True,
                )
                if payload is None:
                    return
                if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                    raise ValueError("Broker assets response has an unexpected shape")

                for item in payload["data"]:
                    if not isinstance(item, dict):
                        continue
                    pid = item.get("id")
                    symbol = item.get("symbol")
                    name = item.get("name")
                    if not pid or not symbol or not name:
                        continue
                    asset_type, asset_group = self._normalize_broker_asset_classification(
                        item.get("type"), item.get("group")
                    )
                    snapshot[str(pid)] = {
                        "pid": str(pid),
                        "symbol": str(symbol),
                        "name": str(name),
                        "asset_type": asset_type,
                        "asset_group": asset_group,
                        "isin": item.get("isin"),
                        "buy_active": bool(item.get("buy_active", item.get("buyActive", False))),
                        "sell_active": bool(item.get("sell_active", item.get("sellActive", False))),
                        "withdraw_active": bool(
                            item.get("withdrawal_active", item.get("withdrawalActive", False))
                        ),
                        "deposit_active": bool(
                            item.get("deposit_active", item.get("depositActive", False))
                        ),
                    }
                    if type(item.get("available")) is bool:
                        snapshot[str(pid)]["available"] = item["available"]
                    row_count += 1
                page_count += 1

                has_next_page = payload.get("has_next_page", payload.get("hasNextPage", False))
                if not has_next_page:
                    break
                next_cursor = payload.get("next_cursor") or payload.get("nextCursor")
                if not next_cursor or next_cursor in seen_cursors:
                    raise ValueError("Broker assets pagination cursor is missing or repeated")
                seen_cursors.add(next_cursor)
                cursor = next_cursor
                await asyncio.sleep(BROKER_ASSETS_PAGE_DELAY_SECONDS)

            if len(snapshot) < BROKER_ASSETS_MIN_SNAPSHOT_SIZE:
                raise ValueError(
                    f"Broker assets response is unexpectedly small ({len(snapshot)} assets)"
                )

            db_state = Database.get_assets_map()
            fetcher_statuses = Database.get_fetcher_status()
            initial_sync = not any(
                row.get("fetcher_name") == "broker_assets" for row in fetcher_statuses
            )
            metadata_rows = []
            silent_availability_updates = []
            status_changes = []
            component_updates = []
            notifications = []
            new_count = name_change_count = status_change_count = 0

            for pid, broker_row in snapshot.items():
                db_row = db_state.get(pid)
                metadata = {
                    **broker_row,
                    "bitpanda_id": db_row.get("bitpanda_id") if db_row else None,
                }
                available = metadata.pop("available", None)
                availability = {"available": available} if available is not None else {}
                if not db_row:
                    metadata_rows.append(metadata)
                    if availability:
                        silent_availability_updates.append({"pid": pid, "updates": availability})
                    new_count += 1
                    if not initial_sync:
                        component_updates.append({
                            "component_name": f"{broker_row['name']} ({broker_row['symbol']})",
                            "new_status": {"status": "New asset"},
                            "description": {
                                "type": broker_row["asset_type"],
                                "group": broker_row["asset_group"],
                            },
                        })
                        notifications.append({
                            "component_name": f"{broker_row['name']} ({broker_row['symbol']})",
                            "new_status": {
                                "status": "New asset",
                                "type": broker_row["asset_type"],
                                "group": broker_row["asset_group"],
                            },
                            "source": "fetcher",
                        })
                    continue

                metadata_changed = any(
                    db_row.get(key) != broker_row[key]
                    for key in (
                        "symbol", "name", "asset_type", "asset_group", "isin",
                        "buy_active", "sell_active", "withdraw_active", "deposit_active",
                    )
                )
                if metadata_changed:
                    metadata_rows.append(metadata)

                if db_row.get("name") != broker_row["name"]:
                    name_change_count += 1
                    if not initial_sync:
                        description = {"body": f"Old name: {db_row.get('name')}"}
                        component_updates.append({
                            "component_name": f"{broker_row['name']} ({broker_row['symbol']})",
                            "new_status": {"status": "Name changed"},
                            "description": description,
                        })
                        notifications.append({
                            "component_name": f"{broker_row['name']} ({broker_row['symbol']})",
                            "new_status": {"status": "Name changed"},
                            "description": description,
                            "source": "fetcher",
                        })

                change = self._detect_changes(
                    pid,
                    {
                        "buy_active": broker_row["buy_active"],
                        "sell_active": broker_row["sell_active"],
                        "withdraw_active": broker_row["withdraw_active"],
                        "deposit_active": broker_row["deposit_active"],
                        **availability,
                    },
                    db_state,
                )
                if change:
                    status_change_count += 1
                    if not initial_sync:
                        status_changes.append(change)
                    elif "available" in change["changes"]:
                        silent_availability_updates.append({"pid": pid, "updates": availability})

            # Retain legacy-only metadata, but an asset absent from a complete
            # Broker catalogue is no longer tradeable, withdrawable, or depositable.
            # Preserve `available` unless the API explicitly returned a boolean.
            for pid in set(db_state) - set(snapshot):
                db_row = db_state[pid]
                if not any(
                    db_row.get(key)
                    for key in ("buy_active", "sell_active", "withdraw_active", "deposit_active")
                ):
                    continue
                metadata_rows.append({
                    "pid": pid,
                    "bitpanda_id": db_row.get("bitpanda_id"),
                    "symbol": db_row["symbol"],
                    "name": db_row["name"],
                    "asset_type": db_row.get("asset_type"),
                    "asset_group": db_row.get("asset_group"),
                    "isin": db_row.get("isin"),
                    "buy_active": False,
                    "sell_active": False,
                    "withdraw_active": False,
                    "deposit_active": False,
                })
                status_change_count += 1
                if not initial_sync:
                    change = self._detect_changes(
                        pid,
                        {
                            "buy_active": False,
                            "sell_active": False,
                            "withdraw_active": False,
                            "deposit_active": False,
                        },
                        db_state,
                    )
                    if change:
                        status_changes.append(change)

            payload = self._build_change_payload(status_changes)
            payload["asset_updates"].extend(silent_availability_updates)
            payload["component_updates"].extend(component_updates)
            payload["notifications"].extend(notifications)
            with Database.transaction() as conn:
                if metadata_rows:
                    Database.upsert_assets_metadata_batch(metadata_rows, conn=conn)
                self._persist_change_payload(payload, fetcher_name="broker_assets", conn=conn)

            snapshot_hash = hashlib.sha256(
                json.dumps(
                    [snapshot[pid] for pid in sorted(snapshot)],
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()[:16]
            self._log_structured(
                "info",
                "broker_assets_snapshot_applied",
                initial_sync=initial_sync,
                pages=page_count,
                rows=row_count,
                unique_assets=len(snapshot),
                metadata_writes=len(metadata_rows),
                new_assets=new_count,
                name_changes=name_change_count,
                status_changes=status_change_count,
                notifications=len(payload["notifications"]),
                snapshot_hash=snapshot_hash,
            )
        except ValueError as e:
            status = "error"
            logger.error(f"Invalid Broker assets response: {e}")
        except Exception as e:
            status = "error"
            logger.error(f"Error in fetch_broker_assets: {e}")
        finally:
            self._log_fetch_duration("broker_assets", started_at, status)

    @staticmethod
    def _network_name_key(name):
        return " ".join(name.split()).casefold()

    async def fetch_networks(self):
        if not config.fetchers.networks:
            return

        started_at = time.perf_counter()
        status = "ok"
        try:
            pids = [pid for pid, row in Database.get_assets_map().items() if self._is_crypto_asset(row)]
            known_ids = {}
            for row in Database.get_networks_catalog():
                key = self._network_name_key(row["name"])
                if key in known_ids:
                    raise ValueError(f"Ambiguous stored network name: {row['name']}")
                known_ids[key] = row["id"]

            new_networks = []
            asset_network_rows = []
            async for pid, payload in self._public_asset_snapshots(
                pids, self.NETWORKS_URL, "networks", lambda pid: {"asset_id": pid},
                NETWORKS_UNSUPPORTED_ERRORS,
            ):
                if payload is PUBLIC_ASSET_UNSUPPORTED:
                    continue  # A confirmed missing crypto asset has no mappings.
                data = payload.get("data") if isinstance(payload, dict) else None
                if (
                    not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict)
                    or data[0].get("asset_id") != pid or not isinstance(data[0].get("networks"), list)
                ):
                    raise ValueError(f"Invalid crypto networks response for {pid}")

                seen_names = set()
                for network in data[0]["networks"]:
                    name = network.get("name") if isinstance(network, dict) else None
                    key = self._network_name_key(name) if isinstance(name, str) else ""
                    if not key or key in seen_names or not all(
                        type(network.get(field)) is bool for field in NETWORK_FLAG_FIELDS
                    ):
                        raise ValueError(f"Invalid or duplicate network for {pid}")
                    seen_names.add(key)
                    if key not in known_ids:
                        # Public API provides neither IDs nor logos. Preserve
                        # existing IDs/logos by name and assign new IDs deterministically.
                        network_id = str(uuid5(NAMESPACE_URL, f"{self.NETWORKS_URL}#{key}"))
                        known_ids[key] = network_id
                        new_networks.append({"id": network_id, "name": name.strip()})

                    amounts = {}
                    for stored_field, public_field in NETWORK_AMOUNT_FIELDS.items():
                        value = network.get(public_field)
                        if value is not None:
                            try:
                                amount = Decimal(value) if isinstance(value, str) else None
                            except InvalidOperation:
                                amount = None
                            if amount is None or not amount.is_finite() or amount < 0:
                                raise ValueError(f"Invalid {public_field} for {pid} on {name}")
                        amounts[stored_field] = value

                    asset_network_rows.append({
                        "pid": pid,
                        "network_id": known_ids[key],
                        **{field: network[field] for field in NETWORK_FLAG_FIELDS},
                        **amounts,
                    })

            with Database.transaction() as conn:
                if new_networks:
                    Database.upsert_networks_batch(new_networks, conn=conn)
                Database.replace_asset_networks_snapshot(asset_network_rows, pids, conn=conn)
                Database.update_fetcher_status("networks", conn=conn)
            logger.info("fetched networks snapshot for %s assets and %s mappings", len(pids), len(asset_network_rows))
            self._notify_fetcher_recovered("networks", self.NETWORKS_URL)
        except Exception as e:
            status = "error"
            logger.error(f"Error in fetch_networks: {e}")
            self._notify_fetcher_error("networks", self.NETWORKS_URL, str(e))
        finally:
            self._log_fetch_duration("networks", started_at, status)

    def _is_crypto_asset(self, asset):
        asset_type = (asset.get('asset_type') or "").lower()
        asset_group = (asset.get('asset_group') or "").lower()
        return "crypto" in asset_type or "crypto" in asset_group

    def _detect_changes(self, pid, new_vals, db_state):
        from decimal import Decimal
        old_vals = db_state.get(pid, {})
        cleaned_old = {}
        for k, v in old_vals.items():
            if isinstance(v, Decimal): cleaned_old[k] = float(v)
            elif isinstance(v, datetime): cleaned_old[k] = v.isoformat()
            else: cleaned_old[k] = v
        changes = {k: v for k, v in new_vals.items() if cleaned_old.get(k) != v}
        if changes:
            transitions = {k: {"old": cleaned_old.get(k), "new": v} for k, v in changes.items()}
            return {"pid": pid, "name": old_vals['name'], "symbol": old_vals['symbol'], "changes": changes, "transitions": transitions, "old_vals": cleaned_old}
        return None

    def _map_update_keys(self, updates):
        key_map = {
            "is_stakeable": "stakeable",
            "is_maintenance": "maintenance",
            "is_margin_enabled": "margin_enabled",
            "max_leverage": "margin",
            "staking_interest": "APY",
        }

        def format_apy(value):
            if value is None:
                return value
            if isinstance(value, str) and value.endswith("%"):
                return value
            return f"{value}%"

        mapped = {}
        for key, value in updates.items():
            mapped_key = key_map.get(key, key)
            if mapped_key == "APY":
                if isinstance(value, dict):
                    mapped_value = dict(value)
                    if "old" in mapped_value:
                        mapped_value["old"] = format_apy(mapped_value.get("old"))
                    if "new" in mapped_value:
                        mapped_value["new"] = format_apy(mapped_value.get("new"))
                    mapped[mapped_key] = mapped_value
                else:
                    mapped[mapped_key] = format_apy(value)
            else:
                mapped[mapped_key] = value

        return mapped

    def _build_change_payload(self, all_changes):
        asset_updates = [{'pid': item['pid'], 'updates': item['changes']} for item in all_changes]
        groups = {}

        for item in all_changes:
            display_changes = self._map_update_keys(item['changes'])
            display_transitions = self._map_update_keys(item['transitions'])
            key = json.dumps(display_transitions, sort_keys=True)
            groups.setdefault(key, []).append({
                **item,
                'display_changes': display_changes,
                'display_transitions': display_transitions,
            })

        component_updates = []
        notifications = []
        for trans_json, members in groups.items():
            trans = json.loads(trans_json)
            if len(members) == 1:
                member = members[0]
                component_name = f"{member['name']} ({member['symbol']})"
                component_updates.append({
                    'component_name': component_name,
                    'new_status': member['display_changes'],
                    'description': {}
                })
                notifications.append({
                    'component_name': component_name,
                    'new_status': trans,
                    'source': 'fetcher',
                })
            else:
                affected_assets = sorted([f"{m['name']} ({m['symbol']})" for m in members])
                component_updates.append({
                    'component_name': f"Multiple Assets ({len(members)})",
                    'new_status': members[0]['display_changes'],
                    'description': {"affected_assets": affected_assets}
                })
                notifications.append({
                    'component_name': 'Multiple Assets',
                    'new_status': trans,
                    'description': {"affected_assets": affected_assets},
                    'source': 'fetcher',
                })

        return {
            'asset_updates': asset_updates,
            'component_updates': component_updates,
            'notifications': notifications,
        }

    def _persist_change_payload(self, payload, fetcher_name=None, conn=None):
        has_writes = any(payload.values())
        if not has_writes and not fetcher_name:
            return

        if conn is None:
            with Database.transaction() as conn:
                self._persist_change_payload(payload, fetcher_name=fetcher_name, conn=conn)
            return

        if payload['asset_updates']:
            Database.upsert_assets_batch(payload['asset_updates'], conn=conn)
        if payload['component_updates']:
            Database.store_updates_batch(payload['component_updates'], conn=conn)
        if payload['notifications']:
            Database.enqueue_notifications_batch(payload['notifications'], conn=conn)
        if fetcher_name:
            Database.update_fetcher_status(fetcher_name, conn=conn)

    async def _process_and_notify(self, all_changes, label, fetcher_name=None):
        if not all_changes:
            logger.info(f"no {label} updates")
            if fetcher_name:
                Database.update_fetcher_status(fetcher_name)
            return

        logger.info(f"fetched {len(all_changes)} {label} updates")
        payload = self._build_change_payload(all_changes)
        self._persist_change_payload(payload, fetcher_name=fetcher_name)

if __name__ == "__main__":
    fetcher = BitpandaFetcher()
    asyncio.run(fetcher.start())
