"""
database.py - SQLite storage for decision history and multimodal telemetry logs (Motion + Heart Rate + GPS).
"""

import sqlite3
import os
from datetime import datetime
from typing import List, Dict, Any, Optional

DB_PATH = os.path.join(os.path.dirname(__file__), "emergency_system.db")


def get_db_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_column(cursor: sqlite3.Cursor, table: str, column: str, col_def: str):
    cursor.execute(f"PRAGMA table_info({table})")
    existing = {row[1] for row in cursor.fetchall()}
    if column not in existing:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")


def init_db():
    conn = get_db_connection()
    cursor = conn.cursor()

    # Decisions & AI evaluations table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS decisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT NOT NULL,
        state TEXT NOT NULL,
        confidence REAL NOT NULL,
        g_force REAL NOT NULL,
        heart_rate_bpm REAL DEFAULT 0.0,
        hr_source TEXT DEFAULT 'UNKNOWN',
        latitude REAL,
        longitude REAL,
        in_safe_zone INTEGER DEFAULT 0,
        action_taken TEXT NOT NULL,
        reasoning TEXT NOT NULL
    )
    """)

    # Telemetry samples table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS telemetry_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT NOT NULL,
        device_id TEXT NOT NULL,
        g_force REAL NOT NULL,
        heart_rate_bpm REAL DEFAULT 0.0,
        hr_source TEXT DEFAULT 'UNKNOWN',
        accel_x REAL,
        accel_y REAL,
        accel_z REAL,
        latitude REAL,
        longitude REAL,
        speed REAL
    )
    """)

    # Safe migrations for pre-existing databases
    _ensure_column(cursor, "decisions", "heart_rate_bpm", "REAL DEFAULT 0.0")
    _ensure_column(cursor, "decisions", "hr_source", "TEXT DEFAULT 'UNKNOWN'")
    _ensure_column(cursor, "telemetry_logs", "heart_rate_bpm", "REAL DEFAULT 0.0")
    _ensure_column(cursor, "telemetry_logs", "hr_source", "TEXT DEFAULT 'UNKNOWN'")

    conn.commit()
    conn.close()


def log_decision(
    state: str,
    confidence: float,
    g_force: float,
    latitude: Optional[float],
    longitude: Optional[float],
    in_safe_zone: bool,
    action_taken: str,
    reasoning: str,
    heart_rate_bpm: float = 0.0,
    hr_source: str = "UNKNOWN",
    timestamp: Optional[str] = None
) -> int:
    if timestamp is None:
        timestamp = datetime.now().isoformat()

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
    INSERT INTO decisions (
        timestamp, state, confidence, g_force, heart_rate_bpm, hr_source,
        latitude, longitude, in_safe_zone, action_taken, reasoning
    )
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        timestamp,
        state,
        round(confidence, 2),
        round(g_force, 2),
        round(float(heart_rate_bpm), 1),
        hr_source,
        latitude,
        longitude,
        int(in_safe_zone),
        action_taken,
        reasoning,
    ))

    inserted_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return inserted_id


def _optional_float(value) -> Optional[float]:
    """Returns None instead of crashing when GPS fields are missing."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def log_telemetry(data: Dict[str, Any]):
    timestamp = data.get("timestamp")
    if isinstance(timestamp, (int, float)):
        timestamp = datetime.fromtimestamp(timestamp / 1000.0).isoformat()
    elif timestamp is None:
        timestamp = datetime.now().isoformat()

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
    INSERT INTO telemetry_logs (
        timestamp, device_id, g_force, heart_rate_bpm, hr_source,
        accel_x, accel_y, accel_z, latitude, longitude, speed
    )
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        str(timestamp),
        data.get("device_id", "unknown"),
        float(data.get("g_force", 0.0)),
        float(data.get("heart_rate_bpm", 0.0)),
        str(data.get("hr_source", "UNKNOWN")),
        float(data.get("accel_x", 0.0)),
        float(data.get("accel_y", 0.0)),
        float(data.get("accel_z", 0.0)),
        _optional_float(data.get("latitude")),
        _optional_float(data.get("longitude")),
        _optional_float(data.get("speed")),
    ))
    conn.commit()
    conn.close()


def get_recent_decisions(limit: int = 50) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM decisions ORDER BY id DESC LIMIT ?", (limit,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_recent_telemetry(limit: int = 100) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM telemetry_logs ORDER BY id DESC LIMIT ?", (limit,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]
