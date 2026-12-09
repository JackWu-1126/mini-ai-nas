"""Scan-and-reconcile indexer (see the design's 掃描與調和演算法)."""

from __future__ import annotations

import hashlib
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path

from .imaging import (
    has_supported_extension,
    is_hidden,
    is_zone_identifier,
    load_image,
    make_thumbnail,
    thumb_path,
)
from .store import ORPHAN_GRACE_SECONDS

log = logging.getLogger("nas.indexer")

STABLE_SECONDS = 1.0
GPU_BATCH = 16
CPU_BATCH = 4
EMBED_BATCH_RETRIES = 3  # whole-batch failures before files are tried one by one
BACKOFF_SECONDS = (5, 10, 30, 60)  # model outage: wait before the next attempt (capped at the last value)


@dataclass
class _Candidate:
    key: tuple
    changed_at: float
    seen: int = 1
    sha: str | None = None


@dataclass
class _Loaded:
    sha: str
    image: object
    fmt: str
    width: int
    height: int
    thumb: bytes


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class Indexer:
    def __init__(self, settings, store, embedder_provider, clock=time.monotonic, wall_clock=time.time, batch_size=None):
        self.settings = settings
        self.store = store
        self.embedder_provider = embedder_provider
        self.clock = clock
        self.wall_clock = wall_clock
        self.batch_size = batch_size
        from .vector_index import VectorIndex

        self.index = VectorIndex()
        self.embedded_since_start = 0
        self.pending = 0
        self._cand: dict[str, _Candidate] = {}
        self._skipped: dict[str, tuple] = {}  # relpath -> stat key that was already reported
        self._first_poll = True
        self._root_missing_warned = False
        self._backlog = False
        self._embed_failures = 0
        self._outage_level = 0
        self._embed_retry_at = 0.0
        self._known: dict = {}
        self._drop: list[str] = []
        root = Path(settings.photo_dir)
        if not root.exists():
            root.mkdir(parents=True, exist_ok=True)
            log.info("照片資料夾不存在，已建立：%s", root)

    def status(self) -> dict:
        return {"indexed": len(self.index), "pending": self.pending, "embedded_since_start": self.embedded_since_start}

    # ---- scanning ----------------------------------------------------
    def _report_once(self, rel: str, key: tuple, level: int, reason: str) -> None:
        if self._skipped.get(rel) != key:
            self._skipped[rel] = key
            log.log(level, "略過 %s：%s", rel, reason)

    def _scan(self):
        """(files, ignored): files = {relpath: (abspath, key)}; None if the folder is gone."""
        root = Path(self.settings.photo_dir)
        files: dict[str, tuple] = {}
        ignored: set[str] = set()
        stack = [(str(root), "")]
        while stack:
            directory, prefix = stack.pop()
            try:
                with os.scandir(directory) as it:
                    entries = list(it)
            except OSError as exc:
                if directory == str(root):
                    return None
                log.warning("無法讀取資料夾 %s：%s", directory, exc)
                continue
            for entry in entries:
                name = entry.name
                if is_hidden(name):
                    continue
                if entry.is_symlink():
                    continue
                rel = prefix + name
                try:
                    if entry.is_dir():
                        stack.append((entry.path, rel + "/"))
                        continue
                    if not entry.is_file():
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                key = (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino)
                if is_zone_identifier(name):
                    ignored.add(rel)
                    self._report_once(rel, key, logging.DEBUG, "Zone.Identifier 附屬檔")
                elif not has_supported_extension(name):
                    ignored.add(rel)
                    self._report_once(rel, key, logging.INFO, "不支援的格式")
                else:
                    files[rel] = (entry.path, key)
        return files, ignored

    def _skip(self, rel: str, key: tuple, reason: str, drop: bool = True) -> None:
        self._cand.pop(rel, None)
        if drop and rel in self._known:
            self._drop.append(rel)  # an indexed path turned bad: take it out of the index (file untouched)
        self._report_once(rel, key, logging.WARNING, reason)

    # ---- one reconcile pass -------------------------------------------
    def poll_once(self) -> None:
        now = self.clock()
        scanned = self._scan()
        if scanned is None:
            if not self._root_missing_warned:
                log.warning("照片資料夾不見了，略過這次掃描：%s", self.settings.photo_dir)
                self._root_missing_warned = True
            if self._first_poll:  # still serve what the index already knows
                self.index.replace(self.store.index_rows())
                self._first_poll = False
            return
        self._root_missing_warned = False
        files, ignored = scanned
        known = self.store.known_paths()
        self._known = known
        self._drop = []

        for rel in [r for r in self._cand if r not in files]:
            del self._cand[rel]
        self._skipped = {r: k for r, k in self._skipped.items() if r in files or r in ignored}

        gone = [rel for rel in known if rel not in files]
        for rel, (_, key) in files.items():
            if self._skipped.get(rel) == key:
                continue
            self._skipped.pop(rel, None)
            if rel in known and known[rel][2] == key:
                self._cand.pop(rel, None)
                continue
            cand = self._cand.get(rel)
            if cand is None or cand.key != key:
                self._cand[rel] = _Candidate(key, now)
            else:
                cand.seen += 1

        # hash stable candidates; split into "reuse an existing blob" and "needs a vector"
        reuse: list[str] = []
        groups: dict[str, list[str]] = {}
        for rel in sorted(self._cand):
            cand = self._cand[rel]
            if cand.seen < 2 or now - cand.changed_at < STABLE_SECONDS:
                continue
            abspath, key = files[rel]
            if cand.sha is None:
                if key[0] > self.settings.max_file_bytes:
                    self._skip(rel, key, f"檔案超過 {self.settings.max_file_mb} MB")
                    continue
                try:
                    cand.sha = sha256_file(abspath)
                except OSError as exc:
                    self._skip(rel, key, f"無法讀取（{exc}）", drop=False)
                    continue
            if self.store.has_blob(cand.sha):
                reuse.append(rel)
            else:
                groups.setdefault(cand.sha, []).append(rel)

        loaded, vectors = self._embed_batch(groups, files)

        gone = gone + [rel for rel in self._drop if rel not in gone]
        wrote = bool(gone or reuse or loaded)
        if wrote:
            wall = self.wall_clock()
            written: list[str] = []
            new_blobs = 0
            with self.store.transaction():
                for rel in gone:
                    self.store.delete_path(rel, wall)
                for item, vec in zip(loaded, vectors):
                    if self.store.insert_blob(item.sha, vec, item.fmt, item.width, item.height):
                        new_blobs += 1
                    for rel in groups[item.sha]:
                        self.store.upsert_path(rel, item.sha, files[rel][1], wall)
                        written.append(rel)
                for rel in reuse:
                    self.store.upsert_path(rel, self._cand[rel].sha, files[rel][1], wall)
                    written.append(rel)
            self.embedded_since_start += new_blobs
            for rel in written:
                self._cand.pop(rel, None)

        first = self._first_poll
        if wrote or first:
            self.index.replace(self.store.index_rows())
            self._first_poll = False

        if not self._cand:
            self._reap()
        self.pending = len(self._cand)

    def _embed_batch(self, groups, files):
        """Embed at most one batch of distinct contents; returns (loaded, vectors)."""
        self._backlog = False
        if self.clock() < self._embed_retry_at:
            return [], []  # model outage backoff: not due yet
        embedder = self.embedder_provider() if groups else None
        if embedder is None:
            return [], []
        size = self.batch_size or (GPU_BATCH if embedder.device == "cuda" else CPU_BATCH)
        shas = list(groups)
        self._backlog = len(shas) > size
        loaded: list[_Loaded] = []
        for sha in shas[:size]:
            abspath, key = files[groups[sha][0]]
            try:
                img = load_image(abspath, self.settings.max_pixels)
                thumb = make_thumbnail(img.image)
            except Exception as exc:
                for rel in groups[sha]:
                    self._skip(rel, files[rel][1], str(exc))
                continue
            loaded.append(_Loaded(sha, img.image, img.format, img.width, img.height, thumb))
        if not loaded:
            return [], []
        try:
            vectors = embedder.embed_images([item.image for item in loaded])
            self._embed_ok()  # batch ok
        except Exception as exc:
            self._embed_failures += 1
            if self._embed_failures < EMBED_BATCH_RETRIES:
                log.warning("向量計算失敗（第 %d 次），下一輪重試：%s", self._embed_failures, type(exc).__name__)
                self._backlog = False
                return [], []
            loaded, vectors = self._embed_one_by_one(embedder, loaded, groups, files)
            if not loaded:
                self._backlog = False  # outage or all bad: do not spin, wait for the next interval
                return [], []
        for item in loaded:
            self._write_thumb(item)
        return loaded, vectors

    def _embed_ok(self) -> None:
        self._embed_failures = 0
        self._outage_level = 0
        self._embed_retry_at = 0.0

    def _embed_one_by_one(self, embedder, loaded, groups, files):
        """After repeated whole-batch failures, try each file alone.

        If some succeed, the ones that fail are bad files. If every one fails, it is a model outage:
        blame no file, keep everything queued and retry later with backoff.
        """
        good, vectors, failed = [], [], []
        for item in loaded:
            try:
                vec = embedder.embed_images([item.image])[0]
            except Exception as exc:
                failed.append((item, exc))
                continue
            good.append(item)
            vectors.append(vec)
        if not good:
            delay = BACKOFF_SECONDS[min(self._outage_level, len(BACKOFF_SECONDS) - 1)]
            self._outage_level += 1
            self._embed_retry_at = self.clock() + delay
            log.warning("模型暫時無法計算向量，%d 秒後重試（不會略過任何檔案）：%s", delay, type(failed[0][1]).__name__)
            return [], []
        for item, exc in failed:
            for rel in groups[item.sha]:
                self._skip(rel, files[rel][1], f"向量計算失敗（{type(exc).__name__}）")
        self._embed_ok()  # per-file ok
        return good, vectors
    def _write_thumb(self, item: _Loaded) -> None:
        path = thumb_path(self.settings.thumbs_dir, item.sha)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(item.thumb)
        os.replace(tmp, path)

    def _reap(self) -> None:
        for sha in self.store.reap_orphans(self.wall_clock(), ORPHAN_GRACE_SECONDS):
            try:
                thumb_path(self.settings.thumbs_dir, sha).unlink(missing_ok=True)
            except OSError as exc:
                log.warning("無法刪除縮圖 %s：%s", sha, exc)

    def run_forever(self, stop_event) -> None:
        while not stop_event.is_set():
            try:
                self.poll_once()
            except Exception:
                log.exception("掃描失敗，下一輪再試")
                self._backlog = False
            stop_event.wait(0 if self._backlog else self.settings.poll_seconds)
