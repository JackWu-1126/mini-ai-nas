"""In-memory brute-force inner-product index. The indexer writes, search reads."""

from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Hit:
    id: int
    path: str
    sha256: str
    score: float


class VectorIndex:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = (np.zeros((0, 0), dtype=np.float32), [], [], [])

    def __len__(self) -> int:
        with self._lock:
            return len(self._state[1])

    def replace(self, rows) -> None:
        """rows: iterable of (id, relpath, sha256, embedding bytes/array). Swapped in one step."""
        ids, paths, shas, vecs = [], [], [], []
        dim = None
        for photo_id, relpath, sha, emb in rows:
            vec = np.frombuffer(emb, dtype=np.float32) if isinstance(emb, (bytes, bytearray, memoryview)) else np.asarray(emb, dtype=np.float32)
            if dim is None:
                dim = vec.shape[0]
            if vec.shape[0] != dim:
                continue
            ids.append(photo_id)
            paths.append(relpath)
            shas.append(sha)
            vecs.append(vec)
        matrix = np.stack(vecs).astype(np.float32, copy=False) if vecs else np.zeros((0, 0), dtype=np.float32)
        with self._lock:
            self._state = (matrix, ids, paths, shas)

    def query(self, vector, k: int = 20) -> list[Hit]:
        with self._lock:
            matrix, ids, paths, shas = self._state
        if len(ids) == 0 or k <= 0:
            return []
        vec = np.asarray(vector, dtype=np.float32)
        if vec.shape != (matrix.shape[1],):
            raise ValueError(f"向量維度 {vec.shape} 和索引 {matrix.shape[1]} 不符")
        scores = matrix @ vec
        order = np.argsort(-scores, kind="stable")[:k]
        return [Hit(ids[i], paths[i], shas[i], float(scores[i])) for i in order]
