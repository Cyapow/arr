"""Shared helpers for the download-housekeeping scripts.

The *arr apps do not all speak the same API version: Radarr and Sonarr are on
v3, Lidarr is still on v1. Getting that wrong returns 404, which is easy to
mistake for "nothing queued" — and anything that then treats a queued download
as an orphan will delete a file the app is about to import.
"""

import json
import os
import re
import sys
import urllib.request
from pathlib import Path

ARR_DIR = Path(__file__).resolve().parent.parent

# name -> (port, api version)
APPS = {
    "radarr": (7878, "v3"),
    "sonarr": (8989, "v3"),
    "lidarr": (8686, "v1"),
}


def load_env():
    env = {}
    f = ARR_DIR / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    env.update({k: v for k, v in os.environ.items() if k.startswith("LAN_")})
    return env


HOST = load_env().get("LAN_IP") or sys.exit(
    "LAN_IP is not set -- add it to .env (the server's LAN address)")


def api_key(app):
    cfg = ARR_DIR / "config" / app / "config.xml"
    m = re.search(r"<ApiKey>([^<]+)</ApiKey>", cfg.read_text())
    if not m:
        raise RuntimeError(f"no <ApiKey> in {cfg}")
    return m.group(1)


def queued_paths():
    """Every download-client path the *arr apps are currently working on.

    Exits rather than returning a partial set: a half-read answer would make
    queued downloads look unreferenced, and the callers delete or relink on
    that basis.
    """
    paths = set()
    for app, (port, ver) in APPS.items():
        url = f"http://{HOST}:{port}/api/{ver}/queue?pageSize=200"
        try:
            req = urllib.request.Request(url, headers={"X-Api-Key": api_key(app)})
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.load(r)
        except Exception as e:
            sys.exit(f"cannot read {app}'s queue ({e}) -- refusing to touch anything")
        for rec in data.get("records", []):
            for field in ("outputPath", "title", "downloadId"):
                v = rec.get(field)
                if isinstance(v, str) and v:
                    paths.add(v)
    return paths


def is_queued(path, queued):
    s = str(path)
    return any(q in s or s in q or path.name in q for q in queued)
