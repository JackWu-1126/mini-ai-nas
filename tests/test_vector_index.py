import threading
import unittest

import numpy as np

from nas.vector_index import VectorIndex


def rows(*vecs):
    return [(i + 1, f"p{i}.png", f"sha{i}", np.asarray(v, dtype=np.float32)) for i, v in enumerate(vecs)]


class VectorIndexTest(unittest.TestCase):
    def test_empty(self):
        idx = VectorIndex()
        self.assertEqual(len(idx), 0)
        self.assertEqual(idx.query([1, 0, 0]), [])

    def test_orders_by_score_descending(self):
        idx = VectorIndex()
        idx.replace(rows([0, 1, 0], [1, 0, 0], [0.8, 0.6, 0]))
        hits = idx.query([1, 0, 0])
        self.assertEqual([h.path for h in hits], ["p1.png", "p2.png", "p0.png"])
        self.assertEqual([h.id for h in hits], [2, 3, 1])
        self.assertEqual(hits[0].sha256, "sha1")
        self.assertAlmostEqual(hits[0].score, 1.0, places=5)
        self.assertEqual(sorted((h.score for h in hits), reverse=True), [h.score for h in hits])

    def test_k_limits_results(self):
        idx = VectorIndex()
        idx.replace(rows(*([[1, 0, 0]] * 30)))
        self.assertEqual(len(idx.query([1, 0, 0])), 20)
        self.assertEqual(len(idx.query([1, 0, 0], k=3)), 3)

    def test_accepts_bytes_embeddings(self):
        idx = VectorIndex()
        idx.replace([(1, "a.png", "s", np.asarray([0, 1, 0], dtype=np.float32).tobytes())])
        self.assertEqual(idx.query([0, 1, 0])[0].path, "a.png")

    def test_replace_swaps_everything_and_empty_clears(self):
        idx = VectorIndex()
        idx.replace(rows([1, 0, 0], [0, 1, 0]))
        self.assertEqual(len(idx), 2)
        idx.replace(rows([0, 0, 1]))
        self.assertEqual([h.path for h in idx.query([0, 0, 1])], ["p0.png"])
        idx.replace([])
        self.assertEqual((len(idx), idx.query([0, 0, 1])), (0, []))

    def test_dimension_mismatch_query_raises(self):
        idx = VectorIndex()
        idx.replace(rows([1, 0, 0]))
        with self.assertRaises(ValueError):
            idx.query([1, 0])

    def test_concurrent_query_during_replace(self):
        idx = VectorIndex()
        idx.replace(rows([1, 0, 0], [0, 1, 0]))
        errors = []

        def reader():
            try:
                for _ in range(300):
                    hits = idx.query([1, 0, 0])
                    assert len(hits) in (0, 1, 2)
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        t = threading.Thread(target=reader)
        t.start()
        for i in range(300):
            idx.replace(rows([1, 0, 0]) if i % 2 else rows([1, 0, 0], [0, 1, 0]))
        t.join()
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
