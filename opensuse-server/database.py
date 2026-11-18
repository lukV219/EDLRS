"""
database.py - SQLite storage for decision history and telemetry logs.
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
        accel_x REAL,
        accel_y REAL,
        accel_z REAL,
        latitude REAL,
        longitude REAL,
        speed REAL
    )
    """)
    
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
    timestamp: Optional[str] = None
) -> int:
    if timestamp is None:
        timestamp = datetime.now().isoformat()
        
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
    INSERT INTO decisions (timestamp, state, confidence, g_force, latitude, longitude, in_safe_zone, action_taken, reasoning)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (timestamp, state, round(confidence, 2), round(g_force, 2), latitude, longitude, int(in_safe_zone), action_taken, reasoning))
    
    inserted_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return inserted_id

def log_telemetry(data: Dict[str, Any]):
    timestamp = data.get("timestamp")
    if isinstance(timestamp, (int, float)):
        timestamp = datetime.fromtimestamp(timestamp / 1000.0).isoformat()
    elif timestamp is None:
        timestamp = datetime.now().isoformat()
        
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
    INSERT INTO telemetry_logs (timestamp, device_id, g_force, accel_x, accel_y, accel_z, latitude, longitude, speed)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        str(timestamp),
        data.get("device_id", "unknown"),
        float(data.get("g_force", 0.0)),
        float(data.get("accel_x", 0.0)),
        float(data.get("accel_y", 0.0)),
        float(data.get("accel_z", 0.0)),
        float(data.get("latitude", 0.0)),
        float(data.get("longitude", 0.0)),
        float(data.get("speed", 0.0))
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
