"""SQLite WAL 持久化状态库：禁渔通告版本、活水池库存、时点日志、版本化缓存与审计单。"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any, Sequence


def iso_to_epoch(ts: str) -> int:
    """将 ISO-8601 时间字符串解析为 UTC 整数秒时间戳。"""
    cleaned = ts.strip()
    if not cleaned:
        raise ValueError("empty timestamp")
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.astimezone(timezone.utc).timestamp())


def epoch_to_iso(epoch_sec: int) -> str:
    """将 UTC 整数秒时间戳格式化为标准 ISO-8601 字符串。"""
    dt = datetime.fromtimestamp(int(epoch_sec), tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def load_policy_config(policy_path: str | Path | None = None) -> dict[str, Any]:
    """加载 configs/harbor_policy.json 策略配置。"""
    if policy_path is None:
        root = Path(__file__).resolve().parents[3]
        candidate = root / "configs" / "harbor_policy.json"
    else:
        candidate = Path(policy_path)
    with candidate.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class HarborStore:
    """线程安全的 SQLite WAL 状态仓库，负责跨模块版本摘要传播与缓存失效。"""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            if str(self.db_path) != ":memory:":
                cur.execute("PRAGMA journal_mode=WAL;")
                cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA foreign_keys=ON;")
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS moratorium_orders (
                    order_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    sea_zone TEXT NOT NULL,
                    species_scope_json TEXT NOT NULL,
                    origin_scope_json TEXT NOT NULL,
                    gear_scope_json TEXT NOT NULL,
                    min_weight_g INTEGER,
                    action TEXT NOT NULL,
                    reason_code TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    start_at TEXT NOT NULL,
                    end_at TEXT NOT NULL,
                    start_epoch INTEGER NOT NULL,
                    end_epoch INTEGER NOT NULL,
                    issuer TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (order_id, version)
                );

                CREATE TABLE IF NOT EXISTS pier_tank_stocks (
                    tank_id TEXT PRIMARY KEY,
                    lot_id TEXT NOT NULL UNIQUE,
                    available_kg REAL NOT NULL,
                    oxygen_mg_l REAL NOT NULL,
                    water_temp_c REAL NOT NULL,
                    tank_status TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    stock_version INTEGER NOT NULL DEFAULT 1,
                    note TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS pier_tank_readings (
                    reading_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tank_id TEXT NOT NULL,
                    lot_id TEXT NOT NULL,
                    reading_ts TEXT NOT NULL,
                    reading_epoch INTEGER NOT NULL,
                    oxygen_mg_l REAL NOT NULL,
                    water_temp_c REAL NOT NULL,
                    tank_status TEXT NOT NULL,
                    backfilled INTEGER NOT NULL DEFAULT 0,
                    received_at TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_readings_lot_epoch
                    ON pier_tank_readings(lot_id, reading_epoch);
                CREATE INDEX IF NOT EXISTS idx_readings_tank_epoch
                    ON pier_tank_readings(tank_id, reading_epoch);

                CREATE TABLE IF NOT EXISTS survival_exposure_logs (
                    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lot_id TEXT NOT NULL,
                    event_ts TEXT NOT NULL,
                    event_epoch INTEGER NOT NULL,
                    position INTEGER NOT NULL,
                    impressions INTEGER NOT NULL,
                    clicks INTEGER NOT NULL,
                    dispatched_kg REAL NOT NULL,
                    survived_kg REAL NOT NULL,
                    transit_loss_rate REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_logs_lot_epoch
                    ON survival_exposure_logs(lot_id, event_epoch);

                CREATE TABLE IF NOT EXISTS recall_cache (
                    cache_key TEXT PRIMARY KEY,
                    query_fingerprint TEXT NOT NULL,
                    as_of_ts TEXT NOT NULL,
                    policy_digest TEXT NOT NULL,
                    stock_digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    is_stale INTEGER NOT NULL DEFAULT 0,
                    affected_lot_ids TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_cache_qfp
                    ON recall_cache(query_fingerprint, as_of_ts);

                CREATE TABLE IF NOT EXISTS audit_receipts (
                    receipt_id TEXT PRIMARY KEY,
                    query_id TEXT NOT NULL,
                    as_of_ts TEXT NOT NULL,
                    status_code TEXT NOT NULL,
                    policy_digest TEXT NOT NULL,
                    stock_digest TEXT NOT NULL,
                    checksum_sha256 TEXT NOT NULL,
                    receipt_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS mesh_state_meta (
                    meta_key TEXT PRIMARY KEY,
                    meta_value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            # 幂等迁移：为既有库补齐按货批定点失效所需的关联列
            existing_cache_cols = {
                r["name"] for r in self._conn.execute("PRAGMA table_info(recall_cache)").fetchall()
            }
            if "affected_lot_ids" not in existing_cache_cols:
                cur.execute(
                    "ALTER TABLE recall_cache ADD COLUMN affected_lot_ids TEXT NOT NULL DEFAULT ''"
                )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_cache_affected_lots ON recall_cache(affected_lot_ids)"
            )
            now_iso = epoch_to_iso(int(datetime.now(timezone.utc).timestamp()))
            for key, default_val in (
                ("policy_revision", "0"),
                ("stock_revision", "0"),
                ("policy_digest", self._compute_policy_digest_locked()),
                ("stock_digest", self._compute_stock_digest_locked()),
            ):
                cur.execute(
                    "INSERT OR IGNORE INTO mesh_state_meta(meta_key, meta_value, updated_at) VALUES (?, ?, ?)",
                    (key, default_val, now_iso),
                )
            self._conn.commit()

    def _now_iso(self) -> str:
        return epoch_to_iso(int(datetime.now(timezone.utc).timestamp()))

    def _compute_policy_digest_locked(self) -> str:
        rows = self._conn.execute(
            """
            SELECT order_id, version, sea_zone, species_scope_json, origin_scope_json,
                   gear_scope_json, min_weight_g, action, reason_code, priority,
                   start_epoch, end_epoch, active
            FROM moratorium_orders
            WHERE active = 1
            ORDER BY order_id ASC, version ASC
            """
        ).fetchall()
        normalized = [dict(r) for r in rows]
        return hashlib.sha256(_canonical_json(normalized).encode("utf-8")).hexdigest()[:16]

    def _compute_stock_digest_locked(self) -> str:
        rows = self._conn.execute(
            """
            SELECT tank_id, lot_id, round(available_kg, 4) AS available_kg,
                   round(oxygen_mg_l, 4) AS oxygen_mg_l, tank_status, stock_version, updated_at
            FROM pier_tank_stocks
            ORDER BY lot_id ASC
            """
        ).fetchall()
        normalized = [dict(r) for r in rows]
        # 探头读数时序同样纳入库存摘要：补报/新读数会刷新摘要并驱动缓存失效
        reading_rows = self._conn.execute(
            """
            SELECT lot_id, tank_id, reading_epoch, round(oxygen_mg_l, 4) AS oxygen_mg_l,
                   round(water_temp_c, 4) AS water_temp_c, tank_status, backfilled
            FROM pier_tank_readings
            ORDER BY lot_id ASC, reading_epoch ASC, reading_id ASC
            """
        ).fetchall()
        normalized.append({"__readings__": [dict(r) for r in reading_rows]})
        return hashlib.sha256(_canonical_json(normalized).encode("utf-8")).hexdigest()[:16]

    def _bump_meta_locked(self, revision_key: str, digest_key: str, digest_val: str) -> int:
        now_iso = self._now_iso()
        row = self._conn.execute(
            "SELECT meta_value FROM mesh_state_meta WHERE meta_key = ?", (revision_key,)
        ).fetchone()
        next_rev = (int(row["meta_value"]) if row else 0) + 1
        self._conn.execute(
            "INSERT OR REPLACE INTO mesh_state_meta(meta_key, meta_value, updated_at) VALUES (?, ?, ?)",
            (revision_key, str(next_rev), now_iso),
        )
        self._conn.execute(
            "INSERT OR REPLACE INTO mesh_state_meta(meta_key, meta_value, updated_at) VALUES (?, ?, ?)",
            (digest_key, digest_val, now_iso),
        )
        return next_rev

    def get_state_digests(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT meta_key, meta_value FROM mesh_state_meta").fetchall()
            meta = {r["meta_key"]: r["meta_value"] for r in rows}
            policy_digest = meta.get("policy_digest", "")
            stock_digest = meta.get("stock_digest", "")
            combined = hashlib.sha256(f"{policy_digest}:{stock_digest}".encode("utf-8")).hexdigest()[:16]
            return {
                "policy_digest": policy_digest,
                "stock_digest": stock_digest,
                "combined_digest": combined,
                "policy_revision": int(meta.get("policy_revision", "0")),
                "stock_revision": int(meta.get("stock_revision", "0")),
            }

    def upsert_moratorium_order(self, order: dict[str, Any]) -> dict[str, Any]:
        """写入或更新禁渔/限规格通告，自动刷新策略摘要并将旧召回缓存标记为陈旧。"""
        start_epoch = iso_to_epoch(order["start_at"])
        end_epoch = iso_to_epoch(order["end_at"])
        if end_epoch <= start_epoch:
            raise ValueError(f"moratorium end_at must be strictly after start_at: {order['order_id']}")
        now_iso = self._now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO moratorium_orders(
                    order_id, version, title, sea_zone,
                    species_scope_json, origin_scope_json, gear_scope_json,
                    min_weight_g, action, reason_code, priority,
                    start_at, end_at, start_epoch, end_epoch,
                    issuer, active, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(order["order_id"]),
                    int(order.get("version", 1)),
                    str(order.get("title", order["order_id"])),
                    str(order["sea_zone"]),
                    _canonical_json(list(order.get("species_scope", ["*"]))),
                    _canonical_json(list(order.get("origin_scope", ["*"]))),
                    _canonical_json(list(order.get("gear_scope", ["*"]))),
                    None if order.get("min_weight_g") is None else int(order["min_weight_g"]),
                    str(order["action"]).upper(),
                    str(order.get("reason_code", "MORATORIUM_ZONE_BAN")),
                    int(order["priority"]),
                    epoch_to_iso(start_epoch),
                    epoch_to_iso(end_epoch),
                    start_epoch,
                    end_epoch,
                    str(order.get("issuer", "渔政主管机关")),
                    int(order.get("active", 1)),
                    now_iso,
                ),
            )
            new_digest = self._compute_policy_digest_locked()
            self._bump_meta_locked("policy_revision", "policy_digest", new_digest)
            self._conn.execute(
                "UPDATE recall_cache SET is_stale = 1 WHERE policy_digest != ?",
                (new_digest,),
            )
            self._conn.commit()
        return self.get_state_digests()

    def list_active_moratorium_orders(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM moratorium_orders
                WHERE active = 1
                ORDER BY order_id ASC, version ASC
                """
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                result.append(
                    {
                        "order_id": row["order_id"],
                        "version": int(row["version"]),
                        "title": row["title"],
                        "sea_zone": row["sea_zone"],
                        "species_scope": json.loads(row["species_scope_json"]),
                        "origin_scope": json.loads(row["origin_scope_json"]),
                        "gear_scope": json.loads(row["gear_scope_json"]),
                        "min_weight_g": row["min_weight_g"],
                        "action": row["action"],
                        "reason_code": row["reason_code"],
                        "priority": int(row["priority"]),
                        "start_at": row["start_at"],
                        "end_at": row["end_at"],
                        "start_epoch": int(row["start_epoch"]),
                        "end_epoch": int(row["end_epoch"]),
                        "issuer": row["issuer"],
                        "active": bool(row["active"]),
                    }
                )
            return result

    def _insert_tank_reading_locked(
        self,
        tank_id: str,
        lot_id: str,
        oxygen_mg_l: float,
        water_temp_c: float,
        tank_status: str,
        reading_ts: str,
        backfilled: bool,
        note: str = "",
    ) -> int:
        """在调用方已持锁的事务内追加一条带采集时刻的探头读数（幂等去重）。"""
        reading_epoch = iso_to_epoch(reading_ts)
        canonical_ts = epoch_to_iso(reading_epoch)
        duplicate = self._conn.execute(
            """
            SELECT reading_id FROM pier_tank_readings
            WHERE lot_id = ? AND reading_epoch = ?
              AND round(oxygen_mg_l, 4) = round(?, 4)
              AND round(water_temp_c, 4) = round(?, 4)
              AND tank_status = ?
            LIMIT 1
            """,
            (lot_id, reading_epoch, float(oxygen_mg_l), float(water_temp_c), tank_status),
        ).fetchone()
        if duplicate is not None:
            return int(duplicate["reading_id"])
        cur = self._conn.execute(
            """
            INSERT INTO pier_tank_readings(
                tank_id, lot_id, reading_ts, reading_epoch, oxygen_mg_l,
                water_temp_c, tank_status, backfilled, received_at, note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(tank_id),
                str(lot_id),
                canonical_ts,
                reading_epoch,
                float(oxygen_mg_l),
                float(water_temp_c),
                str(tank_status),
                1 if backfilled else 0,
                self._now_iso(),
                str(note),
            ),
        )
        return int(cur.lastrowid)

    def _invalidate_recall_cache_for_lots_locked(self, lot_ids: list[str]) -> int:
        """仅使候选包含受影响货批的召回缓存失效，其它货批的缓存保持有效。"""
        if not lot_ids:
            return 0
        marked = 0
        for lot_id in lot_ids:
            token = f",{lot_id},"
            cur = self._conn.execute(
                """
                UPDATE recall_cache SET is_stale = 1
                WHERE is_stale = 0 AND (
                    affected_lot_ids = ?
                    OR affected_lot_ids LIKE ?
                    OR affected_lot_ids LIKE ?
                    OR affected_lot_ids LIKE ?
                )
                """,
                (token, f"{token}%", f"%{token}", f"%{token}%"),
            )
            marked += int(cur.rowcount or 0)
        return marked

    def backfill_tank_reading(self, reading: dict[str, Any]) -> dict[str, Any]:
        """补报一笔历史探头读数（reading_ts 早于接收时刻），仅定点失效受影响召回缓存。

        晚于某查询 as_of 时刻采集的读数不会改变该查询当时的 PIT 裁决；
        但其作为新证据入库后会刷新库存摘要，并使引用该货批的缓存失效以便后续重算。
        """
        lot_id = str(reading["lot_id"])
        tank_id = str(reading["tank_id"])
        reading_ts = str(reading["reading_ts"])
        with self._lock:
            self._insert_tank_reading_locked(
                tank_id=tank_id,
                lot_id=lot_id,
                oxygen_mg_l=float(reading["oxygen_mg_l"]),
                water_temp_c=float(reading.get("water_temp_c", 16.0)),
                tank_status=str(reading.get("tank_status", "active")).lower(),
                reading_ts=reading_ts,
                backfilled=bool(reading.get("backfilled", True)),
                note=str(reading.get("note", "late backfilled probe reading")),
            )
            new_digest = self._compute_stock_digest_locked()
            self._bump_meta_locked("stock_revision", "stock_digest", new_digest)
            marked = self._invalidate_recall_cache_for_lots_locked([lot_id])
            self._conn.commit()
        result = self.get_state_digests()
        result["invalidated_cache_rows"] = marked
        result["lot_id"] = lot_id
        return result

    def get_latest_tank_reading_map(self, as_of_epoch: int) -> dict[str, dict[str, Any]]:
        """按严格 PIT 条件 reading_epoch <= as_of_epoch 返回每个货批最近一笔探头读数。"""
        with self._lock:
            # 同刻多笔时以 reading_id 最大者（最后写入）确定性胜出
            rows = self._conn.execute(
                """
                SELECT * FROM (
                    SELECT r.*,
                           ROW_NUMBER() OVER (
                               PARTITION BY lot_id
                               ORDER BY reading_epoch DESC, reading_id DESC
                           ) AS rn
                    FROM pier_tank_readings r
                    WHERE reading_epoch <= ?
                ) WHERE rn = 1
                ORDER BY lot_id ASC
                """,
                (int(as_of_epoch),),
            ).fetchall()
            result: dict[str, dict[str, Any]] = {}
            for row in rows:
                result[row["lot_id"]] = {
                    "tank_id": row["tank_id"],
                    "lot_id": row["lot_id"],
                    "reading_ts": row["reading_ts"],
                    "reading_epoch": int(row["reading_epoch"]),
                    "oxygen_mg_l": float(row["oxygen_mg_l"]),
                    "water_temp_c": float(row["water_temp_c"]),
                    "tank_status": row["tank_status"],
                    "backfilled": bool(row["backfilled"]),
                    "note": row["note"],
                }
            return result

    def upsert_tank_stock(self, tank: dict[str, Any]) -> dict[str, Any]:
        """写入或更新码头活水充氧池快照，同步追加探头读数并定点失效受影响召回缓存。"""
        with self._lock:
            existing = self._conn.execute(
                "SELECT stock_version, water_temp_c FROM pier_tank_stocks WHERE lot_id = ?",
                (str(tank["lot_id"]),),
            ).fetchone()
            next_ver = (int(existing["stock_version"]) + 1) if existing else 1
            water_temp = float(
                tank.get(
                    "water_temp_c",
                    existing["water_temp_c"] if existing else 16.0,
                )
            )
            updated_at = str(tank.get("updated_at") or tank.get("tank_updated_at") or self._now_iso())
            tank_status = str(tank.get("tank_status", "active")).lower()
            self._conn.execute(
                """
                INSERT OR REPLACE INTO pier_tank_stocks(
                    tank_id, lot_id, available_kg, oxygen_mg_l, water_temp_c,
                    tank_status, updated_at, stock_version, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(tank["tank_id"]),
                    str(tank["lot_id"]),
                    float(tank["available_kg"]),
                    float(tank["oxygen_mg_l"]),
                    water_temp,
                    tank_status,
                    updated_at,
                    next_ver,
                    str(tank.get("note", "")),
                ),
            )
            # 读数采集时刻：显式 reading_ts 优先，否则沿用快照 updated_at（向后兼容）
            reading_ts = str(
                tank.get("reading_ts") or tank.get("reading_at") or updated_at
            )
            backfilled = bool(tank.get("backfilled", False))
            self._insert_tank_reading_locked(
                tank_id=str(tank["tank_id"]),
                lot_id=str(tank["lot_id"]),
                oxygen_mg_l=float(tank["oxygen_mg_l"]),
                water_temp_c=water_temp,
                tank_status=tank_status,
                reading_ts=reading_ts,
                backfilled=backfilled,
                note=str(tank.get("note", "")),
            )
            new_digest = self._compute_stock_digest_locked()
            self._bump_meta_locked("stock_revision", "stock_digest", new_digest)
            # 定点失效：仅引用本货批的缓存失效重算，其它货批的缓存保持命中；
            # 不含关联货批信息的历史缓存由 get_recall_cache 的摘要比对兜底拒绝
            marked = self._invalidate_recall_cache_for_lots_locked([str(tank["lot_id"])])
            self._conn.commit()
        result = self.get_state_digests()
        result["invalidated_cache_rows"] = marked
        return result

    def get_tank_stock_map(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM pier_tank_stocks ORDER BY lot_id ASC").fetchall()
            latest = self._conn.execute(
                """
                SELECT lot_id, reading_ts, reading_epoch FROM (
                    SELECT lot_id, reading_ts, reading_epoch,
                           ROW_NUMBER() OVER (
                               PARTITION BY lot_id
                               ORDER BY reading_epoch DESC, reading_id DESC
                           ) AS rn
                    FROM pier_tank_readings
                ) WHERE rn = 1
                """
            ).fetchall()
            reading_by_lot = {r["lot_id"]: r for r in latest}
            return {
                row["lot_id"]: {
                    "tank_id": row["tank_id"],
                    "lot_id": row["lot_id"],
                    "available_kg": float(row["available_kg"]),
                    "oxygen_mg_l": float(row["oxygen_mg_l"]),
                    "water_temp_c": float(row["water_temp_c"]),
                    "tank_status": row["tank_status"],
                    "updated_at": row["updated_at"],
                    "stock_version": int(row["stock_version"]),
                    "note": row["note"],
                    "latest_reading_ts": (
                        reading_by_lot[row["lot_id"]]["reading_ts"]
                        if row["lot_id"] in reading_by_lot
                        else row["updated_at"]
                    ),
                    "latest_reading_epoch": (
                        int(reading_by_lot[row["lot_id"]]["reading_epoch"])
                        if row["lot_id"] in reading_by_lot
                        else None
                    ),
                }
                for row in rows
            }

    def insert_survival_exposure_logs(
        self, logs: list[dict[str, Any]], replace_all: bool = False
    ) -> int:
        with self._lock:
            if replace_all:
                self._conn.execute("DELETE FROM survival_exposure_logs")
            inserted = 0
            for item in logs:
                ep = iso_to_epoch(str(item["event_ts"]))
                self._conn.execute(
                    """
                    INSERT INTO survival_exposure_logs(
                        lot_id, event_ts, event_epoch, position,
                        impressions, clicks, dispatched_kg, survived_kg, transit_loss_rate
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(item["lot_id"]),
                        epoch_to_iso(ep),
                        ep,
                        max(1, int(item.get("position", 1))),
                        max(0, int(item.get("impressions", 0))),
                        max(0, int(item.get("clicks", 0))),
                        max(0.0, float(item.get("dispatched_kg", 0.0))),
                        max(0.0, float(item.get("survived_kg", 0.0))),
                        max(0.0, min(1.0, float(item.get("transit_loss_rate", 0.0)))),
                    ),
                )
                inserted += 1
            self._conn.commit()
            return inserted

    def query_pit_logs(
        self,
        lot_ids: list[str],
        as_of_epoch: int,
        lookback_seconds: int | None = None,
    ) -> list[dict[str, Any]]:
        """严格按 event_epoch <= as_of_epoch 回溯历史成活率与曝光点击日志（防未来穿越）。"""
        if not lot_ids:
            return []
        placeholders = ",".join("?" for _ in lot_ids)
        params: list[Any] = list(lot_ids) + [int(as_of_epoch)]
        sql = (
            f"SELECT * FROM survival_exposure_logs "
            f"WHERE lot_id IN ({placeholders}) AND event_epoch <= ?"
        )
        if lookback_seconds is not None and lookback_seconds > 0:
            sql += " AND event_epoch >= ?"
            params.append(int(as_of_epoch) - int(lookback_seconds))
        sql += " ORDER BY lot_id ASC, event_epoch ASC, log_id ASC"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def get_recall_cache(
        self, query_fingerprint: str, as_of_ts: str
    ) -> tuple[dict[str, Any] | None, str]:
        """按键查询召回缓存；定点失效后仅受影响货批的缓存被拒绝，其它缓存保持命中。

        缓存键不再拼接全局策略/库存摘要：版本漂移通过显式 is_stale 标记传播，
        从而支持池况补报只失效引用受影响货批的缓存、不波及其它查询。
        """
        cache_key = f"{query_fingerprint}|{as_of_ts}"
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT cache_key, policy_digest, stock_digest, payload_json, is_stale
                FROM recall_cache
                WHERE query_fingerprint = ? AND as_of_ts = ?
                ORDER BY created_at DESC, rowid DESC
                """,
                (query_fingerprint, as_of_ts),
            ).fetchall()
            if not rows:
                return None, "CACHE_MISS"
            fresh = next((r for r in rows if int(r["is_stale"]) == 0), None)
            if fresh is not None:
                return json.loads(fresh["payload_json"]), "CACHE_HIT"
            # 存在但全部已被（定点或版本）标记陈旧：清理后触发重算
            self._conn.execute(
                "DELETE FROM recall_cache WHERE query_fingerprint = ? AND as_of_ts = ?",
                (query_fingerprint, as_of_ts),
            )
            self._conn.commit()
            return None, "CACHE_INVALIDATED_VERSION_CHANGE"

    def put_recall_cache(
        self,
        query_fingerprint: str,
        as_of_ts: str,
        payload: dict[str, Any],
        affected_lot_ids: Sequence[str] | None = None,
    ) -> str:
        digests = self.get_state_digests()
        cur_policy = digests["policy_digest"]
        cur_stock = digests["stock_digest"]
        cache_key = f"{query_fingerprint}|{as_of_ts}"
        # 规范化为 ",LOT-A,LOT-B," 形式，供定点失效做边界安全的子串匹配
        if affected_lot_ids:
            affected = "," + ",".join(sorted({str(x) for x in affected_lot_ids if str(x)})) + ","
        else:
            affected = ""
        with self._lock:
            # 同一查询指纹+时点仅保留一条最新缓存，重算即覆盖旧版本
            self._conn.execute(
                "DELETE FROM recall_cache WHERE query_fingerprint = ? AND as_of_ts = ?",
                (query_fingerprint, as_of_ts),
            )
            self._conn.execute(
                """
                INSERT INTO recall_cache(
                    cache_key, query_fingerprint, as_of_ts,
                    policy_digest, stock_digest, payload_json, created_at,
                    is_stale, affected_lot_ids
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    cache_key,
                    query_fingerprint,
                    as_of_ts,
                    cur_policy,
                    cur_stock,
                    _canonical_json(payload),
                    self._now_iso(),
                    affected,
                ),
            )
            self._conn.commit()
        return cache_key

    def save_audit_receipt(self, receipt: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO audit_receipts(
                    receipt_id, query_id, as_of_ts, status_code,
                    policy_digest, stock_digest, checksum_sha256, receipt_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(receipt["receipt_id"]),
                    str(receipt["query_id"]),
                    str(receipt["as_of_ts"]),
                    str(receipt["status_code"]),
                    str(receipt["policy_digest"]),
                    str(receipt["stock_digest"]),
                    str(receipt["checksum_sha256"]),
                    _canonical_json(receipt),
                    self._now_iso(),
                ),
            )
            self._conn.commit()

    def get_audit_receipt(self, receipt_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT receipt_json FROM audit_receipts WHERE receipt_id = ?",
                (receipt_id,),
            ).fetchone()
            return json.loads(row["receipt_json"]) if row else None

    def list_audit_receipts(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT receipt_json FROM audit_receipts ORDER BY created_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [json.loads(r["receipt_json"]) for r in rows]

    def bootstrap_from_files(
        self, catalog_path: str | Path, orders_path: str | Path
    ) -> dict[str, Any]:
        """从样例数据初始化禁渔通告、活水池快照与历史曝光成活率日志（若表为空）。"""
        with Path(catalog_path).open("r", encoding="utf-8") as fh:
            catalog = json.load(fh)
        with Path(orders_path).open("r", encoding="utf-8") as fh:
            orders_doc = json.load(fh)

        if not self.list_active_moratorium_orders():
            for order in orders_doc.get("orders", []):
                self.upsert_moratorium_order(order)
        if not self.get_tank_stock_map():
            for lot in catalog.get("lots", []):
                self.upsert_tank_stock(
                    {
                        "tank_id": lot["tank_id"],
                        "lot_id": lot["lot_id"],
                        "available_kg": lot["available_kg"],
                        "oxygen_mg_l": lot["oxygen_mg_l"],
                        "water_temp_c": lot["water_temp_c"],
                        "tank_status": lot["tank_status"],
                        "updated_at": lot["tank_updated_at"],
                        "reading_ts": lot["tank_updated_at"],
                        "note": "initial catalog snapshot",
                    }
                )
        else:
            # 防御性迁移：旧库已有库存快照但读数时序为空时，按快照 updated_at 补建初始读数
            with self._lock:
                reading_count = self._conn.execute(
                    "SELECT COUNT(*) AS cnt FROM pier_tank_readings"
                ).fetchone()["cnt"]
            if reading_count == 0:
                for lot_id, snap in self.get_tank_stock_map().items():
                    reading_ts = snap.get("latest_reading_ts") or snap["updated_at"]
                    with self._lock:
                        self._insert_tank_reading_locked(
                            tank_id=snap["tank_id"],
                            lot_id=lot_id,
                            oxygen_mg_l=snap["oxygen_mg_l"],
                            water_temp_c=snap["water_temp_c"],
                            tank_status=snap["tank_status"],
                            reading_ts=reading_ts,
                            backfilled=False,
                            note="backfilled from legacy tank snapshot",
                        )
                with self._lock:
                    new_digest = self._compute_stock_digest_locked()
                    self._bump_meta_locked("stock_revision", "stock_digest", new_digest)
                    self._conn.commit()
        with self._lock:
            existing_logs = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM survival_exposure_logs"
            ).fetchone()["cnt"]
        if existing_logs == 0:
            self.insert_survival_exposure_logs(catalog.get("survival_exposure_logs", []))
        return self.get_state_digests()
