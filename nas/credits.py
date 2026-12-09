"""Attribution list (credits.csv written by scripts/fetch_sample_photos.py), looked up by SHA-256."""

from __future__ import annotations

import csv
import logging
import os
import threading

log = logging.getLogger("nas.credits")

FIELDS = ("author", "author_profile_url", "license", "license_url", "source_url", "title")
EMPTY = {name: None for name in FIELDS}


def _clean(value):
    value = (value or "").strip()
    return value or None


class Credits:
    """Reloads the CSV whenever its mtime or size changes; a missing file means no credits."""

    def __init__(self, path) -> None:
        self.path = os.fspath(path)
        self._lock = threading.Lock()
        self._sig = None
        self._rows: dict[str, dict] = {}

    def _signature(self):
        try:
            st = os.stat(self.path)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _load(self) -> dict[str, dict]:
        rows: dict[str, dict] = {}
        with open(self.path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                sha = _clean(row.get("sha256"))
                if sha:
                    rows[sha.lower()] = {name: _clean(row.get(name)) for name in FIELDS}
        return rows

    def _refresh(self) -> None:
        sig = self._signature()
        if sig != self._sig:
            if sig is None:
                self._rows = {}
            else:
                try:
                    self._rows = self._load()
                except (OSError, csv.Error, UnicodeDecodeError) as exc:
                    log.warning("無法讀取出處清單 %s：%s", self.path, exc)
                    self._rows = {}
            self._sig = sig

    def lookup(self, sha256: str) -> dict:
        """The credit fields for this content hash; all None when unknown."""
        with self._lock:
            self._refresh()
            row = self._rows.get((sha256 or "").lower())
        return dict(row) if row is not None else dict(EMPTY)
