"""Bounded shared-file progress records for Live Monitoring requests."""
from __future__ import annotations
import json
import os
import re
import tempfile
import time
import uuid
from pathlib import Path
from flask import current_app

TTL_SECONDS = 3600
_TOKEN_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$", re.I)

def _directory() -> Path:
    path = Path(current_app.instance_path) / "live_monitoring_progress"
    path.mkdir(parents=True, exist_ok=True)
    return path

def valid_token(token: str) -> bool:
    return bool(_TOKEN_RE.fullmatch(token or ""))

def _path(token: str) -> Path:
    if not valid_token(token):
        raise ValueError("invalid progress token")
    return _directory() / (token + ".json")

def _prune(directory: Path, now: float) -> None:
    for item in directory.glob("*.json"):
        try:
            if now - item.stat().st_mtime > TTL_SECONDS:
                item.unlink(missing_ok=True)
        except OSError:
            continue

def create(token: str, owner: str, total: int) -> None:
    update(token, owner, "Starting", 0, total, "running", started=time.time())

def update(token: str, owner: str, stage: str, completed: int, total: int, status: str = "running", started: float | None = None) -> None:
    now = time.time()
    directory = _directory()
    _prune(directory, now)
    path = _path(token)
    old = read(token)
    if old and old.get("owner") != owner:
        raise ValueError("progress token already belongs to another owner")
    start = started if started is not None else (old or {}).get("started", now)
    record = {"owner": owner, "stage": str(stage)[:80], "completed": max(0, int(completed)), "total": max(0, int(total)), "elapsed_seconds": round(max(0, now-start), 2), "status": status, "started": start, "updated": now}
    fd, tmp = tempfile.mkstemp(prefix=".progress-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f)
        os.replace(tmp, path)
    finally:
        try: os.unlink(tmp)
        except OSError: pass

def read(token: str) -> dict | None:
    try:
        path = _path(token)
        if time.time() - path.stat().st_mtime > TTL_SECONDS:
            path.unlink(missing_ok=True)
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return None
