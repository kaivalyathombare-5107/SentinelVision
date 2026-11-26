"""
SentinelVision Multi-Tenant Database Layer (PostgreSQL on Neon)
=============================================================
Architecture:
  1. Multi-Tenant: every table has `org_id` with query-layer tenant filtering.
  2. Google OAuth + Local Auth: `users` supports verified `google_sub` + `email`
     with automatic isolated `org_id` assignment (`usr_<hex>`).
  3. Structured Metadata Only: NO image binaries stored in the database.
     Image files live in Neon Object Storage (S3). Database stores only references:
     `snapshot_key`, `thumbnail_key`, `snapshot_url`, `thumbnail_url`.
  4. Daily Range-Partitioned Occurrences: `occurrences` is partitioned by UTC day
     (`PARTITION BY RANGE (timestamp)`) so 72-hour expiration drops whole partitions
     (`DROP TABLE`) with zero MVCC dead-tuple bloat or VACUUM overhead.
  5. Consolidated & Batched Writes: CTE-based single-round-trip `record_occurrence`,
     single-query `get_stats`, and bulk `UNNEST` `flush_presence_batch`.
"""

import json
import logging
import re
import secrets
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import psycopg2
import psycopg2.extras
import psycopg2.pool

logger = logging.getLogger("database")

