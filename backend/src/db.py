import logging
import os
import contextlib
import json
import time
from collections import deque
from datetime import datetime
from functools import wraps
from threading import Lock
from typing import Optional
import psycopg2
from psycopg2 import pool
from psycopg2.extras import Json, execute_values
from config import load_config
from logging.handlers import RotatingFileHandler

# Setup Logger
logger = logging.getLogger("db")
logger.setLevel(logging.INFO)

# Ensure logs directory exists
os.makedirs("logs", exist_ok=True)

# File Handler
file_handler = RotatingFileHandler("logs/db.log", maxBytes=10*1024*1024, backupCount=5)
file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
logger.addHandler(file_handler)


class DbTimingTracker:
    def __init__(self, window_size: int = 1000, log_every: int = 100):
        self.window_size = max(10, int(window_size))
        self.log_every = max(1, int(log_every))
        self._durations: dict[tuple[str, str], deque] = {}
        self._totals: dict[tuple[str, str], int] = {}
        self._errors: dict[tuple[str, str], int] = {}
        self._since_last_log: dict[tuple[str, str], int] = {}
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

    def record(self, op_name: str, kind: str, success: bool, duration_ms: float):
        key = (op_name, kind)
        samples = None
        p50_ms = p95_ms = error_rate = 0.0
        total = errors = 0

        with self._lock:
            if key not in self._durations:
                self._durations[key] = deque(maxlen=self.window_size)
                self._totals[key] = 0
                self._errors[key] = 0
                self._since_last_log[key] = 0

            self._durations[key].append(duration_ms)
            self._totals[key] += 1
            if not success:
                self._errors[key] += 1
            self._since_last_log[key] += 1

            logger.debug(
                "db_timing op=%s kind=%s success=%s duration_ms=%.2f",
                op_name,
                kind,
                success,
                duration_ms,
            )

            if self._since_last_log[key] < self.log_every:
                return

            self._since_last_log[key] = 0
            samples = list(self._durations[key])
            p50_ms = self._percentile(samples, 50)
            p95_ms = self._percentile(samples, 95)
            total = self._totals[key]
            errors = self._errors[key]
            error_rate = (errors / total) * 100 if total else 0.0

        logger.info(
            "db_timing_summary op=%s kind=%s samples=%s p50_ms=%.2f p95_ms=%.2f total=%s errors=%s error_rate=%.2f%%",
            op_name,
            kind,
            len(samples or []),
            p50_ms,
            p95_ms,
            total,
            errors,
            error_rate,
        )


def timed_db_operation(op_name: str, kind: str):
    def decorator(func):
        @wraps(func)
        def wrapper(cls, *args, **kwargs):
            started_at = time.perf_counter()
            success = False
            try:
                result = func(cls, *args, **kwargs)
                success = True
                return result
            finally:
                cls._record_db_timing(op_name, kind, started_at, success)

        return wrapper

    return decorator


