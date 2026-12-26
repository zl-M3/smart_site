# -*- coding: utf-8 -*-
"""SQLite 报警事件持久化与查询。"""

import json
import math
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path


def _timestamp_to_epoch(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    if isinstance(value, datetime):
        dt = value
        return dt.timestamp()
    text = str(value).strip()
    if not text:
        return None
    try:
        num = float(text)
    except ValueError:
        pass
    else:
        return num if math.isfinite(num) else None
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return dt.timestamp()


def _event_type(event):
    value = event.get("type")
    if not value:
        value = event.get("alert_type")
    return "" if value is None else str(value)


def _event_source(event):
    value = event.get("source")
    return "" if value is None else str(value)


def _event_timestamp(event):
    for key in ("timestamp", "time", "ts"):
        if key in event and event.get(key) not in (None, ""):
            return event.get(key)
    return ""


class AlertStore:
    """按 event_id 唯一保存报警事件，支持分页与类型/来源/ISO 时间过滤。"""

    def __init__(self, path):
        self.path = path
        if str(path) == ":memory:":
            db_path = ":memory:"
        else:
            p = Path(path).expanduser()
            if not p.is_absolute():
                p = Path.cwd() / p
            p.parent.mkdir(parents=True, exist_ok=True)
            db_path = str(p)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False, timeout=5.0)
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS alerts (
                    event_id TEXT PRIMARY KEY,
                    type TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT '',
                    timestamp TEXT NOT NULL DEFAULT '',
                    ts_epoch REAL,
                    payload TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alerts_type ON alerts(type)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alerts_source ON alerts(source)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(ts_epoch)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alerts_type_ts ON alerts(type, ts_epoch)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alerts_source_ts ON alerts(source, ts_epoch)"
            )
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS alert_closure (
                    event_id TEXT PRIMARY KEY REFERENCES alerts(event_id),
                    status TEXT NOT NULL CHECK(status IN ('unprocessed','processing','closed')),
                    operator TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                )
            """)
            self._conn.commit()

    def add(self, events):
        """批量保存事件；event_id 已存在时忽略，返回新增条数。"""
        if isinstance(events, dict):
            events = [events]
        elif events is None:
            events = []
        inserted = 0
        rows = []
        for event in events:
            if not isinstance(event, dict):
                continue
            event_id = event.get("event_id")
            if event_id is None or str(event_id).strip() == "":
                continue
            event_id = str(event_id)
            raw_ts = _event_timestamp(event)
            ts_text = "" if raw_ts is None else str(raw_ts)
            payload = json.dumps(event, ensure_ascii=False, default=str)
            rows.append((
                event_id,
                _event_type(event),
                _event_source(event),
                ts_text,
                _timestamp_to_epoch(raw_ts),
                payload,
            ))
        if not rows:
            return 0
        with self._lock, self._conn:
            for row in rows:
                cursor = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO alerts
                        (event_id, type, source, timestamp, ts_epoch, payload)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    row,
                )
                inserted += max(0, cursor.rowcount)
        return inserted

    def query(self, limit=50, offset=0, type="", source="", start="", end="", closure_status=""):
        """分页查询事件，返回 {items, total, limit, offset}。"""
        try:
            limit_val = int(limit)
        except (TypeError, ValueError):
            limit_val = 50
        try:
            offset_val = int(offset)
        except (TypeError, ValueError):
            offset_val = 0
        limit_val = max(0, limit_val)
        offset_val = max(0, offset_val)

        where_sql, params = self._filters(type, source, start, end)
        if closure_status:
            if closure_status not in ("unprocessed", "processing", "closed"):
                raise ValueError("无效的处置状态")
            where_sql += (" AND " if where_sql else " WHERE ") + "COALESCE(c.status, 'unprocessed') = ?"
            params.append(closure_status)
        with self._lock, self._conn:
            self._conn.execute("BEGIN")
            count_row = self._conn.execute(
                "SELECT COUNT(*) FROM alerts a LEFT JOIN alert_closure c ON c.event_id = a.event_id" + where_sql, tuple(params)
            ).fetchone()
            total = int(count_row[0]) if count_row else 0
            rows = self._conn.execute(
                "SELECT a.payload, c.status, c.operator, c.note, c.updated_at FROM alerts a "
                "LEFT JOIN alert_closure c ON c.event_id = a.event_id"
                + where_sql
                + " ORDER BY a.ts_epoch DESC, a.rowid DESC LIMIT ? OFFSET ?",
                tuple(params) + (limit_val, offset_val),
            ).fetchall()

        items = []
        for payload, status, operator, note, updated_at in rows:
            try:
                item = json.loads(payload)
            except (TypeError, ValueError):
                item = {}
            item.update(closure_status=status or "unprocessed", closure_operator=operator or "",
                        closure_note=note or "", closure_updated_at=updated_at or "")
            items.append(item)
        return {
            "items": items,
            "total": total,
            "limit": limit_val,
            "offset": offset_val,
        }

    @staticmethod
    def _filters(type="", source="", start="", end=""):
        where = []
        params = []
        type_val = "" if type is None else str(type)
        source_val = "" if source is None else str(source)
        if type_val:
            where.append("type = ?")
            params.append(type_val)
        if source_val:
            where.append("source = ?")
            params.append(source_val)

        start_epoch = _timestamp_to_epoch(start)
        end_epoch = _timestamp_to_epoch(end)
        if start not in (None, "") and start_epoch is None:
            raise ValueError("开始时间格式无效")
        if end not in (None, "") and end_epoch is None:
            raise ValueError("结束时间格式无效")
        if start_epoch is not None and end_epoch is not None and start_epoch > end_epoch:
            raise ValueError("开始时间晚于结束时间")
        if start not in (None, "") and start_epoch is not None:
            where.append("ts_epoch IS NOT NULL AND ts_epoch >= ?")
            params.append(start_epoch)
        if end not in (None, "") and end_epoch is not None:
            where.append("ts_epoch IS NOT NULL AND ts_epoch <= ?")
            params.append(end_epoch)

        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        return where_sql, params

    def summary(self, type="", source="", start="", end=""):
        """在数据库内汇总所有匹配告警的处置状态。"""
        where_sql, params = self._filters(type, source, start, end)
        with self._lock:
            rows = self._conn.execute(
                "SELECT COALESCE(c.status, 'unprocessed'), COUNT(*) FROM alerts a "
                "LEFT JOIN alert_closure c ON c.event_id = a.event_id"
                + where_sql + " GROUP BY COALESCE(c.status, 'unprocessed')", params
            ).fetchall()
        counts = dict(unprocessed=0, processing=0, closed=0)
        counts.update(dict(rows))
        return dict(counts, total=sum(counts.values()))

    def attach_closures(self, events):
        """为实时告警补充数据库处置信息。"""
        ids = [str(event["event_id"]) for event in events if event.get("event_id")]
        records = {}
        if ids:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT event_id,status,operator,note,updated_at FROM alert_closure "
                    "WHERE event_id IN (" + ",".join("?" for _ in ids) + ")", ids
                ).fetchall()
            records = {row[0]: row[1:] for row in rows}
        for event in events:
            status, operator, note, updated_at = records.get(str(event.get("event_id")), ("unprocessed", "", "", ""))
            event.update(closure_status=status, closure_operator=operator,
                         closure_note=note, closure_updated_at=updated_at)
        return events

    def set_closure(self, event_id, status, operator="", note=""):
        """原子保存处置状态，保留原始检测记录。"""
        if status not in ("unprocessed", "processing", "closed"):
            raise ValueError("无效的处置状态")
        if len(operator) > 40 or len(note) > 300:
            raise ValueError("处理人或备注超出长度限制")
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            updated_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
            if not self._conn.execute("SELECT 1 FROM alerts WHERE event_id=?", (event_id,)).fetchone():
                raise KeyError(event_id)
            self._conn.execute("""
                INSERT INTO alert_closure(event_id,status,operator,note,updated_at)
                VALUES (?,?,?,?,?)
                ON CONFLICT(event_id) DO UPDATE SET status=excluded.status,
                    operator=excluded.operator, note=excluded.note, updated_at=excluded.updated_at
            """, (event_id, status, operator, note, updated_at))
        return dict(event_id=event_id, status=status, operator=operator, note=note, updated_at=updated_at)

    def import_closures(self, records):
        """仅迁移尚未在服务端处置的老版本告警，既有数据库记录优先。"""
        validated = []
        for record in records:
            if not isinstance(record, dict):
                raise ValueError("处置记录格式无效")
            status = record.get("status")
            if status not in ("unprocessed", "processing", "closed"):
                raise ValueError("无效的处置状态")
            operator = str(record.get("operator") or "")
            note = str(record.get("note") or "")
            if len(operator) > 40 or len(note) > 300:
                raise ValueError("处理人或备注超出长度限制")
            event_id = record.get("event_id")
            if event_id is None or str(event_id).strip() == "":
                raise ValueError("缺少记录编号")
            validated.append((str(event_id), status, operator, note))
        counts = dict(imported=0, skipped=0, missing=0)
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            for event_id, status, operator, note in validated:
                if not self._conn.execute("SELECT 1 FROM alerts WHERE event_id=?", (event_id,)).fetchone():
                    counts["missing"] += 1
                    continue
                cursor = self._conn.execute("""
                    INSERT OR IGNORE INTO alert_closure(event_id,status,operator,note,updated_at)
                    VALUES (?,?,?,?,?)
                """, (event_id, status, operator, note,
                      datetime.now(timezone.utc).isoformat(timespec="microseconds")))
                key = "imported" if cursor.rowcount else "skipped"
                counts[key] += 1
        return counts

    def prune(self, before_epoch):
        """删除早于 before_epoch 的告警与处置记录，返回删除数量及关联证据图地址。"""
        try:
            cutoff = float(before_epoch)
        except (TypeError, ValueError) as exc:
            raise ValueError("无效的清理时间阈值") from exc
        if not math.isfinite(cutoff):
            raise ValueError("无效的清理时间阈值")
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            rows = self._conn.execute(
                "SELECT event_id, payload FROM alerts WHERE ts_epoch IS NOT NULL AND ts_epoch < ?",
                (cutoff,),
            ).fetchall()
            if not rows:
                return {"deleted": 0, "snapshot_urls": []}
            ids = []
            snapshot_urls = []
            for event_id, payload in rows:
                ids.append(event_id)
                try:
                    event = json.loads(payload)
                except (TypeError, ValueError):
                    event = {}
                url = event.get("snapshot_url") if isinstance(event, dict) else None
                if isinstance(url, str) and url:
                    snapshot_urls.append(url)
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                marks = ",".join("?" for _ in chunk)
                self._conn.execute(
                    f"DELETE FROM alert_closure WHERE event_id IN ({marks})", chunk
                )
                self._conn.execute(
                    f"DELETE FROM alerts WHERE event_id IN ({marks})", chunk
                )
        return {"deleted": len(ids), "snapshot_urls": snapshot_urls}

    def close(self):
        with self._lock:
            self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def __del__(self):
        conn = getattr(self, "_conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


__all__ = ["AlertStore"]