_PARTITION_NAME_RE = re.compile(r"^occurrences_(\d{4})_(\d{2})_(\d{2})$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _partition_bounds_for_day(day: date) -> Tuple[str, str, str]:
    """Return (table_name, start_iso_utc, end_iso_utc) for a UTC calendar day."""
    start_dt = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    end_dt = start_dt + timedelta(days=1)
    tbl = f"occurrences_{day.strftime('%Y_%m_%d')}"
    return tbl, start_dt.isoformat(), end_dt.isoformat()


class SurveillanceDB:
    """Multi-tenant PostgreSQL surveillance repository for Neon."""

    def __init__(self, dsn: str, unpooled_dsn: Optional[str] = None):
        self.dsn = dsn
        self.unpooled_dsn = unpooled_dsn or dsn
        self._pool_lock = threading.Lock()
        self._conn_last_used: Dict[int, float] = {}
        self._pool = self._run_with_connect_retry(
            lambda: psycopg2.pool.ThreadedConnectionPool(
                minconn=1,
                maxconn=10,
                dsn=self.dsn,
                connect_timeout=20,
                cursor_factory=psycopg2.extras.RealDictCursor,
            ),
            "connection pool initialization",
        )
        self._init_db()

    @staticmethod
    def _run_with_connect_retry(fn, label: str, attempts: int = 3):
        """Retry transient Postgres connection errors (e.g. Neon scale-to-zero cold start)."""
        last_err: Optional[Exception] = None
        for attempt in range(1, attempts + 1):
            try:
                return fn()
            except psycopg2.OperationalError as exc:
                last_err = exc
                if attempt == attempts:
                    raise
                delay = float(attempt)
                logger.warning(
                    "Neon Postgres %s failed (attempt %d/%d): %s; retrying in %.1fs",
                    label,
                    attempt,
                    attempts,
                    exc,
                    delay,
                )
                time.sleep(delay)
        raise last_err  # pragma: no cover

    # ------------------------------------------------------------------
    # Internal connection helpers
    # ------------------------------------------------------------------

    @contextmanager
    def _connect(self):
        conn = self._pool.getconn()
        broken = False
        try:
            with self._pool_lock:
                last_used = self._conn_last_used.get(id(conn), 0.0)
            if conn.closed:
                raise psycopg2.InterfaceError("Pooled connection closed")
            if time.time() - last_used > 30.0:
                with conn.cursor() as chk:
                    chk.execute("SELECT 1")
                conn.commit()
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            with self._pool_lock:
                self._conn_last_used.pop(id(conn), None)
            self._pool.putconn(conn, close=True)
            conn = self._pool.getconn()

        try:
            yield conn
            if not conn.closed:
                with self._pool_lock:
                    self._conn_last_used[id(conn)] = time.time()
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            broken = True
            with self._pool_lock:
                self._conn_last_used.pop(id(conn), None)
            raise
        except Exception:
            if not conn.closed:
                try:
                    conn.rollback()
                except Exception:
                    broken = True
            raise
        finally:
            self._pool.putconn(conn, close=broken)

    @contextmanager
    def _connect_direct(self):
        """Use direct (unpooled) connection for DDL / schema migrations."""
        conn = self._run_with_connect_retry(
            lambda: psycopg2.connect(
                self.unpooled_dsn,
                connect_timeout=20,
                cursor_factory=psycopg2.extras.RealDictCursor,
            ),
            "direct connection",
        )
        try:
            yield conn
        except Exception:
            if not conn.closed:
                conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect_direct() as conn:
            with conn.cursor() as cur:
                # 1. Users table (supports both Google OAuth and optional Admin bootstrap)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        id            SERIAL PRIMARY KEY,
                        org_id        VARCHAR(64) NOT NULL DEFAULT 'org_default',
                        username      VARCHAR(64) NOT NULL UNIQUE,
                        password_hash TEXT,
                        email         VARCHAR(255),
                        google_sub    VARCHAR(128),
                        auth_provider VARCHAR(32) NOT NULL DEFAULT 'local',
                        display_name  VARCHAR(128),
                        avatar_url    TEXT,
                        role          VARCHAR(32) NOT NULL DEFAULT 'admin',
                        created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                    ALTER TABLE users ALTER COLUMN password_hash DROP NOT NULL;
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS org_id VARCHAR(64) NOT NULL DEFAULT 'org_default';
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS role VARCHAR(32) NOT NULL DEFAULT 'admin';
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS email VARCHAR(255);
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS google_sub VARCHAR(128);
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS neon_auth_id VARCHAR(128);
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS auth_provider VARCHAR(32) NOT NULL DEFAULT 'local';
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS display_name VARCHAR(128);
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar_url TEXT;

                    CREATE INDEX IF NOT EXISTS idx_users_org ON users(org_id, username);
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_unique
                        ON users(email) WHERE email IS NOT NULL;
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_users_google_sub_unique
                        ON users(google_sub) WHERE google_sub IS NOT NULL;
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_users_neon_auth_id_unique
                        ON users(neon_auth_id) WHERE neon_auth_id IS NOT NULL;
                """)

                # 2. Cameras registry (tenant-scoped cameras)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS cameras (
                        id            SERIAL PRIMARY KEY,
                        camera_id     VARCHAR(64) NOT NULL,
                        org_id        VARCHAR(64) NOT NULL,
                        owner_user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
                        name          VARCHAR(128) NOT NULL DEFAULT 'Main Camera',
                        source_url    TEXT NOT NULL DEFAULT '0',
                        is_active     BOOLEAN NOT NULL DEFAULT TRUE,
                        created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        UNIQUE (org_id, camera_id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_cameras_org ON cameras(org_id, created_at ASC);
                """)

                # 3. Visitors table (persistent profiles + face gallery per org)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS visitors (
                        id                 SERIAL PRIMARY KEY,
                        org_id             VARCHAR(64) NOT NULL DEFAULT 'org_default',
                        user_id            INTEGER REFERENCES users(id) ON DELETE CASCADE,
                        name               TEXT NOT NULL,
                        embedding          TEXT NOT NULL,
                        embedding_type     TEXT NOT NULL,
                        gallery_embeddings TEXT,
                        snapshot_key       TEXT,
                        thumbnail_key      TEXT,
                        snapshot_url       TEXT,
                        thumbnail_url      TEXT,
                        visit_count        INTEGER NOT NULL DEFAULT 1,
                        first_seen         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        last_seen          TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                    ALTER TABLE visitors ADD COLUMN IF NOT EXISTS org_id VARCHAR(64) NOT NULL DEFAULT 'org_default';
                    ALTER TABLE visitors ADD COLUMN IF NOT EXISTS snapshot_key TEXT;
                    ALTER TABLE visitors ADD COLUMN IF NOT EXISTS thumbnail_key TEXT;
                    ALTER TABLE visitors ADD COLUMN IF NOT EXISTS snapshot_url TEXT;
                    ALTER TABLE visitors ADD COLUMN IF NOT EXISTS thumbnail_url TEXT;

                    CREATE INDEX IF NOT EXISTS idx_visitors_org_last_seen ON visitors(org_id, last_seen DESC);
                    CREATE INDEX IF NOT EXISTS idx_visitors_org_user ON visitors(org_id, user_id);
                """)

                # 4. Daily range-partitioned Occurrences table (ephemeral 72h window)
                self._ensure_partitioned_occurrences(cur)
                self._ensure_daily_partitions_cur(cur, days_back=3, days_ahead=2)

                # 5. Compatibility view over occurrences
                cur.execute("""
                    DO $$
                    BEGIN
                        BEGIN
                            DROP VIEW IF EXISTS visit_events CASCADE;
                        EXCEPTION WHEN wrong_object_type THEN
                            DROP TABLE IF EXISTS visit_events CASCADE;
                        END;
                    END $$;

                    CREATE VIEW visit_events AS
                    SELECT
                        occurrence_id AS id,
                        occurrence_id,
                        org_id,
                        user_id,
                        camera_id,
                        visitor_id,
                        timestamp,
                        event_type,
                        snapshot_key,
                        thumbnail_key,
                        snapshot_url,
                        thumbnail_url,
                        confidence,
                        tags,
                        reviewed_flag,
                        track_id,
                        is_recurring,
                        deleted_at
                    FROM occurrences;
                """)
            conn.commit()
        logger.info("Multi-tenant partitioned database schema ensured.")

    def _ensure_partitioned_occurrences(self, cur) -> None:
        """Create or transparently migrate `occurrences` to daily range partitioning."""
        cur.execute("""
            SELECT EXISTS (
                SELECT 1 FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = 'occurrences'
            ) AS table_exists,
            EXISTS (
                SELECT 1 FROM pg_partitioned_table pt
                JOIN pg_class c ON c.oid = pt.partrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = 'occurrences'
            ) AS is_partitioned;
        """)
        info = cur.fetchone()
        table_exists = bool(info["table_exists"])
        is_partitioned = bool(info["is_partitioned"])

        if table_exists and is_partitioned:
            return

        if table_exists and not is_partitioned:
            logger.info("Migrating existing occurrences table to daily range-partitioned layout...")
            cur.execute("""
                DO $$
                BEGIN
                    BEGIN
                        DROP VIEW IF EXISTS visit_events CASCADE;
                    EXCEPTION WHEN wrong_object_type THEN
                        DROP TABLE IF EXISTS visit_events CASCADE;
                    END;
                END $$;
            """)
            cur.execute("DROP TABLE IF EXISTS occurrences_legacy CASCADE;")
            cur.execute("ALTER TABLE occurrences RENAME TO occurrences_legacy;")
            cur.execute("""
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_class WHERE relname = 'occurrences_occurrence_id_seq' AND relkind = 'S') THEN
                        EXECUTE 'ALTER SEQUENCE occurrences_occurrence_id_seq OWNED BY NONE';
                    END IF;
                END $$;
            """)
            cur.execute("DROP INDEX IF EXISTS idx_occurrences_org_cam_time;")
            cur.execute("DROP INDEX IF EXISTS idx_occurrences_org_visitor;")
            cur.execute("DROP INDEX IF EXISTS idx_occurrences_org_time;")

        cur.execute("""
            CREATE SEQUENCE IF NOT EXISTS occurrences_occurrence_id_seq;
            CREATE TABLE IF NOT EXISTS occurrences (
                occurrence_id BIGINT NOT NULL DEFAULT nextval('occurrences_occurrence_id_seq'),
                org_id        VARCHAR(64) NOT NULL DEFAULT 'org_default',
                user_id       INTEGER REFERENCES users(id) ON DELETE CASCADE,
                camera_id     VARCHAR(64) NOT NULL DEFAULT 'cam-01',
                visitor_id    INTEGER REFERENCES visitors(id) ON DELETE SET NULL,
                timestamp     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                event_type    VARCHAR(64) NOT NULL DEFAULT 'visitor_detection',
                snapshot_key  TEXT,
                thumbnail_key TEXT,
                snapshot_url  TEXT,
                thumbnail_url TEXT,
                confidence    REAL NOT NULL DEFAULT 0.0,
                tags          TEXT[] DEFAULT ARRAY['person']::TEXT[],
                reviewed_flag BOOLEAN NOT NULL DEFAULT FALSE,
                track_id      INTEGER DEFAULT 0,
                is_recurring  BOOLEAN NOT NULL DEFAULT FALSE,
                deleted_at    TIMESTAMPTZ DEFAULT NULL,
                PRIMARY KEY (occurrence_id, timestamp)
            ) PARTITION BY RANGE (timestamp);

            ALTER SEQUENCE occurrences_occurrence_id_seq OWNED BY occurrences.occurrence_id;

            CREATE TABLE IF NOT EXISTS occurrences_default
                PARTITION OF occurrences DEFAULT;

            CREATE INDEX IF NOT EXISTS idx_occurrences_org_cam_time
                ON occurrences(org_id, camera_id, timestamp DESC);
            CREATE INDEX IF NOT EXISTS idx_occurrences_org_visitor
                ON occurrences(org_id, visitor_id, timestamp DESC);
            CREATE INDEX IF NOT EXISTS idx_occurrences_org_time
                ON occurrences(org_id, timestamp DESC);
        """)

        # Ensure partitions exist before copying legacy data
        self._ensure_daily_partitions_cur(cur, days_back=4, days_ahead=2)

        if table_exists and not is_partitioned:
            cur.execute("""
                INSERT INTO occurrences (
                    occurrence_id, org_id, user_id, camera_id, visitor_id, timestamp, event_type,
                    snapshot_key, thumbnail_key, snapshot_url, thumbnail_url,
                    confidence, tags, reviewed_flag, track_id, is_recurring, deleted_at
                )
                SELECT
                    occurrence_id, org_id, user_id, camera_id, visitor_id, timestamp, event_type,
                    snapshot_key, thumbnail_key, snapshot_url, thumbnail_url,
                    confidence, tags, reviewed_flag, track_id, is_recurring, deleted_at
                FROM occurrences_legacy
                WHERE timestamp >= NOW() - INTERVAL '72 hours';
            """)
            cur.execute("""
                SELECT setval(
                    'occurrences_occurrence_id_seq',
                    GREATEST(COALESCE((SELECT MAX(occurrence_id) FROM occurrences), 1),
                             COALESCE((SELECT MAX(occurrence_id) FROM occurrences_legacy), 1))
                );
            """)
            cur.execute("DROP TABLE IF EXISTS occurrences_legacy CASCADE;")
            logger.info("Migrated occurrences to partitioned table successfully.")

    def _ensure_daily_partitions_cur(self, cur, days_back: int = 3, days_ahead: int = 2) -> List[str]:
        today = datetime.now(timezone.utc).date()
        created: List[str] = []
        for offset in range(-days_back, days_ahead + 1):
            day = today + timedelta(days=offset)
            tbl, start_iso, end_iso = _partition_bounds_for_day(day)
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {tbl}
                PARTITION OF occurrences
                FOR VALUES FROM ('{start_iso}') TO ('{end_iso}');
                """
            )
            created.append(tbl)
        return created

    def ensure_daily_partitions(self, days_back: int = 3, days_ahead: int = 2) -> List[str]:
        """Public helper to ensure daily partitions around today UTC."""
        with self._connect_direct() as conn:
            with conn.cursor() as cur:
                created = self._ensure_daily_partitions_cur(cur, days_back=days_back, days_ahead=days_ahead)
            conn.commit()
        return created

    # ------------------------------------------------------------------
    # Auth / User management (Google OAuth + Optional Local Admin)
    # ------------------------------------------------------------------

    def create_user(
        self,
        username: str,
        password_hash: Optional[str],
        org_id: str = "org_default",
        role: str = "admin",
        email: Optional[str] = None,
        google_sub: Optional[str] = None,
        auth_provider: str = "local",
        display_name: Optional[str] = None,
        avatar_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO users (
                        org_id, username, password_hash, email, google_sub,
                        auth_provider, display_name, avatar_url, role
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id, org_id, username, email, auth_provider, display_name, avatar_url, role, created_at
                    """,
                    (org_id, username, password_hash, email, google_sub, auth_provider, display_name, avatar_url, role),
                )
                row = cur.fetchone()
            conn.commit()
        return dict(row)

    def _upsert_external_user(
        self,
        *,
        provider: str,
        id_column: str,
        external_id: str,
        email: str,
        display_name: Optional[str] = None,
        avatar_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Find or provision an isolated tenant user for an external identity provider."""
        if id_column not in ("google_sub", "neon_auth_id"):
            raise ValueError(f"Unsupported external id column: {id_column}")

        norm_email = email.strip().lower()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT id, org_id, username, email, google_sub, neon_auth_id,
                           auth_provider, display_name, avatar_url, role
                    FROM users
                    WHERE {id_column} = %s OR (email = %s AND email IS NOT NULL)
                    LIMIT 1
                    """,
                    (external_id, norm_email),
                )
                existing = cur.fetchone()
                if existing:
                    cur.execute(
                        f"""
                        UPDATE users
                        SET {id_column} = COALESCE({id_column}, %s),
                            email = COALESCE(email, %s),
                            display_name = COALESCE(%s, display_name),
                            avatar_url = COALESCE(%s, avatar_url),
                            auth_provider = %s
                        WHERE id = %s
                        RETURNING id, org_id, username, email, google_sub, neon_auth_id,
                                  auth_provider, display_name, avatar_url, role
                        """,
                        (external_id, norm_email, display_name, avatar_url, provider, existing["id"]),
                    )
                    row = cur.fetchone()
                    conn.commit()
                    return dict(row)

                # Derive clean unique username bounded to 64 chars
                base_un = re.sub(r"[^a-zA-Z0-9._-]", "_", norm_email.split("@")[0])[:40] or "user"
                candidate_un = base_un
                cur.execute("SELECT 1 FROM users WHERE username = %s", (candidate_un,))
                if cur.fetchone() is not None:
                    candidate_un = f"{base_un[:48]}_{secrets.token_hex(4)}"

                isolated_org_id = f"usr_{secrets.token_hex(8)}"
                cur.execute(
                    f"""
                    INSERT INTO users (
                        org_id, username, password_hash, email, {id_column},
                        auth_provider, display_name, avatar_url, role
                    )
                    VALUES (%s, %s, NULL, %s, %s, %s, %s, %s, 'owner')
                    RETURNING id, org_id, username, email, google_sub, neon_auth_id,
                              auth_provider, display_name, avatar_url, role
                    """,
                    (
                        isolated_org_id,
                        candidate_un,
                        norm_email,
                        external_id,
                        provider,
                        display_name or candidate_un,
                        avatar_url,
                    ),
                )
                row = cur.fetchone()
                # Create default camera slot scoped exclusively to this new tenant
                cur.execute(
                    """
                    INSERT INTO cameras (camera_id, org_id, owner_user_id, name, source_url, is_active)
                    VALUES ('cam-01', %s, %s, 'Primary Camera', '0', TRUE)
                    ON CONFLICT (org_id, camera_id) DO NOTHING
                    """,
                    (isolated_org_id, row["id"]),
                )
            conn.commit()
        logger.info("Provisioned new %s tenant user '%s' (org=%s).", provider, norm_email, isolated_org_id)
        return dict(row)

    def upsert_google_user(
        self,
        google_sub: str,
        email: str,
        display_name: Optional[str] = None,
        avatar_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Find or create an isolated tenant user for a verified Google identity."""
        return self._upsert_external_user(
            provider="google",
            id_column="google_sub",
            external_id=google_sub,
            email=email,
            display_name=display_name,
            avatar_url=avatar_url,
        )

    def upsert_neon_auth_user(
        self,
        neon_auth_id: str,
        email: str,
        display_name: Optional[str] = None,
        avatar_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Find or create an isolated tenant user for a verified Neon Auth identity."""
        return self._upsert_external_user(
            provider="neon_auth",
            id_column="neon_auth_id",
            external_id=neon_auth_id,
            email=email,
            display_name=display_name,
            avatar_url=avatar_url,
        )

    def get_user_by_username(self, username: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, org_id, username, password_hash, email, google_sub,
                           auth_provider, display_name, avatar_url, role
                    FROM users WHERE username = %s
                    """,
                    (username,),
                )
                row = cur.fetchone()
        return dict(row) if row else None

    def get_user_by_id(self, user_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, org_id, username, email, google_sub,
                           auth_provider, display_name, avatar_url, role
                    FROM users WHERE id = %s
                    """,
                    (user_id,),
                )
                row = cur.fetchone()
        return dict(row) if row else None

    def ensure_admin_user(
        self,
        username: str,
        password_hash: str,
        org_id: str = "org_default",
        role: str = "admin",
    ) -> None:
        """Create initial admin user if not existing."""
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM users WHERE username = %s", (username,))
                row = cur.fetchone()
                if row is None:
                    cur.execute(
                        """
                        INSERT INTO users (org_id, username, password_hash, auth_provider, display_name, role)
                        VALUES (%s, %s, %s, 'local', %s, %s)
                        RETURNING id
                        """,
                        (org_id, username, password_hash, username, role),
                    )
                    uid = cur.fetchone()["id"]
                    logger.info("Admin user '%s' initialized in org '%s'.", username, org_id)
                else:
                    uid = row["id"]
                cur.execute(
                    """
                    INSERT INTO cameras (camera_id, org_id, owner_user_id, name, source_url, is_active)
                    VALUES ('cam-01', %s, %s, 'Primary Camera', '0', TRUE)
                    ON CONFLICT (org_id, camera_id) DO NOTHING
                    """,
                    (org_id, uid),
                )
            conn.commit()

    # ------------------------------------------------------------------
    # Camera Registry (Tenant-Scoped)
    # ------------------------------------------------------------------

    def list_cameras(self, org_id: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT camera_id, org_id, owner_user_id, name, source_url, is_active, created_at
                    FROM cameras
                    WHERE org_id = %s
                    ORDER BY created_at ASC
                    """,
                    (org_id,),
                )
                rows = cur.fetchall()
        return [
            {
                "camera_id": r["camera_id"],
                "org_id": r["org_id"],
                "owner_user_id": r["owner_user_id"],
                "name": r["name"],
                "source_url": r["source_url"],
                "is_active": bool(r["is_active"]),
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]

    def get_camera(self, org_id: str, camera_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT camera_id, org_id, owner_user_id, name, source_url, is_active, created_at
                    FROM cameras
                    WHERE org_id = %s AND camera_id = %s
                    """,
                    (org_id, camera_id),
                )
                row = cur.fetchone()
        if not row:
            return None
        return {
            "camera_id": row["camera_id"],
            "org_id": row["org_id"],
            "owner_user_id": row["owner_user_id"],
            "name": row["name"],
            "source_url": row["source_url"],
            "is_active": bool(row["is_active"]),
            "created_at": str(row["created_at"]),
        }

    def upsert_camera(
        self,
        org_id: str,
        owner_user_id: int,
        camera_id: str,
        source_url: str,
        name: str = "CCTV Camera",
    ) -> Dict[str, Any]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO cameras (camera_id, org_id, owner_user_id, name, source_url, is_active)
                    VALUES (%s, %s, %s, %s, %s, TRUE)
                    ON CONFLICT (org_id, camera_id) DO UPDATE
                        SET source_url = EXCLUDED.source_url,
                            name = COALESCE(NULLIF(EXCLUDED.name, ''), cameras.name),
                            is_active = TRUE
                    RETURNING camera_id, org_id, owner_user_id, name, source_url, is_active, created_at
                    """,
                    (camera_id, org_id, owner_user_id, name, source_url),
                )
                row = cur.fetchone()
            conn.commit()
        return {
            "camera_id": row["camera_id"],
            "org_id": row["org_id"],
            "owner_user_id": row["owner_user_id"],
            "name": row["name"],
            "source_url": row["source_url"],
            "is_active": bool(row["is_active"]),
            "created_at": str(row["created_at"]),
        }

    def delete_camera(self, org_id: str, camera_id: str) -> bool:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM cameras WHERE org_id = %s AND camera_id = %s",
                    (org_id, camera_id),
                )
                deleted = cur.rowcount > 0
            conn.commit()
        return deleted

    # ------------------------------------------------------------------
    # Visitor Embedding Gallery
    # ------------------------------------------------------------------

    def get_all_embeddings(
        self, embedding_type: str, org_id: str = "org_default"
    ) -> List[Tuple[int, str, List[np.ndarray], str, int]]:
        """Return all visitor embeddings scoped to org_id."""
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, name, embedding, gallery_embeddings, last_seen, visit_count
                    FROM visitors
                    WHERE embedding_type = %s AND org_id = %s
                    """,
                    (embedding_type, org_id),
                )
                rows = cur.fetchall()
        result = []
        for r in rows:
            mean_vec = np.array(json.loads(r["embedding"]), dtype=np.float32)
            if r["gallery_embeddings"]:
                try:
                    gallery = [np.array(v, dtype=np.float32) for v in json.loads(r["gallery_embeddings"])]
                except Exception:
                    gallery = [mean_vec]
            else:
                gallery = [mean_vec]
            result.append((r["id"], r["name"], gallery, str(r["last_seen"]), r["visit_count"]))
        return result

    # ------------------------------------------------------------------
    # Visitor CRUD
    # ------------------------------------------------------------------

    def create_visitor(
        self,
        embedding: np.ndarray,
        embedding_type: str,
        org_id: str = "org_default",
        user_id: int = 1,
        snapshot_key: Optional[str] = None,
        thumbnail_key: Optional[str] = None,
        snapshot_url: Optional[str] = None,
        thumbnail_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        now = _now_iso()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO visitors (
                        id, org_id, user_id, name, embedding, embedding_type,
                        snapshot_key, thumbnail_key, snapshot_url, thumbnail_url,
                        visit_count, first_seen, last_seen
                    )
                    SELECT
                        seq_id, %s, %s, 'Visitor #' || seq_id, %s, %s,
                        %s, %s, %s, %s,
                        1, NOW(), NOW()
                    FROM (
                        SELECT nextval(pg_get_serial_sequence('visitors', 'id')) AS seq_id
                    ) AS s
                    RETURNING id, name
                    """,
                    (
                        org_id,
                        user_id,
                        json.dumps(embedding.tolist()),
                        embedding_type,
                        snapshot_key,
                        thumbnail_key,
                        snapshot_url,
                        thumbnail_url,
                    ),
                )
                row = cur.fetchone()
                visitor_id = row["id"]
                default_name = row["name"]
            conn.commit()

        return {
            "id": visitor_id,
            "org_id": org_id,
            "user_id": user_id,
            "name": default_name,
            "snapshot_key": snapshot_key,
            "thumbnail_key": thumbnail_key,
            "snapshot_url": snapshot_url,
            "thumbnail_url": thumbnail_url,
            "visit_count": 1,
            "is_recurring": False,
            "first_seen": now,
            "last_seen": now,
        }

    def update_visitor_presence(
        self,
        visitor_id: int,
        gallery_embeddings: Optional[List[np.ndarray]] = None,
    ) -> None:
        with self._connect() as conn:
            with conn.cursor() as cur:
                if gallery_embeddings is not None:
                    gallery_json = json.dumps([v.tolist() for v in gallery_embeddings])
                    cur.execute(
                        "UPDATE visitors SET last_seen = NOW(), gallery_embeddings = %s WHERE id = %s",
                        (gallery_json, visitor_id),
                    )
                else:
                    cur.execute("UPDATE visitors SET last_seen = NOW() WHERE id = %s", (visitor_id,))
            conn.commit()

    def flush_presence_batch(self, batch: List[Tuple[int, float]]) -> int:
        """
        Coalesced batch UPDATE for tracked visitor heartbeats.
        Replaces per-5s single-row presence writes with 1 bulk UNNEST statement.
        """
        if not batch:
            return 0
        dedup: Dict[int, float] = {}
        for vid, ts_epoch in batch:
            if vid > 0 and ts_epoch > dedup.get(vid, 0.0):
                dedup[vid] = ts_epoch
        if not dedup:
            return 0

        ids = list(dedup.keys())
        timestamps = [datetime.fromtimestamp(ts, tz=timezone.utc) for ts in dedup.values()]

        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE visitors AS v
                    SET last_seen = GREATEST(v.last_seen, d.ts)
                    FROM (
                        SELECT UNNEST(%s::int[]) AS id,
                               UNNEST(%s::timestamptz[]) AS ts
                    ) AS d
                    WHERE v.id = d.id
                    """,
                    (ids, timestamps),
                )
                updated = cur.rowcount
            conn.commit()
        return updated

    def list_visitors(self, org_id: str = "org_default", user_id: Optional[int] = None) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                if user_id is not None:
                    cur.execute(
                        """
                        SELECT id, org_id, user_id, name, snapshot_key, thumbnail_key, snapshot_url, thumbnail_url,
                               visit_count, first_seen, last_seen
                        FROM visitors
                        WHERE org_id = %s AND user_id = %s
                        ORDER BY last_seen DESC
                        LIMIT 200
                        """,
                        (org_id, user_id),
                    )
                else:
                    cur.execute(
                        """
                        SELECT id, org_id, user_id, name, snapshot_key, thumbnail_key, snapshot_url, thumbnail_url,
                               visit_count, first_seen, last_seen
                        FROM visitors
                        WHERE org_id = %s
                        ORDER BY last_seen DESC
                        LIMIT 200
                        """,
                        (org_id,),
                    )
                rows = cur.fetchall()
        return [
            {
                "id": r["id"],
                "org_id": r["org_id"],
                "user_id": r["user_id"],
                "name": r["name"],
                "snapshot_key": r["snapshot_key"],
                "thumbnail_key": r["thumbnail_key"],
                "snapshot_url": r["snapshot_url"],
                "thumbnail_url": r["thumbnail_url"],
                "visit_count": r["visit_count"],
                "is_recurring": r["visit_count"] > 1,
                "first_seen": str(r["first_seen"]),
                "last_seen": str(r["last_seen"]),
            }
            for r in rows
        ]

    def rename_visitor(self, visitor_id: int, new_name: str, org_id: str = "org_default") -> bool:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE visitors SET name = %s WHERE id = %s AND org_id = %s",
                    (new_name.strip(), visitor_id, org_id),
                )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    # ------------------------------------------------------------------
    # Occurrences (Metadata records in daily partitioned table)
    # ------------------------------------------------------------------

    def record_occurrence(
        self,
        visitor_id: int,
        track_id: int,
        confidence: float,
        is_recurring: bool,
        org_id: str = "org_default",
        user_id: int = 1,
        camera_id: str = "cam-01",
        snapshot_key: Optional[str] = None,
        thumbnail_key: Optional[str] = None,
        snapshot_url: Optional[str] = None,
        thumbnail_url: Optional[str] = None,
        event_type: str = "visitor_detection",
        tags: Optional[List[str]] = None,
        increment_visit: bool = True,
        updated_embedding: Optional[np.ndarray] = None,
        gallery_embeddings: Optional[List[np.ndarray]] = None,
    ) -> Dict[str, Any]:
        """Record an occurrence in a single CTE round-trip. Enforces tenant isolation."""
        tag_list = tags or ["person"]
        emb_json = json.dumps(updated_embedding.tolist()) if updated_embedding is not None else None
        gal_json = (
            json.dumps([v.tolist() for v in gallery_embeddings])
            if gallery_embeddings is not None
            else None
        )
        rounded_conf = round(confidence, 3)

        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    WITH updated_visitor AS (
                        UPDATE visitors
                        SET
                            visit_count = visit_count + CASE WHEN %s THEN 1 ELSE 0 END,
                            last_seen = NOW(),
                            snapshot_key = COALESCE(%s, snapshot_key),
                            thumbnail_key = COALESCE(%s, thumbnail_key),
                            snapshot_url = COALESCE(%s, snapshot_url),
                            thumbnail_url = COALESCE(%s, thumbnail_url),
                            embedding = COALESCE(%s, embedding),
                            gallery_embeddings = COALESCE(%s, gallery_embeddings)
                        WHERE id = %s AND org_id = %s
                        RETURNING id, name, visit_count
                    ),
                    inserted_occ AS (
                        INSERT INTO occurrences (
                            org_id, user_id, camera_id, visitor_id, timestamp, event_type,
                            snapshot_key, thumbnail_key, snapshot_url, thumbnail_url,
                            confidence, tags, reviewed_flag, track_id, is_recurring
                        )
                        SELECT
                            %s, %s, %s, uv.id, NOW(), %s,
                            %s, %s, %s, %s,
                            %s, %s, FALSE, %s, (%s AND uv.visit_count > 1)
                        FROM updated_visitor uv
                        RETURNING occurrence_id, timestamp, is_recurring
                    )
                    SELECT uv.name AS visitor_name,
                           uv.visit_count,
                           io.occurrence_id,
                           io.timestamp,
                           io.is_recurring
                    FROM updated_visitor uv
                    JOIN inserted_occ io ON TRUE
                    """,
                    (
                        bool(increment_visit),
                        snapshot_key if thumbnail_url else None,
                        thumbnail_key if thumbnail_url else None,
                        snapshot_url if thumbnail_url else None,
                        thumbnail_url,
                        emb_json,
                        gal_json,
                        visitor_id,
                        org_id,
                        org_id,
                        user_id,
                        camera_id,
                        event_type,
                        snapshot_key,
                        thumbnail_key,
                        snapshot_url,
                        thumbnail_url,
                        rounded_conf,
                        tag_list,
                        track_id,
                        bool(is_recurring),
                    ),
                )
                row = cur.fetchone()
            conn.commit()

        if not row:
            raise ValueError(f"Visitor {visitor_id} not found in tenant {org_id}")

        return {
            "occurrence_id": row["occurrence_id"],
            "event_id": row["occurrence_id"],
            "org_id": org_id,
            "user_id": user_id,
            "camera_id": camera_id,
            "visitor_id": visitor_id,
            "visitor_name": row["visitor_name"] or f"Visitor #{visitor_id}",
            "visit_count": row["visit_count"],
            "track_id": track_id,
            "confidence": rounded_conf,
            "is_recurring": bool(row["is_recurring"]),
            "event_type": event_type,
            "snapshot_key": snapshot_key,
            "thumbnail_key": thumbnail_key,
            "snapshot_url": snapshot_url,
            "thumbnail_url": thumbnail_url,
            "tags": tag_list,
            "reviewed_flag": False,
            "timestamp": str(row["timestamp"]),
        }

    # Backward compatibility alias
    record_sighting = record_occurrence

    def list_occurrences(
        self,
        org_id: str = "org_default",
        camera_id: Optional[str] = None,
        visitor_id: Optional[int] = None,
        limit: int = 50,
        user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Query temporary occurrence metadata (72h window). Enforces bounded LIMIT."""
        safe_limit = max(1, min(int(limit), 200))
        with self._connect() as conn:
            with conn.cursor() as cur:
                query = """
                    SELECT o.occurrence_id, o.occurrence_id AS event_id, o.org_id, o.user_id, o.camera_id,
                           o.visitor_id, v.name AS visitor_name, v.visit_count,
                           o.track_id, o.confidence, o.is_recurring, o.event_type,
                           o.snapshot_key, o.thumbnail_key, o.snapshot_url, o.thumbnail_url,
                           o.tags, o.reviewed_flag, o.timestamp, o.deleted_at
                    FROM occurrences o
                    LEFT JOIN visitors v ON o.visitor_id = v.id AND v.org_id = o.org_id
                    WHERE o.org_id = %s AND o.deleted_at IS NULL
                """
                params: List[Any] = [org_id]

                if camera_id:
                    query += " AND o.camera_id = %s"
                    params.append(camera_id)

                if visitor_id is not None:
                    query += " AND o.visitor_id = %s"
                    params.append(visitor_id)

                if user_id is not None:
                    query += " AND o.user_id = %s"
                    params.append(user_id)

                query += " ORDER BY o.timestamp DESC LIMIT %s"
                params.append(safe_limit)

                cur.execute(query, tuple(params))
                rows = cur.fetchall()

        return [
            {
                "occurrence_id": r["occurrence_id"],
                "event_id": r["occurrence_id"],
                "org_id": r["org_id"],
                "user_id": r["user_id"],
                "camera_id": r["camera_id"],
                "visitor_id": r["visitor_id"],
                "visitor_name": r["visitor_name"] or f"Visitor #{r['visitor_id']}",
                "visit_count": r["visit_count"] or 1,
                "track_id": r["track_id"],
                "confidence": r["confidence"],
                "is_recurring": bool(r["is_recurring"]),
                "event_type": r["event_type"],
                "snapshot_key": r["snapshot_key"],
                "thumbnail_key": r["thumbnail_key"],
                "snapshot_url": r["snapshot_url"],
                "thumbnail_url": r["thumbnail_url"],
                "tags": r["tags"] or [],
                "reviewed_flag": bool(r["reviewed_flag"]),
                "timestamp": str(r["timestamp"]),
            }
            for r in rows
        ]

    list_events = list_occurrences

    def get_visitor_occurrences(
        self, visitor_id: int, org_id: str = "org_default", limit: int = 200
    ) -> List[Dict[str, Any]]:
        return self.list_occurrences(org_id=org_id, visitor_id=visitor_id, limit=limit)

    get_visitor_events = get_visitor_occurrences

    def mark_occurrence_reviewed(
        self, occurrence_id: int, org_id: str = "org_default", reviewed: bool = True
    ) -> bool:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE occurrences SET reviewed_flag = %s WHERE occurrence_id = %s AND org_id = %s",
                    (reviewed, occurrence_id, org_id),
                )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def get_stats(
        self, org_id: str = "org_default", active_in_frame: int = 0, camera_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Single-round-trip CTE stats query scoped strictly to org_id."""
        today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    WITH v_stats AS (
                        SELECT
                            COUNT(*) AS total_visitors,
                            COUNT(*) FILTER (WHERE visit_count > 1) AS recurring_visitors
                        FROM visitors
                        WHERE org_id = %s
                    ),
                    o_stats AS (
                        SELECT COUNT(*) AS sightings_today
                        FROM occurrences
                        WHERE org_id = %s
                          AND timestamp >= %s
                          AND deleted_at IS NULL
                          AND (%s IS NULL OR camera_id = %s)
                    )
                    SELECT v_stats.total_visitors,
                           v_stats.recurring_visitors,
                           o_stats.sightings_today
                    FROM v_stats
                    CROSS JOIN o_stats
                    """,
                    (org_id, org_id, today_start, camera_id, camera_id),
                )
                row = cur.fetchone()

        return {
            "org_id": org_id,
            "total_unique_visitors": int(row["total_visitors"]) if row else 0,
            "recurring_visitors": int(row["recurring_visitors"]) if row else 0,
            "active_in_frame": active_in_frame,
            "sightings_today": int(row["sightings_today"]) if row else 0,
        }

    # ------------------------------------------------------------------
    # 72-Hour Retention Lifecycle (Partition Drop + S3 Cleanup)
    # ------------------------------------------------------------------

    def drop_expired_partitions(self, retention_hours: int = 72) -> List[str]:
        """
        Drop daily `occurrences_YYYY_MM_DD` child partitions whose entire UTC day
        ended before `NOW() - retention_hours`. Zero MVCC bloat, O(1) drop.
        """
        cutoff = datetime.now(timezone.utc) - timedelta(hours=retention_hours)
        dropped: List[str] = []

        with self._connect_direct() as conn:
            with conn.cursor() as cur:
                # Ensure near-future partitions exist before dropping older ones
                self._ensure_daily_partitions_cur(cur, days_back=3, days_ahead=2)

                cur.execute("""
                    SELECT c.relname
                    FROM pg_inherits i
                    JOIN pg_class parent ON parent.oid = i.inhparent
                    JOIN pg_class c ON c.oid = i.inhrelid
                    WHERE parent.relname = 'occurrences'
                """)
                children = [r["relname"] for r in cur.fetchall()]

                for name in children:
                    match = _PARTITION_NAME_RE.match(name)
                    if not match:
                        continue
                    y, m, d = int(match.group(1)), int(match.group(2)), int(match.group(3))
                    part_end = datetime(y, m, d, tzinfo=timezone.utc) + timedelta(days=1)
                    if part_end < cutoff:
                        cur.execute(f"DROP TABLE IF EXISTS {name};")
                        dropped.append(name)

                # Clean any outlier rows older than cutoff that landed in default partition
                cur.execute("DELETE FROM occurrences_default WHERE timestamp < %s", (cutoff,))
            conn.commit()

        if dropped:
            logger.info("Dropped %d expired daily occurrence partitions: %s", len(dropped), dropped)
        return dropped

    def purge_old_snapshots(
        self,
        retention_hours: int = 72,
        org_id: Optional[str] = None,
        storage_mgr: Optional[Any] = None,
        strict_delete: bool = True,
    ) -> Tuple[int, int]:
        """
        Enforce strict 72h ephemeral lifecycle:
          1. Delete expired snapshot + thumbnail files from S3 Object Storage.
          2. When strict_delete is True and no single org_id override is given,
             drop expired daily partitions (`occurrences_YYYY_MM_DD`) cleanly.
             When scoped to `org_id` (or strict_delete=False), clean matching rows.
        Returns (s3_objects_deleted, occurrences_affected).
        """
        cutoff = datetime.now(timezone.utc) - timedelta(hours=retention_hours)
        s3_keys_to_delete: List[str] = []
        occurrence_ids: List[int] = []

        with self._connect() as conn:
            with conn.cursor() as cur:
                if org_id:
                    cur.execute(
                        """
                        SELECT occurrence_id, snapshot_key, thumbnail_key
                        FROM occurrences
                        WHERE org_id = %s AND timestamp < %s
                        LIMIT 2000
                        """,
                        (org_id, cutoff),
                    )
                else:
                    cur.execute(
                        """
                        SELECT occurrence_id, snapshot_key, thumbnail_key
                        FROM occurrences
                        WHERE timestamp < %s
                        LIMIT 5000
                        """,
                        (cutoff,),
                    )
                rows = cur.fetchall()

                for r in rows:
                    occurrence_ids.append(r["occurrence_id"])
                    if r["snapshot_key"]:
                        s3_keys_to_delete.append(r["snapshot_key"])
                    if r["thumbnail_key"]:
                        s3_keys_to_delete.append(r["thumbnail_key"])

                deleted_s3 = 0
                if storage_mgr and s3_keys_to_delete:
                    deleted_s3 = storage_mgr.delete_objects(s3_keys_to_delete)

                db_affected = 0
                if occurrence_ids:
                    if strict_delete:
                        if org_id:
                            cur.execute(
                                "DELETE FROM occurrences WHERE org_id = %s AND timestamp < %s",
                                (org_id, cutoff),
                            )
                        else:
                            cur.execute(
                                "DELETE FROM occurrences WHERE timestamp < %s AND occurrence_id = ANY(%s)",
                                (cutoff, occurrence_ids),
                            )
                        db_affected = cur.rowcount
                    else:
                        cur.execute(
                            """
                            UPDATE occurrences
                            SET deleted_at = NOW(), snapshot_key = NULL, thumbnail_key = NULL,
                                snapshot_url = NULL, thumbnail_url = NULL
                            WHERE occurrence_id = ANY(%s)
                            """,
                            (occurrence_ids,),
                        )
                        db_affected = cur.rowcount
            conn.commit()

        if strict_delete and org_id is None:
            self.drop_expired_partitions(retention_hours=retention_hours)

        if db_affected or deleted_s3:
            logger.info(
                "72h Retention purge: deleted %d S3 objects, purged %d occurrence records (>%dh).",
                deleted_s3,
                db_affected,
                retention_hours,
            )
        return (deleted_s3, db_affected)

    def clear_all(self, org_id: str = "org_default", storage_mgr: Optional[Any] = None) -> None:
        """Clear all occurrences and visitors for a single tenant only."""
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT snapshot_key, thumbnail_key FROM occurrences WHERE org_id = %s",
                    (org_id,),
                )
                rows = cur.fetchall()
                keys = []
                for r in rows:
                    if r["snapshot_key"]:
                        keys.append(r["snapshot_key"])
                    if r["thumbnail_key"]:
                        keys.append(r["thumbnail_key"])

                if storage_mgr and keys:
                    storage_mgr.delete_objects(keys)

                cur.execute("DELETE FROM occurrences WHERE org_id = %s", (org_id,))
                cur.execute("DELETE FROM visitors WHERE org_id = %s", (org_id,))
            conn.commit()
        logger.info("Cleared all surveillance records and files for org '%s'.", org_id)
