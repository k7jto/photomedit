"""Metadata cache using SQLite."""
import sqlite3
import json
import os
from pathlib import Path

def get_cached_metadata(cache_root: str, media_path: str, mtime_ns: int, size: int) -> dict | None:
    """Retrieve cached metadata for a media file."""
    db_path = Path(cache_root) / 'metadata_index.sqlite'
    # Ensure cache_root exists
    os.makedirs(cache_root, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        # Ensure table exists
        cur.execute("""
            CREATE TABLE IF NOT EXISTS metadata_index (
                media_path TEXT,
                mtime_ns INTEGER,
                size INTEGER,
                metadata TEXT,
                PRIMARY KEY (media_path, mtime_ns, size)
            )
        """)
        cur.execute(
            "SELECT metadata FROM metadata_index WHERE media_path = ? AND mtime_ns = ? AND size = ?",
            (media_path, mtime_ns, size)
        )
        row = cur.fetchone()
        if row:
            return json.loads(row[0])
    except Exception:
        # Return None on any error (including missing table, missing file, etc.)
        return None
    finally:
        conn.close()
    return None

def set_cached_metadata(cache_root: str, media_path: str, mtime_ns: int, size: int, metadata: dict) -> None:
    """Store metadata in cache."""
    db_path = Path(cache_root) / 'metadata_index.sqlite'
    os.makedirs(cache_root, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        # Ensure table exists
        cur.execute(
            "CREATE TABLE IF NOT EXISTS metadata_index (media_path TEXT, mtime_ns INTEGER, size INTEGER, metadata TEXT, PRIMARY KEY (media_path, mtime_ns, size))"
        )
        cur.execute(
            "INSERT OR REPLACE INTO metadata_index (media_path, mtime_ns, size, metadata) VALUES (?, ?, ?, ?)",
            (media_path, mtime_ns, size, json.dumps(metadata))
        )
        conn.commit()
    finally:
        conn.close()