"""Remember files named in chat (path, size, content hash) so a link survives the file being moved or renamed."""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from .db import Database, now

PREVIEW_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".txt", ".md", ".json", ".csv", ".log")
_ABS_RE = re.compile(r"(?<![\w/.])(/(?:Users|home|tmp|private|var|opt|Volumes)/[^\s)\"'`<>\]]+?)(?=[\s)\"'`<>\]]|$)")
MAX_HASH_BYTES = 64 * 1024 * 1024
MAX_WALK_FILES = 30000
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "Library"}


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def record_paths(db: Database, text: str) -> None:
    """Index every existing previewable file whose absolute path appears in `text` (best effort, never raises)."""
    if not text or "/" not in text:
        return
    try:
        for m in _ABS_RE.finditer(text):
            raw = m.group(1).rstrip(".,;:")
            if not raw.lower().endswith(PREVIEW_EXTS):
                continue
            p = Path(raw)
            if not p.is_file() or p.stat().st_size > MAX_HASH_BYTES:
                continue
            key, size = str(p.resolve()), p.stat().st_size
            row = db.one("SELECT size FROM file_index WHERE path=?", (key,))
            if row and row["size"] == size:
                continue
            db.execute("INSERT INTO file_index (path,size,sha,seen_at) VALUES (?,?,?,?) ON CONFLICT(path) DO UPDATE "
                       "SET size=excluded.size, sha=excluded.sha, seen_at=excluded.seen_at", (key, size, sha256_of(p), now()))
    except (OSError, ValueError):
        pass


def find_moved(db: Database, old: Path, roots: list[Path]) -> Path | None:
    """Where did the file once at `old` go? Look for a file with the same size and hash under the root that held it."""
    row = db.one("SELECT size, sha FROM file_index WHERE path=?", (str(old),))
    if not row:
        return None
    base = next((r for r in roots if old.is_relative_to(r)), None)
    if base is None:
        return None
    seen = 0
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for name in filenames:
            seen += 1
            if seen > MAX_WALK_FILES:
                return None
            if not name.lower().endswith(PREVIEW_EXTS):
                continue
            cand = Path(dirpath) / name
            try:
                if cand.stat().st_size == row["size"] and sha256_of(cand) == row["sha"]:
                    return cand.resolve()
            except OSError:
                continue
    return None
