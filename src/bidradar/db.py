from __future__ import annotations

import csv
import json
import sqlite3
import threading
from pathlib import Path
from typing import Iterable

from .models import Tender

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenders (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    title TEXT NOT NULL,
    publish_date TEXT,
    deadline TEXT,
    region TEXT,
    buyer TEXT,
    agency TEXT,
    category TEXT,
    amount REAL,
    currency TEXT DEFAULT 'CNY',
    url TEXT,
    summary TEXT,
    content TEXT,
    attachments TEXT,
    raw TEXT,
    fetched_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    UNIQUE(source, external_id)
);
CREATE INDEX IF NOT EXISTS idx_tenders_publish ON tenders(publish_date DESC);
CREATE INDEX IF NOT EXISTS idx_tenders_source ON tenders(source);
CREATE INDEX IF NOT EXISTS idx_tenders_region ON tenders(region);

CREATE TABLE IF NOT EXISTS watches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    keywords TEXT NOT NULL,
    regions TEXT DEFAULT '[]',
    sources TEXT DEFAULT '[]',
    exclude TEXT DEFAULT '[]',
    min_amount REAL DEFAULT 0,
    enabled INTEGER DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    watch_id INTEGER,
    tender_id TEXT,
    sent_at TEXT NOT NULL,
    UNIQUE(watch_id, tender_id)
);

CREATE TABLE IF NOT EXISTS user_watches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id TEXT NOT NULL,
    name TEXT NOT NULL,
    keywords TEXT NOT NULL,
    regions TEXT DEFAULT '[]',
    sources TEXT DEFAULT '[]',
    exclude TEXT DEFAULT '[]',
    min_amount REAL DEFAULT 0,
    enabled INTEGER DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE(owner_id, name)
);

