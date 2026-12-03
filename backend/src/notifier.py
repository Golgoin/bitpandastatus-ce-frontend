import asyncio
import logging
import os
import time

from logging.handlers import RotatingFileHandler

from config import config
from db import Database
from telegram_bot import TelegramBot

logger = logging.getLogger("notifier")
logger.setLevel(logging.DEBUG)
os.makedirs("logs", exist_ok=True)

file_handler = RotatingFileHandler("logs/notifier.log", maxBytes=10 * 1024 * 1024, backupCount=5)
file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
logger.addHandler(file_handler)

stream_handler = logging.StreamHandler()
stream_handler.setFormatter(logging.Formatter('%(levelname)s: %(message)s'))
logger.addHandler(stream_handler)


class NotifierMetrics:
    def __init__(self, interval_seconds: int = 3600):
        self.interval_seconds = max(60, int(interval_seconds))
        self._window_started_monotonic = time.monotonic()
        self._reset_counters()

    def _reset_counters(self):
        self.processed = 0
        self.sent = 0
        self.retried = 0
        self.failed = 0
        self.max_attempts_reached = 0

    def record_processed(self):
        self.processed += 1

    def record_sent(self):
        self.sent += 1

    def record_retry(self):
        self.retried += 1

    def record_failed(self):
        self.failed += 1

    def record_max_attempts_reached(self):
        self.max_attempts_reached += 1
        self.failed += 1

    def maybe_log(self, force: bool = False):
        now = time.monotonic()
        elapsed = now - self._window_started_monotonic
        if not force and elapsed < self.interval_seconds:
            return

        had_activity = (self.processed + self.sent + self.retried + self.failed + self.max_attempts_reached) > 0
        if not had_activity:
            self._window_started_monotonic = now
            return

        window_minutes = max(elapsed / 60.0, 1e-9)
        send_rate_per_min = self.sent / window_minutes
        retry_rate = (self.retried / self.processed) * 100 if self.processed else 0.0
        failure_rate = (self.failed / self.processed) * 100 if self.processed else 0.0

        logger.info(
            "notifier_metrics window_s=%s processed=%s sent=%s retried=%s failed=%s max_attempts_reached=%s send_rate_per_min=%.2f retry_rate=%.2f%% failure_rate=%.2f%%",
            int(elapsed),
            self.processed,
            self.sent,
            self.retried,
            self.failed,
            self.max_attempts_reached,
            send_rate_per_min,
            retry_rate,
            failure_rate,
        )

        self._window_started_monotonic = now
        self._reset_counters()


class BitpandaNotifier:
    def __init__(self):
        self.poll_interval_seconds = self._env_int("NOTIFIER_POLL_INTERVAL_SECONDS", 60)
        self.batch_size = self._env_int("NOTIFIER_BATCH_SIZE", 500)
        self.max_attempts = self._env_int("NOTIFIER_MAX_ATTEMPTS", 10)
        self.metrics_log_interval_seconds = self._env_int("NOTIFIER_METRICS_LOG_INTERVAL_SECONDS", 3600)
        self.metrics = NotifierMetrics(self.metrics_log_interval_seconds)

    @staticmethod
    def _env_int(name: str, default: int) -> int:
        try:
            return int(os.getenv(name, default))
        except (TypeError, ValueError):
            return default

    async def start(self):
        Database.initialize()
        logger.info(
            "Notifier started (poll_interval=%ss, batch_size=%s, max_attempts=%s, metrics_interval=%ss)",
            self.poll_interval_seconds,
            self.batch_size,
            self.max_attempts,
            self.metrics_log_interval_seconds,
        )

        try:
            while True:
                if not config.notifications.enabled:
                    logger.debug("Notifications disabled in config; notifier idle.")
                    self.metrics.maybe_log()
                    await asyncio.sleep(self.poll_interval_seconds)
                    continue

                jobs = Database.get_pending_notifications(self.batch_size)
                if jobs:
                    logger.info(f"Processing {len(jobs)} queued notification(s)")

                for job in jobs:
                    self.metrics.record_processed()
                    notification_id = job["id"]
                    attempts = int(job.get("attempts") or 0)

                    if attempts >= self.max_attempts:
                        Database.mark_notification_failed(notification_id, "Maximum attempts reached")
                        self.metrics.record_max_attempts_reached()
                        continue

                    ok, error_message = await TelegramBot.send_notification_sync(
                        job.get("component_name") or "Unknown",
                        job.get("new_status") or {},
                        job.get("description") or {},
                        source=job.get("source") or "unknown",
                    )

                    if ok:
                        Database.mark_notification_sent(notification_id)
                        self.metrics.record_sent()
                    else:
                        if attempts + 1 >= self.max_attempts:
                            Database.mark_notification_failed(notification_id, error_message or "Send failed")
                            self.metrics.record_failed()
                        else:
                            Database.mark_notification_retry(notification_id, error_message or "Send failed")
                            self.metrics.record_retry()

                self.metrics.maybe_log()
                await asyncio.sleep(self.poll_interval_seconds)

        except (KeyboardInterrupt, SystemExit, asyncio.CancelledError):
            pass
        finally:
            self.metrics.maybe_log(force=True)
            await TelegramBot.shutdown()
            Database.close()
            logger.info("Notifier stopped.")


if __name__ == "__main__":
    notifier = BitpandaNotifier()
    asyncio.run(notifier.start())
