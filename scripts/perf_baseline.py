#!/usr/bin/env python3
"""Measure PhotoMedit API listing and first-open derivative timings.

Usage:
    python scripts/perf_baseline.py <media_dir> [--library-id lib] [--limit 100]

Creates an isolated temporary configuration/cache pointing at <media_dir>,
starts the Flask test app, and times:
  1. folder media listing (cold and warm metadata cache)
  2. first-open thumbnail generation (cold and cached)
  3. first-open preview generation (cold and cached)

Run from the repository root with the backend dependencies installed.
"""

import argparse
import secrets
import shutil
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app import create_app
from backend.auth.jwt import JWTManager


def _timed_get(client, url, headers):
    start = time.perf_counter()
    resp = client.get(url, headers=headers)
    elapsed = time.perf_counter() - start
    if resp.status_code != 200:
        raise RuntimeError(f"GET {url} returned {resp.status_code}: {resp.get_data(as_text=True)[:200]}")
    return elapsed, resp


def main():
    parser = argparse.ArgumentParser(description="PhotoMedit 20MP load performance baseline")
    parser.add_argument("media_dir", help="Directory containing sample JPEG/RAW media")
    parser.add_argument("--library-id", default="perf")
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()

    media_dir = Path(args.media_dir).resolve()
    if not media_dir.is_dir():
        print(f"Path {media_dir} does not exist or is not a directory.", file=sys.stderr)
        sys.exit(1)

    work = Path(tempfile.mkdtemp(prefix="photomedit-perf-"))
    try:
        cache_root = work / "cache"
        cache_root.mkdir()
        jwt_secret = secrets.token_hex(32)
        config = {
            "server": {
                "port": 4750,
                "host": "127.0.0.1",
                "jwtSecret": jwt_secret,
                "corsOrigins": ["http://localhost:3000"],
            },
            "auth": {"enabled": True, "users": []},
            "libraries": [{"id": args.library_id, "name": "Perf sample", "rootPath": str(media_dir)}],
            "thumbnailCacheRoot": str(cache_root),
            "geocoding": {"enabled": False},
            "logging": {"level": "WARNING"},
        }
        config_path = work / "config.yaml"
        config_path.write_text(yaml.safe_dump(config), encoding="utf-8")

        app = create_app(str(config_path))
        app.config["TESTING"] = True
        client = app.test_client()
        token = JWTManager(jwt_secret).create_token("perf")["token"]
        headers = {"Authorization": f"Bearer {token}"}

        folder_id = urllib.parse.quote(f"{args.library_id}|", safe="")
        list_url = (
            f"/api/libraries/{args.library_id}/folders/{folder_id}/media"
            f"?reviewStatus=all&limit={args.limit}&offset=0"
        )
        list_cold, resp = _timed_get(client, list_url, headers)
        items = resp.get_json()
        if not items:
            print("No media files found in the sample directory.")
            return
        list_warm, _ = _timed_get(client, list_url, headers)
        print(f"Folder listing ({len(items)} items): cold {list_cold * 1000:.1f} ms, warm {list_warm * 1000:.1f} ms")

        media_id = urllib.parse.quote(items[0]["id"], safe="")
        for kind in ("thumbnail", "preview"):
            url = f"/api/media/{media_id}/{kind}"
            cold, resp_cold = _timed_get(client, url, headers)
            warm, resp_warm = _timed_get(client, url, headers)
            print(
                f"{kind.capitalize()}: cold {cold * 1000:.1f} ms ({len(resp_cold.data)} bytes), "
                f"cached {warm * 1000:.1f} ms ({len(resp_warm.data)} bytes), "
                f"ETag={resp_cold.headers.get('ETag')}"
            )
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