CREATE TABLE IF NOT EXISTS query_cache (
    cache_key TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    cached_at REAL NOT NULL
);
"""


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        except (OSError, sqlite3.OperationalError):
            fallback = Path("/tmp/bidradar.db")
            try:
                fallback.parent.mkdir(parents=True, exist_ok=True)
                self.path = fallback
                self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
            except (OSError, sqlite3.OperationalError):
                self.path = Path(":memory:")
                self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        columns = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(tenders)").fetchall()
        }
        for name in ("content", "attachments"):
            if name not in columns:
                self.conn.execute(f"ALTER TABLE tenders ADD COLUMN {name} TEXT")
        for table in ("watches", "user_watches"):
            wcols = {
                row["name"] for row in self.conn.execute(f"PRAGMA table_info({table})").fetchall()
            }
            if "enabled" not in wcols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN enabled INTEGER DEFAULT 1")

    def close(self) -> None:
        self.conn.close()

    def upsert(self, tenders: Iterable[Tender]) -> tuple[int, int]:
        """返回 (新增数, 更新数)。"""
        inserted = updated = 0
        with self._lock:
            for tender in tenders:
                row = tender.to_row()
                existing = self.conn.execute(
                    "SELECT content_hash FROM tenders WHERE id = ?", (row["id"],)
                ).fetchone()
                if existing is None:
                    self.conn.execute(
                        """INSERT INTO tenders
                        (id, source, external_id, title, publish_date, deadline, region,
                         buyer, agency, category, amount, currency, url, summary, content,
                         attachments, raw, fetched_at, content_hash)
                        VALUES (:id, :source, :external_id, :title, :publish_date, :deadline,
                                :region, :buyer, :agency, :category, :amount, :currency,
                                :url, :summary, :content, :attachments, :raw, :fetched_at,
                                :content_hash)""",
                        row,
                    )
                    inserted += 1
                elif existing["content_hash"] != row["content_hash"]:
                    self.conn.execute(
                        """UPDATE tenders SET title=:title, publish_date=:publish_date,
                        deadline=:deadline, region=:region, buyer=:buyer, agency=:agency,
                        category=:category, amount=:amount, currency=:currency, url=:url,
                        summary=:summary, content=:content, attachments=:attachments,
                        raw=:raw, fetched_at=:fetched_at,
                        content_hash=:content_hash WHERE id=:id""",
                        row,
                    )
                    updated += 1
            self.conn.commit()
        return inserted, updated

    def search(
        self,
        keyword: str | None = None,
        region: str | None = None,
        source: str | None = None,
        since: str | None = None,
        until: str | None = None,
        min_amount: float | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict]:
        where: list[str] = []
        params: list = []
        if keyword:
            words = [word for word in keyword.split() if word]
            if words:
                clauses = []
                for word in words:
                    clauses.append(
                        "(title LIKE ? OR buyer LIKE ? OR summary LIKE ? OR region LIKE ? OR content LIKE ?)"
                    )
                    like = f"%{word}%"
                    params.extend([like, like, like, like, like])
                where.append("(" + " OR ".join(clauses) + ")")
        if region:
            where.append("region LIKE ?")
            params.append(f"%{region}%")
        if source:
            sources = [item.strip() for item in source.split(",") if item.strip()]
            if sources:
                where.append("source IN (" + ",".join("?" for _ in sources) + ")")
                params.extend(sources)
        if since:
            where.append("publish_date >= ?")
            params.append(since)
        if until:
            where.append("publish_date <= ?")
            params.append(until)
        if min_amount:
            where.append("amount >= ?")
            params.append(min_amount)
        sql = "SELECT * FROM tenders"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY COALESCE(publish_date, '') DESC, fetched_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        rows = self.conn.execute(sql, params).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def get(self, tender_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM tenders WHERE id = ?", (tender_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    def stats(self) -> dict:
        total = self.conn.execute("SELECT COUNT(*) AS n FROM tenders").fetchone()["n"]
        by_source = [
            dict(row)
            for row in self.conn.execute(
                "SELECT source, COUNT(*) AS count FROM tenders GROUP BY source ORDER BY count DESC"
            ).fetchall()
        ]
        latest = self.conn.execute(
            "SELECT MAX(publish_date) AS latest, MAX(fetched_at) AS fetched FROM tenders"
        ).fetchone()
        return {
            "total": total,
            "by_source": by_source,
            "latest_publish_date": latest["latest"] if latest else None,
            "last_fetch_at": latest["fetched"] if latest else None,
            "db": str(self.path),
        }

    def export(
        self,
        path: str | Path,
        fmt: str = "csv",
        **filters,
    ) -> Path:
        from .exporters import export_bytes

        rows = self.search(limit=1_000_000, **filters)
        payload, _media_type, _ext = export_bytes(rows, fmt=fmt)
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        return target

    # ---- 监控规则 ----
    def add_watch(
        self,
        name: str,
        keywords: list[str],
        regions: list[str] | None = None,
        sources: list[str] | None = None,
        exclude: list[str] | None = None,
        min_amount: float = 0,
        enabled: bool = True,
        owner_id: str | None = None,
    ) -> int:
        from datetime import datetime, timezone

        with self._lock:
            now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
            enabled_int = 1 if enabled else 0
            if owner_id:
                cursor = self.conn.execute(
                    """INSERT INTO user_watches (owner_id, name, keywords, regions, sources, exclude, min_amount, enabled, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(owner_id, name) DO UPDATE SET keywords=excluded.keywords,
                    regions=excluded.regions, sources=excluded.sources,
                    exclude=excluded.exclude, min_amount=excluded.min_amount,
                    enabled=excluded.enabled""",
                    (
                        owner_id,
                        name,
                        json.dumps(keywords, ensure_ascii=False),
                        json.dumps(regions or [], ensure_ascii=False),
                        json.dumps(sources or [], ensure_ascii=False),
                        json.dumps(exclude or [], ensure_ascii=False),
                        min_amount,
                        enabled_int,
                        now_iso,
                    ),
                )
            else:
                cursor = self.conn.execute(
                    """INSERT INTO watches (name, keywords, regions, sources, exclude, min_amount, enabled, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET keywords=excluded.keywords,
                    regions=excluded.regions, sources=excluded.sources,
                    exclude=excluded.exclude, min_amount=excluded.min_amount,
                    enabled=excluded.enabled""",
                    (
                        name,
                        json.dumps(keywords, ensure_ascii=False),
                        json.dumps(regions or [], ensure_ascii=False),
                        json.dumps(sources or [], ensure_ascii=False),
                        json.dumps(exclude or [], ensure_ascii=False),
                        min_amount,
                        enabled_int,
                        now_iso,
                    ),
                )
            self.conn.commit()
            return int(cursor.lastrowid or 0)

    def update_watch(
        self,
        name: str,
        *,
        owner_id: str | None = None,
        enabled: bool | None = None,
        keywords: list[str] | None = None,
        regions: list[str] | None = None,
        sources: list[str] | None = None,
        exclude: list[str] | None = None,
        min_amount: float | None = None,
    ) -> dict | None:
        updates: list[str] = []
        params: list = []
        if enabled is not None:
            updates.append("enabled = ?")
            params.append(1 if enabled else 0)
        if keywords is not None:
            updates.append("keywords = ?")
            params.append(json.dumps(keywords, ensure_ascii=False))
        if regions is not None:
            updates.append("regions = ?")
            params.append(json.dumps(regions, ensure_ascii=False))
        if sources is not None:
            updates.append("sources = ?")
            params.append(json.dumps(sources, ensure_ascii=False))
        if exclude is not None:
            updates.append("exclude = ?")
            params.append(json.dumps(exclude, ensure_ascii=False))
        if min_amount is not None:
            updates.append("min_amount = ?")
            params.append(min_amount)

        with self._lock:
            table = "user_watches" if owner_id else "watches"
            if updates:
                if owner_id:
                    sql = f"UPDATE {table} SET {', '.join(updates)} WHERE owner_id = ? AND name = ?"
                    cursor = self.conn.execute(sql, [*params, owner_id, name])
                else:
                    sql = f"UPDATE {table} SET {', '.join(updates)} WHERE name = ?"
                    cursor = self.conn.execute(sql, [*params, name])
                self.conn.commit()
                if cursor.rowcount == 0:
                    return None
            if owner_id:
                row = self.conn.execute(
                    "SELECT * FROM user_watches WHERE owner_id = ? AND name = ?",
                    (owner_id, name),
                ).fetchone()
            else:
                row = self.conn.execute(
                    "SELECT * FROM watches WHERE name = ?",
                    (name,),
                ).fetchone()
            if not row:
                return None
            return self._watch_row_to_dict(row)

    def list_watches(self, owner_id: str | None = None) -> list[dict]:
        if owner_id:
            rows = self.conn.execute(
                "SELECT * FROM user_watches WHERE owner_id = ? ORDER BY id",
                (owner_id,),
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM watches ORDER BY id").fetchall()
        return [self._watch_row_to_dict(row) for row in rows]

    @staticmethod
    def _watch_row_to_dict(row: sqlite3.Row) -> dict:
        item = dict(row)
        for key in ("keywords", "regions", "sources", "exclude"):
            try:
                item[key] = json.loads(item.get(key) or "[]")
            except json.JSONDecodeError:
                item[key] = []
        item["enabled"] = bool(item.get("enabled", 1))
        return item

    def remove_watch(self, name: str, owner_id: str | None = None) -> bool:
        with self._lock:
            if owner_id:
                cursor = self.conn.execute(
                    "DELETE FROM user_watches WHERE owner_id = ? AND name = ?",
                    (owner_id, name),
                )
            else:
                cursor = self.conn.execute("DELETE FROM watches WHERE name = ?", (name,))
            self.conn.commit()
            return cursor.rowcount > 0

    def already_alerted(self, watch_id: int, tender_id: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM alerts WHERE watch_id = ? AND tender_id = ?",
            (watch_id, tender_id),
        ).fetchone()
        return row is not None

    def mark_alerted(self, watch_id: int, tender_id: str) -> None:
        from datetime import datetime, timezone

        with self._lock:
            self.conn.execute(
                "INSERT OR IGNORE INTO alerts (watch_id, tender_id, sent_at) VALUES (?, ?, ?)",
                (watch_id, tender_id, datetime.now(timezone.utc).isoformat(timespec="seconds")),
            )
            self.conn.commit()

    def get_cached_query(self, cache_key: str, ttl_seconds: float = 300.0) -> dict | None:
        import time

        row = self.conn.execute(
            "SELECT payload, cached_at FROM query_cache WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
        if not row:
            return None
        if (time.time() - float(row["cached_at"])) > ttl_seconds:
            return None
        try:
            data = json.loads(row["payload"])
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            return None

    def set_cached_query(self, cache_key: str, payload: dict) -> None:
        import time

        with self._lock:
            self.conn.execute(
                """INSERT INTO query_cache (cache_key, payload, cached_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET payload=excluded.payload, cached_at=excluded.cached_at""",
                (cache_key, json.dumps(payload, ensure_ascii=False, default=str), time.time()),
            )
            self.conn.commit()

    def clear_cached_queries(self) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM query_cache")
            self.conn.commit()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict:
        item = dict(row)
        raw = item.pop("raw", None)
        item["raw"] = json.loads(raw) if raw else {}
        attachments = item.pop("attachments", None)
        item["attachments"] = json.loads(attachments) if attachments else []
        return item

    @staticmethod
    def _flatten_export_row(row: dict) -> dict:
        item = dict(row)
        attachments = item.get("attachments") or []
        item["attachments"] = " | ".join(
            entry.get("url") or entry.get("name") or ""
            for entry in attachments
            if isinstance(entry, dict)
        )
        return item
