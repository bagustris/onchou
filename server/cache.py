"""Disk cache for synthesized references.

Synthesis is the slowest thing in the request path and its input is fully
determined by (reading, accent, voice, particle, engine version), so it
caches perfectly. Free Hugging Face Spaces give no persistent disk, so this
lives under /tmp and is deliberately bounded: an unbounded cache on an
ephemeral filesystem is just a slow memory leak.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


class ReferenceCache:
    """Bounded on-disk cache of (metadata json, wav bytes) pairs."""

    def __init__(self, directory: Path, max_entries: int) -> None:
        self._dir = directory
        self._max_entries = max(1, max_entries)
        self._lock = threading.Lock()
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            log.warning("cache directory unusable (%s); caching disabled", exc)
            self._dir = None  # type: ignore[assignment]

    def _paths(self, key: str) -> tuple[Path, Path]:
        return self._dir / f"{key}.json", self._dir / f"{key}.wav"

    def get(self, key: str) -> tuple[dict[str, Any], bytes] | None:
        if self._dir is None:
            return None
        meta_path, wav_path = self._paths(key)
        try:
            if not (meta_path.exists() and wav_path.exists()):
                return None
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            wav = wav_path.read_bytes()
        except (OSError, ValueError) as exc:
            log.debug("cache read failed for %s: %s", key, exc)
            return None
        # Touch so the eviction pass treats this as recently used.
        try:
            meta_path.touch()
            wav_path.touch()
        except OSError:
            pass
        return meta, wav

    def put(self, key: str, meta: dict[str, Any], wav: bytes) -> None:
        if self._dir is None:
            return
        meta_path, wav_path = self._paths(key)
        try:
            wav_path.write_bytes(wav)
            meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            log.debug("cache write failed for %s: %s", key, exc)
            return
        self._evict()

    def _evict(self) -> None:
        """Drop the least recently touched entries past the cap."""
        if self._dir is None:
            return
        with self._lock:
            try:
                entries = sorted(
                    self._dir.glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True
                )
            except OSError:
                return
            for stale in entries[self._max_entries:]:
                for path in (stale, stale.with_suffix(".json")):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
