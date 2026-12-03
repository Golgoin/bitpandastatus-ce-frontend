import os
import logging
import asyncio
import aiohttp
from typing import Optional
from config import config

from logging.handlers import RotatingFileHandler

logger = logging.getLogger("telegram_bot")
logger.setLevel(logging.DEBUG)

# Ensure logs directory exists
os.makedirs("logs", exist_ok=True)

# File Handler
file_handler = RotatingFileHandler("logs/telegram_bot.log", maxBytes=10 * 1024 * 1024, backupCount=5)
file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
logger.addHandler(file_handler)

# Stream Handler
stream_handler = logging.StreamHandler()
stream_handler.setFormatter(logging.Formatter('%(levelname)s: %(message)s'))
logger.addHandler(stream_handler)


class TelegramBot:
    TOKEN = os.getenv("STATUS_UPDATE_BOT_TOKEN")
    CHANNEL_ID = os.getenv("STATUS_UPDATE_CHANNEL_ID")
    TEST_CHANNEL_ID = os.getenv("STATUS_UPDATE_TEST_CHANNEL_ID")

    _queue: Optional[asyncio.Queue] = None
    _worker_task: Optional[asyncio.Task] = None
    _session: Optional[aiohttp.ClientSession] = None

    _last_sent = 0.0
    _STOP = object()

    _MAX_RETRIES = 5
    _BASE_BACKOFF_SECONDS = 1.0
    _MAX_BACKOFF_SECONDS = 30.0
    _MIN_SEND_INTERVAL_SECONDS = 0.05

    @classmethod
    def _resolve_channel_id(cls, source: str = "unknown") -> Optional[str]:
        source_norm = (source or "unknown").strip().lower()
        if source_norm == "test":
            if cls.TEST_CHANNEL_ID:
                return cls.TEST_CHANNEL_ID
            logger.warning("Source is 'test' but STATUS_UPDATE_TEST_CHANNEL_ID is not set. Falling back to default channel.")
        return cls.CHANNEL_ID

    @classmethod
    async def send_notification(cls, component_name, new_status, description=None):
        if not config.notifications.enabled:
            logger.debug("Notifications are disabled in config.")
            return

        if not cls.TOKEN or not cls.CHANNEL_ID:
            logger.error("Telegram credentials missing in environment.")
            return

        message = cls._format_message(component_name, new_status, description)
        message_parts = cls._split_message(message)

        await cls._ensure_worker_started()

        if len(message_parts) == 1:
            logger.debug(f"Queueing full message (length: {len(message_parts[0])}):\n{message_parts[0]}")
        else:
            for i, msg_part in enumerate(message_parts, start=1):
                logger.debug(f"Queueing chunk {i}/{len(message_parts)} (length: {len(msg_part)}):\n{msg_part}")

        for msg_part in message_parts:
            await cls._queue.put((msg_part, "HTML"))

    @classmethod
    async def send_notification_sync(cls, component_name, new_status, description=None, source: str = "unknown") -> tuple[bool, str]:
        """Send immediately (no internal queue). Useful for notifier/outbox workers."""
        if not config.notifications.enabled:
            logger.debug("Notifications are disabled in config.")
            return False, "Notifications disabled"

        target_channel_id = cls._resolve_channel_id(source)
        if not cls.TOKEN or not target_channel_id:
            logger.error("Telegram credentials missing in environment.")
            return False, "Telegram credentials missing"

        logger.debug(f"Sending notification from source='{source}' to channel '{target_channel_id}'")

        message = cls._format_message(component_name, new_status, description)
        message_parts = cls._split_message(message)

        if len(message_parts) == 1:
            logger.debug(f"Sending full message (length: {len(message_parts[0])}):\n{message_parts[0]}")
        else:
            for i, msg_part in enumerate(message_parts, start=1):
                logger.debug(f"Sending chunk {i}/{len(message_parts)} (length: {len(msg_part)}):\n{msg_part}")

        for msg_part in message_parts:
            ok, error_message = await cls._send_with_retries(msg_part, "HTML", target_channel_id)
            if not ok:
                return False, error_message

        return True, ""

    @classmethod
    async def _ensure_worker_started(cls):
        if cls._queue is None:
            cls._queue = asyncio.Queue(maxsize=5000)

        if cls._worker_task is None or cls._worker_task.done():
            cls._worker_task = asyncio.create_task(cls._worker_loop())
            logger.info("Telegram sender worker started.")

    @classmethod
    async def _worker_loop(cls):
        while True:
            item = await cls._queue.get()
            try:
                if item is cls._STOP:
                    logger.info("Telegram sender worker stopping.")
                    return

                text, parse_mode = item
                await cls._send_with_retries(text, parse_mode)
            except Exception as e:
                logger.error(f"Unexpected Telegram worker error: {e}", exc_info=True)
            finally:
                cls._queue.task_done()

    @classmethod
    async def _get_session(cls) -> aiohttp.ClientSession:
        if cls._session is None or cls._session.closed:
            timeout = aiohttp.ClientTimeout(total=20)
            cls._session = aiohttp.ClientSession(timeout=timeout)
        return cls._session

    @classmethod
    async def _send_with_retries(cls, text, parse_mode, chat_id: Optional[str] = None) -> tuple[bool, str]:
        """Send one Telegram message with iterative retries/backoff (no recursion)."""
        url = f"https://api.telegram.org/bot{cls.TOKEN}/sendMessage"
        payload = {
            "chat_id": chat_id or cls.CHANNEL_ID,
            "text": text,
            "parse_mode": parse_mode
        }

        for attempt in range(1, cls._MAX_RETRIES + 1):
            now = asyncio.get_event_loop().time()
            diff = now - cls._last_sent
            if diff < cls._MIN_SEND_INTERVAL_SECONDS:
                await asyncio.sleep(cls._MIN_SEND_INTERVAL_SECONDS - diff)

            try:
                session = await cls._get_session()
                async with session.post(url, json=payload) as resp:
                    cls._last_sent = asyncio.get_event_loop().time()

                    if resp.status == 200:
                        return True, ""

                    response_text = await resp.text()

                    if resp.status == 429:
                        retry_after_header = resp.headers.get("Retry-After")
                        try:
                            retry_after = int(retry_after_header) if retry_after_header else 0
                        except (TypeError, ValueError):
                            retry_after = 0

                        exp_backoff = cls._BASE_BACKOFF_SECONDS * (2 ** (attempt - 1))
                        wait_seconds = min(cls._MAX_BACKOFF_SECONDS, max(retry_after, exp_backoff))

                        if attempt == cls._MAX_RETRIES:
                            logger.error(
                                f"Telegram 429 persisted after {attempt} attempts. Last response: {response_text}"
                            )
                            return False, f"429 persisted: {response_text}"

                        logger.warning(
                            f"Telegram throttled (429). Retry {attempt}/{cls._MAX_RETRIES} in {wait_seconds:.1f}s"
                        )
                        await asyncio.sleep(wait_seconds)
                        continue

                    if 500 <= resp.status < 600:
                        exp_backoff = cls._BASE_BACKOFF_SECONDS * (2 ** (attempt - 1))
                        wait_seconds = min(cls._MAX_BACKOFF_SECONDS, exp_backoff)

                        if attempt == cls._MAX_RETRIES:
                            logger.error(
                                f"Telegram server error ({resp.status}) after {attempt} attempts: {response_text}"
                            )
                            return False, f"Telegram server error {resp.status}: {response_text}"

                        logger.warning(
                            f"Telegram server error ({resp.status}). Retry {attempt}/{cls._MAX_RETRIES} in {wait_seconds:.1f}s"
                        )
                        await asyncio.sleep(wait_seconds)
                        continue

                    logger.error(f"Telegram API error ({resp.status}): {response_text}")
                    return False, f"Telegram API error {resp.status}: {response_text}"

            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                exp_backoff = cls._BASE_BACKOFF_SECONDS * (2 ** (attempt - 1))
                wait_seconds = min(cls._MAX_BACKOFF_SECONDS, exp_backoff)

                if attempt == cls._MAX_RETRIES:
                    logger.error(f"Failed to send Telegram message after {attempt} attempts: {e}")
                    return False, f"Telegram transport error: {e}"

                logger.warning(
                    f"Telegram transport error ({e}). Retry {attempt}/{cls._MAX_RETRIES} in {wait_seconds:.1f}s"
                )
                await asyncio.sleep(wait_seconds)

        return False, "Telegram send failed"

    @classmethod
    async def shutdown(cls):
        """Gracefully stop worker and close reusable HTTP session."""
        if cls._queue is not None and cls._worker_task is not None and not cls._worker_task.done():
            await cls._queue.put(cls._STOP)
            await cls._worker_task

        if cls._session is not None and not cls._session.closed:
            await cls._session.close()

        cls._worker_task = None
        cls._queue = None
        cls._session = None

    @staticmethod
    def _split_message(message: str) -> list[str]:
        """Split Telegram message safely around 4000 chars, preserving expandable blockquotes."""
        if len(message) <= 4000:
            return [message]

        messages = []
        current_msg = ""
        lines = message.split('\n')
        open_tag = "<blockquote expandable>"
        close_tag = "</blockquote>"

        for line in lines:
            in_blockquote = current_msg.count(open_tag) > current_msg.count(close_tag)
            reserved = len(close_tag) if in_blockquote else 0

            if len(current_msg) + len(line) + 1 > 4000 - reserved:
                if in_blockquote:
                    current_msg += close_tag
                    line = open_tag + line

                if current_msg.strip():
                    messages.append(current_msg.strip())
                current_msg = line + '\n'
            else:
                current_msg += line + '\n'

        if current_msg.strip():
            messages.append(current_msg.strip())

        return messages

    @staticmethod
    def _format_message(name, status, description):
        """View Layer: Matches the style of the old message_formatter.py."""

        # 1. Handle Settings Changes (Fetcher style)
        # We check for any of the known asset setting keys
        asset_keys = [
            'buy_active', 'sell_active', 'available', 'withdraw_active',
            'deposit_active', 'stakeable', 'is_stakeable', 'maintenance',
            'is_maintenance', 'margin_enabled', 'is_margin_enabled', 'is_fusion_enabled',
            'limit_order_enabled', 'margin', 'max_leverage', 'staking_interest', 'APY'
        ]

        if isinstance(status, dict) and any(k in status for k in asset_keys):

            if description and isinstance(description, dict) and "affected_assets" in description:
                header = f"⚙️ <b>Settings changed for multiple assets</b>"
            else:
                header = f"⚙️ <b>{name} → Settings changed</b>"

            lines = []
            for key, val in status.items():
                if isinstance(val, dict) and "new" in val:
                    new_val = val["new"]
                    old_val = val["old"]
                else:
                    new_val = val
                    old_val = None

                if key == "APY":
                    label = "APY"
                else:
                    label = key.replace("_", " ").replace("is ", "").capitalize()
                    if label == "Staking interest":
                        label = "APY"
                    if label == "Max leverage":
                        label = "Margin"

                def format_percent(v):
                    if v is None:
                        return v
                    if isinstance(v, str) and v.endswith("%"):
                        return v
                    return f"{v}%"

                if label == "Margin":
                    icon = f"x{new_val}"
                elif label == "APY":
                    icon = format_percent(new_val)
                elif label == "Maintenance":
                    icon = "🚧" if new_val else "🟢"
                else:
                    icon = "✅" if new_val else "❌"

                if old_val is not None and label in ["APY", "Margin"]:
                    if label == "APY":
                        icon = f"{format_percent(old_val)} → {format_percent(new_val)}"
                    if label == "Margin":
                        icon = f"x{old_val} → x{new_val}"

                lines.append(f"<b>{label}:</b> {icon}")

            body = "\n".join(lines)
            if description and isinstance(description, dict) and "affected_assets" in description:
                assets = description["affected_assets"]
                body += f"\n\n<b>Affected Assets ({len(assets)}):</b>\n<blockquote expandable>{chr(10).join(assets)}</blockquote>"

            return f"{header}\n\n{body}".strip()

        # 2. Handle New Assets
        if status == "New asset" or (isinstance(status, dict) and status.get("status") == "New asset"):
            header = f"🆕 <b>{name} → New asset</b>"
            body = ""
            if isinstance(status, dict):
                asset_type = status.get("type", "").capitalize()
                asset_group = status.get("group", "").capitalize()
                if asset_type:
                    body += f"\n<b>Type:</b> {asset_type}"
                if asset_group:
                    body += f"\n<b>Group:</b> {asset_group}"
            return f"{header}\n{body}".strip()

        # 3. Handle Name Changes
        if isinstance(status, dict) and status.get("status") == "Name changed":
            header = f"ℹ️ <b>{name} → Name changed</b>"
            body = ""
            if description and isinstance(description, dict):
                if description.get("body"):
                    body = description["body"]
                elif description.get("old_name"):
                    body = f"Old name: {description['old_name']}"
                elif description.get("message"):
                    body = description["message"]
            return f"{header}\n\n{body}".strip()

        # 4. Handle Webhook Components / Incidents (Legacy match)
        status_val = status.get("status", "") if isinstance(status, dict) else str(status)
        status_val = status_val.lower()

        # Logo Logic from old message_formatter.py
        logo = " "
        if "maintenance" in status_val or status_val == "under_maintenance":
            logo = "🚧"
        elif "degraded" in status_val:
            logo = "⚠"
        elif "major_outage" in status_val or "partial_outage" in status_val:
            logo = "🚨"
        elif "investigating" in status_val or "monitoring" in status_val:
            logo = "🔍"
        elif "scheduled" in status_val:
            logo = "🗓️"
        elif "in_progress" in status_val:
            logo = "🛠"
        elif "operational" in status_val or "resolved" in status_val:
            logo = "✅"

        status_text = status_val.replace('_', ' ').capitalize()
        if status_text:
            header = f"{logo} <b>{name} → {status_text}</b>"
        else:
            header = f"{logo} <b>{name}</b>"

        body_parts = []
        if description and isinstance(description, dict):
            # Description body (incident body)
            if description.get("body"):
                body_parts.append(f"<b>Description:</b>\n{description['body']}")
            elif description.get("message"):  # component description
                body_parts.append(f"<b>Description:</b> {description['message']}")

            # Scheduled times
            has_schedule = description.get("scheduled_for") or description.get("scheduled_until")
            if description.get("impact") == "maintenance" or has_schedule:
                if description.get("scheduled_for"):
                    body_parts.append(f"<b>Scheduled for:</b> {description['scheduled_for']}")
                if description.get("scheduled_until"):
                    # Use a specialized append or just merge with the previous part
                    # to avoid the double newline from join("\n\n")
                    if body_parts and body_parts[-1].startswith("<b>Scheduled for:</b>"):
                        body_parts[-1] += f"\n<b>Scheduled until:</b> {description['scheduled_until']}"
                    else:
                        body_parts.append(f"<b>Scheduled until:</b> {description['scheduled_until']}")

            # Affected components
            if description.get("affected_components"):
                body_parts.append("<b>Affected components:</b>\n" + "\n".join(description["affected_components"]))

            # Shortlink
            if description.get("shortlink"):
                body_parts.append(f"Link: {description['shortlink']}")

            # Old Status
            if description.get("old_status") and description.get("old_status") != 'N/A':
                body_parts.append(f"<b>Old status:</b> {description['old_status'].replace('_', ' ').capitalize()}")

        body = "\n\n".join(body_parts)
        return f"{header}\n\n{body}".strip()
