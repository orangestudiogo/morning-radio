"""Retention rules for generated media: gh-pages keeps only RSS-listed MP3s; local disk keeps the last few days."""
from __future__ import annotations

import datetime
import re
import shutil
from pathlib import Path

LOCAL_KEEP_DAYS = 3

# Only the daily pipeline's own file names; previews, English trials and voice samples never match.
_DAILY_OUTPUT = re.compile(
    r"^(\d{4}-\d{2}-\d{2})(?:[-_]special(?:_\d+)?)?_"
    r"(?:eric_peggy_final\.mp3|youtube_nvenc_24fps\.mp4|youtube_short\.mp4|bonus_short\.mp4)$"
)
_DAILY_MIX = re.compile(r"^full_mix_(\d{4})(\d{2})(\d{2})(?:special)?\.m4a$")
_DIGEST_WORK = re.compile(r"^_work_digest_(\d{4}-\d{2}-\d{2})$")


def prune_unlisted_mp3s(site_dir: Path) -> list[str]:
    """Delete MP3s that feed.xml no longer references (file mtime is useless: checkout resets it)."""
    feed = site_dir / "feed.xml"
    listed = set(re.findall(r"/([^/\"?]+\.mp3)", feed.read_text(encoding="utf-8"))) if feed.exists() else set()
    if not listed:
        return []
    removed = []
    for p in sorted(site_dir.glob("*.mp3")):
        if p.name not in listed:
            p.unlink()
            removed.append(p.name)
    return removed


def prune_local_media(base_dir: Path, today: datetime.date, keep_days: int = LOCAL_KEEP_DAYS) -> list[str]:
    """Delete daily MP3/MP4/mix files dated before the last `keep_days` days (today included)."""
    oldest_kept = today - datetime.timedelta(days=keep_days - 1)
    removed = []
    for folder, pattern in (
        (base_dir / "output", _DAILY_OUTPUT),
        (base_dir / "output", _DIGEST_WORK),
        (base_dir / "yt_video" / "public", _DAILY_MIX),
    ):
        for p in sorted(folder.glob("*")):
            m = pattern.match(p.name)
            if not m or datetime.date.fromisoformat("-".join(m.groups())) >= oldest_kept:
                continue
            try:
                shutil.rmtree(p) if p.is_dir() else p.unlink()
                removed.append(p.name)
            except OSError as e:
                print(f"[cleanup] skipped {p.name}: {e}", flush=True)
    return removed
