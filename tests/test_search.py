import unittest

from nas.embedder import FakeEmbedder
from nas.search import MAX_QUERY_CHARS, TOP_K, QueryError, search
from nas.vector_index import VectorIndex


class NoCredits:
    def lookup(self, sha):
        return {"author": None, "license": None}


class Recorder(FakeEmbedder):
    pass


def build_index(embedder, colors):
    """colors: list of (r, g, b); id = position + 1."""
    from PIL import Image

    index = VectorIndex()
    rows = []
    for i, color in enumerate(colors, start=1):
        vec = embedder.embed_images([Image.new("RGB", (4, 4), color)])[0]
        rows.append((i, f"p{i}.png", f"sha{i}", vec.tobytes()))
    index.replace(rows)
    return index


class SearchTest(unittest.TestCase):
    def setUp(self):
        self.embedder = Recorder()
        self.index = build_index(self.embedder, [(255, 0, 0), (0, 255, 0), (0, 0, 255)])

    def run_search(self, q, threshold=0.3, embedder="default", index=None):
        emb = self.embedder if embedder == "default" else embedder
        return search(q, emb, self.index if index is None else index, NoCredits(), threshold)

    def test_best_match_first_and_shape(self):
        out = self.run_search("綠色")
        self.assertEqual(out["state"], "ok")
        self.assertEqual(out["results"][0]["path"], "p2.png")
        self.assertEqual(out["results"][0]["score"], 1.0)
        self.assertEqual(set(out["results"][0]), {"id", "path", "sha256", "score", "author", "license"})
        self.assertEqual(out["threshold"], 0.3)

    def test_score_rounded_to_four_decimals(self):
        out = self.run_search("沒有顏色")  # default vector (1,1,1)/sqrt3 -> 0.57735...
        self.assertEqual(out["results"][0]["score"], 0.5774)

    def test_at_most_top_k(self):
        index = build_index(self.embedder, [(255, i, 0) for i in range(TOP_K + 5)])
        self.assertEqual(len(self.run_search("紅", index=index)["results"]), TOP_K)
        self.assertEqual(TOP_K, 20)

    def test_fewer_hits_than_k(self):
        self.assertEqual(len(self.run_search("紅")["results"]), 3)

    def test_empty_index(self):
        out = self.run_search("紅", index=VectorIndex())
        self.assertEqual(out["results"], [])
        self.assertFalse(out["low_match"])

    def test_low_match_when_best_below_threshold(self):  # AC-22
        self.assertTrue(self.run_search("沒有顏色", threshold=0.6)["low_match"])
        self.assertFalse(self.run_search("沒有顏色", threshold=0.5)["low_match"])

    def test_low_match_boundary_equal_is_not_low(self):
        self.assertFalse(self.run_search("紅", threshold=1.0)["low_match"])

    def test_loading_state_when_model_not_ready(self):  # AC-20
        out = self.run_search("紅", embedder=None)
        self.assertEqual(out, {"state": "loading", "message": "模型載入中", "results": []})

    def test_query_is_stripped(self):
        self.assertEqual(self.run_search("  紅  ")["results"][0]["path"], "p1.png")

    def test_empty_and_blank_rejected(self):  # AC-5
        for q in ("", "   ", "\n\t", None, 5):
            with self.assertRaises(QueryError) as ctx:
                self.run_search(q)
            self.assertEqual(str(ctx.exception), "請輸入要找的內容")
        self.assertEqual(self.embedder.text_calls, 0)

    def test_length_limit_counts_characters_after_strip(self):  # AC-5
        self.assertEqual(MAX_QUERY_CHARS, 200)
        self.run_search("紅" * 200)
        self.run_search(" " + "紅" * 200 + " ")
        self.assertEqual(self.embedder.text_calls, 2)
        with self.assertRaises(QueryError) as ctx:
            self.run_search("紅" * 201)
        self.assertEqual(str(ctx.exception), "搜尋文字不可超過 200 字")
        self.assertEqual(self.embedder.text_calls, 2)

    def test_invalid_query_rejected_even_while_loading(self):
        with self.assertRaises(QueryError):
            self.run_search("", embedder=None)

    def test_credits_attached(self):
        class C:
            def lookup(self, sha):
                return {"author": f"by-{sha}", "license": "CC BY 2.0"}

        out = search("紅", self.embedder, self.index, C(), 0.3)
        self.assertEqual(out["results"][0]["author"], "by-sha1")
        self.assertEqual(out["results"][0]["license"], "CC BY 2.0")


if __name__ == "__main__":
    unittest.main()
