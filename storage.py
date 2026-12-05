from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

DB_PATH = Path(__file__).parent / "feederflex.db"


def init_db(db_path: Path = DB_PATH) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telemetry (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                device_id TEXT NOT NULL,
                source TEXT NOT NULL,
                voltage_v REAL,
                current_a REAL,
                power_w REAL,
                solar_power_w REAL,
                battery_soc_pct REAL,
                battery_status TEXT,
                fault_flag INTEGER DEFAULT 0,
                raw_json TEXT NOT NULL
            )
            """
        )
        conn.commit()


def save_telemetry(record: Dict[str, Any], db_path: Path = DB_PATH) -> int:
    init_db(db_path)
    with sqlite3.connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO telemetry (
                timestamp, device_id, source, voltage_v, current_a, power_w,
                solar_power_w, battery_soc_pct, battery_status, fault_flag, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["timestamp"],
                record["device_id"],
                record["source"],
                record.get("voltage_v"),
                record.get("current_a"),
                record.get("power_w"),
                record.get("solar_power_w"),
                record.get("battery_soc_pct"),
                record.get("battery_status"),
                1 if record.get("fault_flag") else 0,
                json.dumps(record),
            ),
        )
        conn.commit()
        return cur.lastrowid or 0


def get_latest_telemetry(db_path: Path = DB_PATH) -> Optional[Dict[str, Any]]:
    init_db(db_path)
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT raw_json FROM telemetry ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return json.loads(row[0]) if row else None


def get_history(limit: int = 50, db_path: Path = DB_PATH) -> List[Dict[str, Any]]:
    init_db(db_path)
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT raw_json FROM telemetry ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [json.loads(r[0]) for r in reversed(rows)]