class Database:
    _pool = None
    _timing_tracker = DbTimingTracker(window_size=1000, log_every=100)

    @staticmethod
    def _jsonb(value, default=None):
        if value is None:
            value = {} if default is None else default
        return Json(value)

    @classmethod
    def _record_db_timing(cls, op_name: str, kind: str, started_at: float, success: bool):
        duration_ms = (time.perf_counter() - started_at) * 1000
        cls._timing_tracker.record(op_name, kind, success, duration_ms)

    @classmethod
    def initialize(cls):
        if cls._pool: return
        try:
            cls._pool = psycopg2.pool.ThreadedConnectionPool(
                minconn=1, maxconn=10,
                dbname=os.getenv("DB_NAME"),
                user=os.getenv("DB_USER"),
                password=os.getenv("DB_PASSWORD"),
                host=os.getenv("DB_HOST"),
                port=os.getenv("DB_PORT")
            )
            logger.info("Database connection pool initialized.")
            cls.create_tables()
        except Exception as e:
            logger.error(f"Failed to initialize database pool: {e}")
            raise

    @classmethod
    def close(cls):
        if cls._pool:
            cls._pool.closeall()
            cls._pool = None
            logger.info("Database connection pool closed.")

    @classmethod
    @contextlib.contextmanager
    def get_conn(cls):
        if not cls._pool: cls.initialize()
        conn = cls._pool.getconn()
        try:
            yield conn
        finally:
            cls._pool.putconn(conn)

    @classmethod
    @contextlib.contextmanager
    def transaction(cls):
        if not cls._pool:
            cls.initialize()
        conn = cls._pool.getconn()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            cls._pool.putconn(conn)

    @classmethod
    @timed_db_operation("create_tables", "write")
    def create_tables(cls):
        queries = [
            """
            CREATE TABLE IF NOT EXISTS assets (
                pid TEXT PRIMARY KEY,
                bitpanda_id TEXT,
                symbol TEXT NOT NULL,
                name TEXT NOT NULL,
                asset_type TEXT,
                asset_group TEXT,
                isin TEXT,
                icon_url TEXT,
                buy_active BOOLEAN DEFAULT FALSE,
                sell_active BOOLEAN DEFAULT FALSE,
                available BOOLEAN DEFAULT FALSE,
                withdraw_active BOOLEAN DEFAULT FALSE,
                deposit_active BOOLEAN DEFAULT FALSE,
                limit_order_enabled BOOLEAN DEFAULT FALSE,
                is_maintenance BOOLEAN DEFAULT FALSE,
                is_stakeable BOOLEAN DEFAULT FALSE,
                staking_interest NUMERIC(10, 2) DEFAULT 0,
                is_margin_enabled BOOLEAN DEFAULT FALSE,
                max_leverage NUMERIC DEFAULT 0,
                is_fusion_enabled BOOLEAN DEFAULT FALSE,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                updated_at TIMESTAMPTZ DEFAULT NOW()
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS networks (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                logo_dark TEXT,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                updated_at TIMESTAMPTZ DEFAULT NOW()
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS asset_networks (
                pid TEXT NOT NULL,
                network_id TEXT NOT NULL,
                is_deposit_allowed BOOLEAN DEFAULT FALSE,
                is_withdraw_allowed BOOLEAN DEFAULT FALSE,
                is_operational BOOLEAN DEFAULT FALSE,
                free_deposit_min_threshold TEXT,
                wallet_deposit_fee TEXT,
                minimum_deposit_amount TEXT,
                wallet_withdrawal_fee TEXT,
                minimum_withdrawal_amount TEXT,
                max_withdrawal_amount TEXT,
                max_withdrawal_amount_24h TEXT,
                is_default BOOLEAN,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                updated_at TIMESTAMPTZ DEFAULT NOW(),
                PRIMARY KEY (pid, network_id)
            );
            """,
            """
            ALTER TABLE IF EXISTS assets
            ADD COLUMN IF NOT EXISTS isin TEXT;
            """,
            """
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM pg_attribute
                    WHERE attrelid = 'assets'::regclass AND attname = 'max_leverage'
                    AND atttypid = 'integer'::regtype AND NOT attisdropped
                ) THEN
                    ALTER TABLE assets ALTER COLUMN max_leverage TYPE NUMERIC;
                END IF;
            END $$;
            """,
            """
            CREATE TABLE IF NOT EXISTS margin_asset_checks (
                pid TEXT PRIMARY KEY REFERENCES assets(pid) ON DELETE CASCADE,
                last_attempt_at TIMESTAMPTZ NOT NULL,
                last_success_at TIMESTAMPTZ
            );
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_asset_networks_pid
            ON asset_networks (pid);
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_asset_networks_network_id
            ON asset_networks (network_id);
            """,
            """
            ALTER TABLE IF EXISTS asset_networks
            DROP COLUMN IF EXISTS coin_network_id;
            """,
            """
            ALTER TABLE IF EXISTS asset_networks
            DROP COLUMN IF EXISTS min_deposit_threshold;
            """,
            """
            ALTER TABLE IF EXISTS asset_networks
            DROP COLUMN IF EXISTS small_deposit_threshold;
            """,
            """
            ALTER TABLE IF EXISTS asset_networks
            DROP COLUMN IF EXISTS small_deposit_fee;
            """,
            """
            ALTER TABLE IF EXISTS asset_networks
            ADD COLUMN IF NOT EXISTS free_deposit_min_threshold TEXT;
            """,
            """
            ALTER TABLE IF EXISTS asset_networks
            ADD COLUMN IF NOT EXISTS wallet_deposit_fee TEXT;
            """,
            """
            ALTER TABLE IF EXISTS asset_networks
            ADD COLUMN IF NOT EXISTS minimum_deposit_amount TEXT;
            """,
            """
            ALTER TABLE IF EXISTS asset_networks
            ADD COLUMN IF NOT EXISTS wallet_withdrawal_fee TEXT;
            """,
            """
            ALTER TABLE IF EXISTS asset_networks
            ADD COLUMN IF NOT EXISTS minimum_withdrawal_amount TEXT,
            ADD COLUMN IF NOT EXISTS max_withdrawal_amount TEXT,
            ADD COLUMN IF NOT EXISTS max_withdrawal_amount_24h TEXT,
            ADD COLUMN IF NOT EXISTS is_default BOOLEAN;
            """,
            """
            CREATE TABLE IF NOT EXISTS component_updates (
                id SERIAL PRIMARY KEY,
                component_name TEXT NOT NULL,
                new_status JSONB NOT NULL,
                description JSONB DEFAULT '{}'::jsonb,
                changed_at TIMESTAMPTZ DEFAULT NOW()
            );
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_component_updates_changed_at_id
            ON component_updates (changed_at DESC, id DESC);
            """,
            """
            ALTER TABLE IF EXISTS component_updates
            DROP COLUMN IF EXISTS old_status;
            """,
            """
            CREATE TABLE IF NOT EXISTS webhook_events (
                event_key TEXT PRIMARY KEY,
                received_at TIMESTAMPTZ DEFAULT NOW()
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS fetcher_status (
                fetcher_name TEXT PRIMARY KEY,
                last_success_at TIMESTAMPTZ DEFAULT NOW()
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS notification_outbox (
                id BIGSERIAL PRIMARY KEY,
                source TEXT NOT NULL DEFAULT 'unknown',
                component_name TEXT NOT NULL,
                new_status JSONB NOT NULL,
                description JSONB DEFAULT '{}'::jsonb,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                sent_at TIMESTAMPTZ
            );
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_notification_outbox_status_created
            ON notification_outbox (status, created_at);
            """,
            """
            CREATE TABLE IF NOT EXISTS asset_ohlc_daily (
                pid TEXT NOT NULL REFERENCES assets(pid) ON DELETE CASCADE,
                quote TEXT NOT NULL DEFAULT 'eur',
                candle_date DATE NOT NULL,
                candle_time TIMESTAMPTZ NOT NULL,
                open NUMERIC(38, 18) NOT NULL,
                high NUMERIC(38, 18) NOT NULL,
                low NUMERIC(38, 18) NOT NULL,
                close NUMERIC(38, 18) NOT NULL,
                source TEXT NOT NULL DEFAULT 'bitpanda',
                fetched_at TIMESTAMPTZ DEFAULT NOW(),
                updated_at TIMESTAMPTZ DEFAULT NOW(),
                PRIMARY KEY (pid, quote, candle_date)
            );
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_asset_ohlc_daily_pid_quote_date
            ON asset_ohlc_daily (pid, quote, candle_date DESC);
            """,
            """
            CREATE TABLE IF NOT EXISTS asset_ohlc_tracking (
                pid TEXT NOT NULL REFERENCES assets(pid) ON DELETE CASCADE,
                quote TEXT NOT NULL DEFAULT 'eur',
                pinned BOOLEAN DEFAULT FALSE,
                request_count INTEGER DEFAULT 0,
                last_requested_at TIMESTAMPTZ DEFAULT NOW(),
                last_refreshed_at TIMESTAMPTZ,
                last_error TEXT,
                PRIMARY KEY (pid, quote)
            );
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_asset_ohlc_tracking_recent
            ON asset_ohlc_tracking (pinned DESC, last_requested_at DESC);
            """
        ]
        with cls.get_conn() as conn:
            with conn.cursor() as cur:
                for query in queries: cur.execute(query)
                conn.commit()

    # --- Unified Data Access ---

    @classmethod
    def upsert_asset_metadata(cls, data, conn=None):
        """Upsert metadata when discovery finds a new asset."""
        cls.upsert_assets_metadata_batch([data], conn=conn)

    @classmethod
    @timed_db_operation("upsert_assets_metadata_batch", "write")
    def upsert_assets_metadata_batch(cls, assets_list, conn=None):
        """Upsert metadata for a batch of assets."""
        if not assets_list: return
        logger.debug(f"Batch upserting metadata for {len(assets_list)} assets")

        # Check if first item has buy_active/sell_active to determine query
        has_status = 'buy_active' in assets_list[0]

        if has_status:
            sql = """
                INSERT INTO assets (
                    pid, bitpanda_id, symbol, name, asset_type, asset_group, isin,
                    buy_active, sell_active, withdraw_active, deposit_active
                )
                VALUES %s
                ON CONFLICT (pid) DO UPDATE SET
                    bitpanda_id = EXCLUDED.bitpanda_id,
                    symbol = EXCLUDED.symbol,
                    name = EXCLUDED.name,
                    asset_type = EXCLUDED.asset_type,
                    asset_group = EXCLUDED.asset_group,
                    isin = EXCLUDED.isin,
                    buy_active = EXCLUDED.buy_active,
                    sell_active = EXCLUDED.sell_active,
                    withdraw_active = EXCLUDED.withdraw_active,
                    deposit_active = EXCLUDED.deposit_active,
                    updated_at = NOW()
            """
            values = [(
                a['pid'], a.get('bitpanda_id'), a['symbol'], a['name'],
                a.get('asset_type'), a.get('asset_group'), a.get('isin'),
                a.get('buy_active', False), a.get('sell_active', False),
                a.get('withdraw_active', False), a.get('deposit_active', False),
            ) for a in assets_list]
        else:
            sql = """
                INSERT INTO assets (pid, bitpanda_id, symbol, name, asset_type, asset_group, isin)
                VALUES %s
                ON CONFLICT (pid) DO UPDATE SET
                    bitpanda_id = EXCLUDED.bitpanda_id,
                    symbol = EXCLUDED.symbol,
                    name = EXCLUDED.name,
                    asset_type = EXCLUDED.asset_type,
                    asset_group = EXCLUDED.asset_group,
                    isin = EXCLUDED.isin,
                    updated_at = NOW()
            """
            values = [(
                a['pid'], a.get('bitpanda_id'), a['symbol'], a['name'],
                a.get('asset_type'), a.get('asset_group'), a.get('isin')
            ) for a in assets_list]

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        execute_values(cur, sql, values)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        with conn.cursor() as cur:
            execute_values(cur, sql, values)

    @classmethod
    @timed_db_operation("ensure_assets_batch", "write")
    def ensure_assets_batch(cls, assets_list, conn=None):
        """Insert missing assets without overwriting existing metadata."""
        if not assets_list:
            return

        sql = """
            INSERT INTO assets (pid, bitpanda_id, symbol, name, asset_type, asset_group)
            VALUES %s
            ON CONFLICT (pid) DO NOTHING
        """
        values = [(
            a['pid'],
            a.get('bitpanda_id'),
            a['symbol'],
            a['name'],
            a.get('asset_type'),
            a.get('asset_group')
        ) for a in assets_list]

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        execute_values(cur, sql, values)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        with conn.cursor() as cur:
            execute_values(cur, sql, values)

    @classmethod
    @timed_db_operation("upsert_networks_batch", "write")
    def upsert_networks_batch(cls, networks_list, conn=None):
        if not networks_list:
            return

        sql = """
            INSERT INTO networks (id, name, logo_dark)
            VALUES %s
            ON CONFLICT (id) DO UPDATE SET
                name = EXCLUDED.name,
                logo_dark = EXCLUDED.logo_dark,
                updated_at = NOW()
        """
        values = [(
            n['id'],
            n.get('name') or n['id'],
            n.get('logo_dark')
        ) for n in networks_list]

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        execute_values(cur, sql, values)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        with conn.cursor() as cur:
            execute_values(cur, sql, values)

    @classmethod
    @timed_db_operation("replace_asset_networks_snapshot", "write")
    def replace_asset_networks_snapshot(cls, rows, affected_pids, conn=None):
        if not affected_pids:
            return

        grouped_ids = {pid: set() for pid in affected_pids}
        for row in rows or []:
            grouped_ids.setdefault(row['pid'], set()).add(row['network_id'])

        connection = cls.transaction() if conn is None else contextlib.nullcontext(conn)
        with connection as conn, conn.cursor() as cur:
            if rows:
                sql = """
                    INSERT INTO asset_networks (
                        pid,
                        network_id,
                        is_deposit_allowed,
                        is_withdraw_allowed,
                        is_operational,
                        free_deposit_min_threshold,
                        wallet_deposit_fee,
                        minimum_deposit_amount,
                        wallet_withdrawal_fee,
                        minimum_withdrawal_amount,
                        max_withdrawal_amount,
                        max_withdrawal_amount_24h,
                        is_default
                    )
                    VALUES %s
                    ON CONFLICT (pid, network_id) DO UPDATE SET
                        is_deposit_allowed = EXCLUDED.is_deposit_allowed,
                        is_withdraw_allowed = EXCLUDED.is_withdraw_allowed,
                        is_operational = EXCLUDED.is_operational,
                        free_deposit_min_threshold = EXCLUDED.free_deposit_min_threshold,
                        wallet_deposit_fee = EXCLUDED.wallet_deposit_fee,
                        minimum_deposit_amount = EXCLUDED.minimum_deposit_amount,
                        wallet_withdrawal_fee = EXCLUDED.wallet_withdrawal_fee,
                        minimum_withdrawal_amount = EXCLUDED.minimum_withdrawal_amount,
                        max_withdrawal_amount = EXCLUDED.max_withdrawal_amount,
                        max_withdrawal_amount_24h = EXCLUDED.max_withdrawal_amount_24h,
                        is_default = EXCLUDED.is_default,
                        updated_at = NOW()
                """
                values = [(
                    r['pid'],
                    r['network_id'],
                    r.get('is_deposit_allowed', False),
                    r.get('is_withdraw_allowed', False),
                    r.get('is_operational', False),
                    r.get('free_deposit_min_threshold'),
                    r.get('wallet_deposit_fee'),
                    r.get('minimum_deposit_amount'),
                    r.get('wallet_withdrawal_fee'),
                    r.get('minimum_withdrawal_amount'),
                    r.get('max_withdrawal_amount'),
                    r.get('max_withdrawal_amount_24h'),
                    r.get('is_default'),
                ) for r in rows]
                execute_values(cur, sql, values)

            for pid, network_ids in grouped_ids.items():
                if network_ids:
                    cur.execute(
                        "DELETE FROM asset_networks WHERE pid = %s AND NOT (network_id = ANY(%s))",
                        (pid, list(network_ids)),
                    )
                else:
                    cur.execute("DELETE FROM asset_networks WHERE pid = %s", (pid,))

    @classmethod
    @timed_db_operation("upsert_assets_batch", "write")
    def upsert_assets_batch(cls, updates_list, conn=None):
        """Perform batch partial updates on the assets table."""
        if not updates_list:
            return
        logger.debug(f"Batch updating {len(updates_list)} assets")

        placeholders = []
        for item in updates_list:
            placeholders.append((item["pid"], "?", "Unknown"))

        grouped_updates = {}
        for item in updates_list:
            pid = item["pid"]
            updates = item["updates"]
            if not updates:
                continue
            columns = tuple(sorted(updates.keys()))
            values = [pid] + [updates[col] for col in columns]
            grouped_updates.setdefault(columns, []).append(values)

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        execute_values(
                            cur,
                            "INSERT INTO assets (pid, symbol, name) VALUES %s ON CONFLICT (pid) DO NOTHING",
                            placeholders,
                        )

                        for columns, values in grouped_updates.items():
                            set_clause = ", ".join([f"{col} = v.{col}" for col in columns] + ["updated_at = NOW()"]) 
                            update_sql = (
                                f"UPDATE assets AS a SET {set_clause} "
                                f"FROM (VALUES %s) AS v(pid, {', '.join(columns)}) "
                                "WHERE a.pid = v.pid"
                            )
                            execute_values(cur, update_sql, values)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        with conn.cursor() as cur:
            execute_values(
                cur,
                "INSERT INTO assets (pid, symbol, name) VALUES %s ON CONFLICT (pid) DO NOTHING",
                placeholders,
            )

            for columns, values in grouped_updates.items():
                set_clause = ", ".join([f"{col} = v.{col}" for col in columns] + ["updated_at = NOW()"]) 
                update_sql = (
                    f"UPDATE assets AS a SET {set_clause} "
                    f"FROM (VALUES %s) AS v(pid, {', '.join(columns)}) "
                    "WHERE a.pid = v.pid"
                )
                execute_values(cur, update_sql, values)

    @classmethod
    @timed_db_operation("get_all_assets", "read")
    def get_all_assets(cls):
        sql = "SELECT * FROM assets ORDER BY name ASC"
        with cls.get_conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql)
                return cur.fetchall()

    @classmethod
    @timed_db_operation("get_margin_poll_candidates", "read")
    def get_margin_poll_candidates(cls):
        sql = """
            SELECT a.pid, a.name, a.symbol, a.is_margin_enabled, a.max_leverage,
                   m.last_attempt_at, m.last_success_at
            FROM assets a
            LEFT JOIN margin_asset_checks m ON m.pid = a.pid
            WHERE a.is_margin_enabled OR a.max_leverage > 0
               OR LOWER(a.asset_type) LIKE '%crypto%' OR LOWER(a.asset_group) LIKE '%crypto%'
               OR (a.asset_type = 'equity' AND a.asset_group IN ('stock', 'etf', 'etc'))
            ORDER BY m.last_attempt_at ASC NULLS FIRST, a.pid
        """
        with cls.get_conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql)
                return cur.fetchall()

    @classmethod
    @timed_db_operation("record_margin_poll_attempts", "write")
    def record_margin_poll_attempts(cls, attempts, *, conn):
        if not attempts:
            return
        with conn.cursor() as cur:
            execute_values(cur, """
                INSERT INTO margin_asset_checks (pid, last_attempt_at, last_success_at)
                VALUES %s
                ON CONFLICT (pid) DO UPDATE SET
                    last_attempt_at = EXCLUDED.last_attempt_at,
                    last_success_at = COALESCE(EXCLUDED.last_success_at, margin_asset_checks.last_success_at)
            """, attempts)

    @classmethod
    @timed_db_operation("get_broker_catalog", "read")
    def get_broker_catalog(cls):
        """Return the minimal buy-active Broker catalogue for internal consumers."""
        sql = """
            SELECT
                pid AS id,
                symbol,
                name,
                asset_type AS type,
                asset_group AS "group",
                isin
            FROM assets
            WHERE buy_active = TRUE
            ORDER BY name ASC, pid ASC
        """
        with cls.get_conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql)
                return cur.fetchall()

    @classmethod
    def get_assets_map(cls):
        """Return dict of {pid: full_row_dict} for change detection."""
        rows = cls.get_all_assets()
        return {r['pid']: dict(r) for r in rows}

    @classmethod
    @timed_db_operation("get_networks_catalog", "read")
    def get_networks_catalog(cls):
        """Return stored network identities, including currently unmapped networks."""
        with cls.get_conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT id, name FROM networks")
                return cur.fetchall()

    @classmethod
    @timed_db_operation("get_networks_map_for_assets", "read")
    def get_networks_map_for_assets(cls, pids):
        if not pids:
            return {}

        sql = """
            SELECT
                an.pid,
                an.network_id,
                an.is_deposit_allowed,
                an.is_withdraw_allowed,
                an.is_operational,
                an.free_deposit_min_threshold,
                an.wallet_deposit_fee,
                an.minimum_deposit_amount,
                an.wallet_withdrawal_fee,
                an.minimum_withdrawal_amount,
                an.max_withdrawal_amount,
                an.max_withdrawal_amount_24h,
                an.is_default,
                n.name AS network_name,
                n.logo_dark AS network_logo_dark
            FROM asset_networks an
            LEFT JOIN networks n ON n.id = an.network_id
            WHERE an.pid = ANY(%s)
            ORDER BY an.pid ASC, n.name ASC, an.network_id ASC
        """

        with cls.get_conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, (pids,))
                rows = cur.fetchall()

        grouped = {}
        for row in rows:
            pid = row['pid']
            grouped.setdefault(pid, []).append({
                'id': row['network_id'],
                'name': row.get('network_name') or row['network_id'],
                'logo_dark': row.get('network_logo_dark'),
                'is_deposit_allowed': bool(row.get('is_deposit_allowed')),
                'is_withdraw_allowed': bool(row.get('is_withdraw_allowed')),
                'is_operational': bool(row.get('is_operational')),
                'free_deposit_min_threshold': row.get('free_deposit_min_threshold'),
                'wallet_deposit_fee': row.get('wallet_deposit_fee'),
                'minimum_deposit_amount': row.get('minimum_deposit_amount'),
                'wallet_withdrawal_fee': row.get('wallet_withdrawal_fee'),
                'minimum_withdrawal_amount': row.get('minimum_withdrawal_amount'),
                'max_withdrawal_amount': row.get('max_withdrawal_amount'),
                'max_withdrawal_amount_24h': row.get('max_withdrawal_amount_24h'),
                'is_default': row.get('is_default'),
            })

        return grouped

    @classmethod
    @timed_db_operation("get_assets_with_networks", "read")
    def get_assets_with_networks(cls):
        sql = """
            SELECT
                a.pid,
                a.name,
                a.symbol,
                an.network_id,
                an.is_deposit_allowed,
                an.is_withdraw_allowed,
                an.is_operational,
                an.free_deposit_min_threshold,
                an.wallet_deposit_fee,
                an.minimum_deposit_amount,
                an.wallet_withdrawal_fee,
                an.minimum_withdrawal_amount,
                an.max_withdrawal_amount,
                an.max_withdrawal_amount_24h,
                an.is_default,
                n.name AS network_name,
                n.logo_dark AS network_logo_dark
            FROM asset_networks an
            JOIN assets a ON a.pid = an.pid
            LEFT JOIN networks n ON n.id = an.network_id
            ORDER BY a.name ASC, a.symbol ASC, n.name ASC, an.network_id ASC
        """

        with cls.get_conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql)
                rows = cur.fetchall()

        grouped = {}
        for row in rows:
            pid = row['pid']
            if pid not in grouped:
                grouped[pid] = {
                    'pid': pid,
                    'name': row['name'],
                    'symbol': row['symbol'],
                    'networks': [],
                }

            grouped[pid]['networks'].append({
                'id': row['network_id'],
                'name': row.get('network_name') or row['network_id'],
                'logo_dark': row.get('network_logo_dark'),
                'is_deposit_allowed': bool(row.get('is_deposit_allowed')),
                'is_withdraw_allowed': bool(row.get('is_withdraw_allowed')),
                'is_operational': bool(row.get('is_operational')),
                'free_deposit_min_threshold': row.get('free_deposit_min_threshold'),
                'wallet_deposit_fee': row.get('wallet_deposit_fee'),
                'minimum_deposit_amount': row.get('minimum_deposit_amount'),
                'wallet_withdrawal_fee': row.get('wallet_withdrawal_fee'),
                'minimum_withdrawal_amount': row.get('minimum_withdrawal_amount'),
                'max_withdrawal_amount': row.get('max_withdrawal_amount'),
                'max_withdrawal_amount_24h': row.get('max_withdrawal_amount_24h'),
                'is_default': row.get('is_default'),
            })

        return list(grouped.values())

    @classmethod
    @timed_db_operation("get_networks_for_asset", "read")
    def get_networks_for_asset(cls, pid: str):
        asset_sql = "SELECT pid, name, symbol FROM assets WHERE pid = %s"
        networks_sql = """
            SELECT
                an.network_id,
                an.is_deposit_allowed,
                an.is_withdraw_allowed,
                an.is_operational,
                an.free_deposit_min_threshold,
                an.wallet_deposit_fee,
                an.minimum_deposit_amount,
                an.wallet_withdrawal_fee,
                an.minimum_withdrawal_amount,
                an.max_withdrawal_amount,
                an.max_withdrawal_amount_24h,
                an.is_default,
                n.name AS network_name,
                n.logo_dark AS network_logo_dark
            FROM asset_networks an
            LEFT JOIN networks n ON n.id = an.network_id
            WHERE an.pid = %s
            ORDER BY n.name ASC, an.network_id ASC
        """

        with cls.get_conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(asset_sql, (pid,))
                asset = cur.fetchone()
                if not asset:
                    return None

                cur.execute(networks_sql, (pid,))
                rows = cur.fetchall()

        return {
            'pid': asset['pid'],
            'name': asset['name'],
            'symbol': asset['symbol'],
            'networks': [
                {
                    'id': row['network_id'],
                    'name': row.get('network_name') or row['network_id'],
                    'logo_dark': row.get('network_logo_dark'),
                    'is_deposit_allowed': bool(row.get('is_deposit_allowed')),
                    'is_withdraw_allowed': bool(row.get('is_withdraw_allowed')),
                    'is_operational': bool(row.get('is_operational')),
                    'free_deposit_min_threshold': row.get('free_deposit_min_threshold'),
                    'wallet_deposit_fee': row.get('wallet_deposit_fee'),
                    'minimum_deposit_amount': row.get('minimum_deposit_amount'),
                    'wallet_withdrawal_fee': row.get('wallet_withdrawal_fee'),
                    'minimum_withdrawal_amount': row.get('minimum_withdrawal_amount'),
                    'max_withdrawal_amount': row.get('max_withdrawal_amount'),
                    'max_withdrawal_amount_24h': row.get('max_withdrawal_amount_24h'),
                    'is_default': row.get('is_default'),
                }
                for row in rows
            ],
        }

    @classmethod
    @timed_db_operation("store_updates_batch", "write")
    def store_updates_batch(cls, updates_list, conn=None):
        if not updates_list: return
        logger.debug(f"Batch storing {len(updates_list)} component updates")
        sql = "INSERT INTO component_updates (component_name, new_status, description, changed_at) VALUES %s"
        values = []
        for u in updates_list:
            values.append((
                u['component_name'],
                cls._jsonb(u['new_status']),
                cls._jsonb(u.get('description'), default={}),
                u.get('changed_at', datetime.now())
            ))

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        execute_values(cur, sql, values)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        with conn.cursor() as cur:
            execute_values(cur, sql, values)

    @classmethod
    def store_update(cls, component_name, new_status, description=None, conn=None):
        cls.store_updates_batch([{
            'component_name': component_name,
            'new_status': new_status,
            'description': description or {}
        }], conn=conn)

    @classmethod
    @timed_db_operation("register_webhook_event", "write")
    def register_webhook_event(cls, event_key: str, conn=None) -> bool:
        if not event_key:
            return True
        sql = """
            INSERT INTO webhook_events (event_key)
            VALUES (%s)
            ON CONFLICT (event_key) DO NOTHING
        """

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        cur.execute(sql, (event_key,))
                        inserted = cur.rowcount == 1
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return inserted

        with conn.cursor() as cur:
            cur.execute(sql, (event_key,))
            inserted = cur.rowcount == 1
        return inserted

    @classmethod
    @timed_db_operation("update_fetcher_status", "write")
    def update_fetcher_status(cls, fetcher_name, conn=None):
        sql = """
            INSERT INTO fetcher_status (fetcher_name, last_success_at)
            VALUES (%s, NOW())
            ON CONFLICT (fetcher_name) DO UPDATE SET
                last_success_at = EXCLUDED.last_success_at
        """

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        cur.execute(sql, (fetcher_name,))
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        with conn.cursor() as cur:
            cur.execute(sql, (fetcher_name,))

    @classmethod
    @timed_db_operation("get_fetcher_status", "read")
    def get_fetcher_status(cls):
        sql = "SELECT * FROM fetcher_status ORDER BY fetcher_name ASC"
        with cls.get_conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql)
                return cur.fetchall()

    @classmethod
    @timed_db_operation("get_asset_by_pid", "read")
    def get_asset_by_pid(cls, pid: str):
        sql = "SELECT * FROM assets WHERE pid = %s"
        with cls.get_conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, (pid,))
                return cur.fetchone()

    @classmethod
    @timed_db_operation("upsert_asset_ohlc_daily", "write")
    def upsert_asset_ohlc_daily(cls, pid: str, quote: str, candles, conn=None):
        if not candles:
            return

        sql = """
            INSERT INTO asset_ohlc_daily (
                pid,
                quote,
                candle_date,
                candle_time,
                open,
                high,
                low,
                close,
                source,
                fetched_at,
                updated_at
            )
            VALUES %s
            ON CONFLICT (pid, quote, candle_date) DO UPDATE SET
                candle_time = EXCLUDED.candle_time,
                open = EXCLUDED.open,
                high = EXCLUDED.high,
                low = EXCLUDED.low,
                close = EXCLUDED.close,
                source = EXCLUDED.source,
                fetched_at = EXCLUDED.fetched_at,
                updated_at = NOW()
        """
        values = [
            (
                pid,
                quote,
                candle["candle_date"],
                candle["candle_time"],
                candle["open"],
                candle["high"],
                candle["low"],
                candle["close"],
                candle.get("source", "bitpanda"),
                datetime.now(),
                datetime.now(),
            )
            for candle in candles
        ]

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        execute_values(cur, sql, values)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        with conn.cursor() as cur:
            execute_values(cur, sql, values)

    @classmethod
    @timed_db_operation("get_asset_ohlc_daily", "read")
    def get_asset_ohlc_daily(cls, pid: str, quote: str = "eur", days=None):
        params = [pid, quote]
        where_days = ""

        if days is not None:
            try:
                parsed_days = int(days)
            except (TypeError, ValueError):
                parsed_days = 0

            if parsed_days > 0:
                where_days = "AND candle_date >= (CURRENT_DATE - %s)"
                params.append(parsed_days - 1)

        sql = f"""
            SELECT pid, quote, candle_date, candle_time, open, high, low, close, source, fetched_at, updated_at
            FROM asset_ohlc_daily
            WHERE pid = %s AND quote = %s
            {where_days}
            ORDER BY candle_date ASC
        """

        with cls.get_conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, tuple(params))
                return cur.fetchall()

    @classmethod
    @timed_db_operation("mark_asset_ohlc_requested", "write")
    def mark_asset_ohlc_requested(cls, pid: str, quote: str = "eur", conn=None):
        sql = """
            INSERT INTO asset_ohlc_tracking (pid, quote, request_count, last_requested_at)
            VALUES (%s, %s, 1, NOW())
            ON CONFLICT (pid, quote) DO UPDATE SET
                request_count = asset_ohlc_tracking.request_count + 1,
                last_requested_at = EXCLUDED.last_requested_at
        """

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        cur.execute(sql, (pid, quote))
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        with conn.cursor() as cur:
            cur.execute(sql, (pid, quote))

    @classmethod
    @timed_db_operation("get_asset_ohlc_tracking", "read")
    def get_asset_ohlc_tracking(cls, pid: str, quote: str = "eur"):
        sql = """
            SELECT pid, quote, pinned, request_count, last_requested_at, last_refreshed_at, last_error
            FROM asset_ohlc_tracking
            WHERE pid = %s AND quote = %s
        """
        with cls.get_conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, (pid, quote))
                return cur.fetchone()

    @classmethod
    @timed_db_operation("ensure_pinned_ohlc_assets", "write")
    def ensure_pinned_ohlc_assets(cls, pinned_assets, quote: str = "eur", conn=None):
        if not pinned_assets:
            return

        sql = """
            INSERT INTO asset_ohlc_tracking (pid, quote, pinned, request_count, last_requested_at)
            VALUES %s
            ON CONFLICT (pid, quote) DO UPDATE SET
                pinned = TRUE,
                last_requested_at = GREATEST(asset_ohlc_tracking.last_requested_at, EXCLUDED.last_requested_at)
        """
        values = [(pid, quote, True, 0, datetime.now()) for pid in pinned_assets]

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        execute_values(cur, sql, values)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        with conn.cursor() as cur:
            execute_values(cur, sql, values)

    @classmethod
    @timed_db_operation("get_tracked_ohlc_assets", "read")
    def get_tracked_ohlc_assets(cls, quote: str = "eur", recent_days: int = 90, limit: int = 1000):
        try:
            safe_recent_days = max(1, int(recent_days))
        except (TypeError, ValueError):
            safe_recent_days = 90
        try:
            safe_limit = max(1, min(5000, int(limit)))
        except (TypeError, ValueError):
            safe_limit = 1000

        sql = """
            SELECT t.pid, t.quote, t.pinned, t.request_count, t.last_requested_at, t.last_refreshed_at, t.last_error,
                   a.symbol, a.name, a.asset_type, a.asset_group
            FROM asset_ohlc_tracking t
            JOIN assets a ON a.pid = t.pid
            WHERE t.quote = %s
              AND (t.pinned = TRUE OR t.last_requested_at >= NOW() - (%s * INTERVAL '1 day'))
            ORDER BY t.pinned DESC, t.last_refreshed_at ASC NULLS FIRST, t.last_requested_at DESC
            LIMIT %s
        """

        with cls.get_conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, (quote, safe_recent_days, safe_limit))
                return cur.fetchall()

    @classmethod
    @timed_db_operation("mark_asset_ohlc_refreshed", "write")
    def mark_asset_ohlc_refreshed(cls, pid: str, quote: str = "eur", error: str | None = None, conn=None):
        if error:
            sql = """
                INSERT INTO asset_ohlc_tracking (pid, quote, last_refreshed_at, last_error)
                VALUES (%s, %s, NOW(), %s)
                ON CONFLICT (pid, quote) DO UPDATE SET
                    last_refreshed_at = EXCLUDED.last_refreshed_at,
                    last_error = EXCLUDED.last_error
            """
            params = (pid, quote, error[:1000])
        else:
            sql = """
                INSERT INTO asset_ohlc_tracking (pid, quote, last_refreshed_at, last_error)
                VALUES (%s, %s, NOW(), NULL)
                ON CONFLICT (pid, quote) DO UPDATE SET
                    last_refreshed_at = EXCLUDED.last_refreshed_at,
                    last_error = NULL
            """
            params = (pid, quote)

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        cur.execute(sql, params)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        with conn.cursor() as cur:
            cur.execute(sql, params)

    @classmethod
    @timed_db_operation("enqueue_notification", "write")
    def enqueue_notification(cls, component_name, new_status, description=None, source: str = "unknown", conn=None):
        sql = """
            INSERT INTO notification_outbox (source, component_name, new_status, description, status)
            VALUES (%s, %s, %s, %s, 'pending')
        """
        payload_status = cls._jsonb(new_status)
        payload_description = cls._jsonb(description, default={})

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        cur.execute(sql, (source, component_name, payload_status, payload_description))
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        with conn.cursor() as cur:
            cur.execute(sql, (source, component_name, payload_status, payload_description))

    @classmethod
    @timed_db_operation("enqueue_notifications_batch", "write")
    def enqueue_notifications_batch(cls, notifications, conn=None):
        if not notifications:
            return

        sql = """
            INSERT INTO notification_outbox (source, component_name, new_status, description, status)
            VALUES %s
        """
        values = [
            (
                item.get("source", "unknown"),
                item["component_name"],
                cls._jsonb(item["new_status"]),
                cls._jsonb(item.get("description"), default={}),
                "pending",
            )
            for item in notifications
        ]

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        execute_values(cur, sql, values)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        with conn.cursor() as cur:
            execute_values(cur, sql, values)

    @classmethod
    @timed_db_operation("get_pending_notifications", "read")
    def get_pending_notifications(cls, limit: int = 500):
        try:
            safe_limit = max(1, int(limit))
        except (TypeError, ValueError):
            safe_limit = 500

        sql = """
            SELECT id, source, component_name, new_status, description, attempts, created_at
            FROM notification_outbox
            WHERE status = 'pending'
            ORDER BY created_at ASC, id ASC
            LIMIT %s
        """
        with cls.get_conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, (safe_limit,))
                return cur.fetchall()

    @classmethod
    @timed_db_operation("mark_notification_sent", "write")
    def mark_notification_sent(cls, notification_id: int, conn=None):
        sql = """
            UPDATE notification_outbox
            SET status = 'sent', sent_at = NOW(), last_error = NULL
            WHERE id = %s
        """

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        cur.execute(sql, (notification_id,))
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        with conn.cursor() as cur:
            cur.execute(sql, (notification_id,))

    @classmethod
    @timed_db_operation("mark_notification_retry", "write")
    def mark_notification_retry(cls, notification_id: int, error_message: str, conn=None):
        sql = """
            UPDATE notification_outbox
            SET attempts = attempts + 1,
                last_error = %s,
                status = 'pending'
            WHERE id = %s
        """

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        cur.execute(sql, (error_message[:1000], notification_id))
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        with conn.cursor() as cur:
            cur.execute(sql, (error_message[:1000], notification_id))

    @classmethod
    @timed_db_operation("mark_notification_failed", "write")
    def mark_notification_failed(cls, notification_id: int, error_message: str, conn=None):
        sql = """
            UPDATE notification_outbox
            SET attempts = attempts + 1,
                last_error = %s,
                status = 'failed'
            WHERE id = %s
        """

        owns_conn = conn is None
        if owns_conn:
            with cls.get_conn() as conn:
                try:
                    with conn.cursor() as cur:
                        cur.execute(sql, (error_message[:1000], notification_id))
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        with conn.cursor() as cur:
            cur.execute(sql, (error_message[:1000], notification_id))

    @classmethod
    @timed_db_operation("get_recent_updates", "read")
    def get_recent_updates(cls, limit: int = 1000):
        try:
            parsed_limit = int(limit)
        except (TypeError, ValueError):
            parsed_limit = 1000

        safe_limit = max(1, min(5000, parsed_limit))

        sql = """
            SELECT id, component_name, new_status, description, changed_at
            FROM component_updates
            ORDER BY changed_at DESC, id DESC
            LIMIT %s
        """

        with cls.get_conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, (safe_limit,))
                return cur.fetchall()
