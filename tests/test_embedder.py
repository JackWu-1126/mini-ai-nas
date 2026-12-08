import sys
import threading
import types
import unittest

import numpy as np
from PIL import Image

from nas.embedder import ClipEmbedder, FakeEmbedder, choose_device, features_to_numpy


def solid(color, size=(8, 8)):
    return Image.new("RGB", size, color)


class ChooseDeviceTest(unittest.TestCase):
    def test_matrix(self):
        self.assertEqual(choose_device("auto", True), "cuda")
        self.assertEqual(choose_device("auto", False), "cpu")
        self.assertEqual(choose_device("cpu", True), "cpu")
        self.assertEqual(choose_device("cpu", False), "cpu")
        self.assertEqual(choose_device("cuda", True), "cuda")
        self.assertEqual(choose_device("cuda", False), "cuda")  # forced; load falls back to CPU

    def test_unknown_setting_raises(self):
        with self.assertRaises(ValueError):
            choose_device("tpu", True)


class FeaturesToNumpyTest(unittest.TestCase):
    def test_pooling_output_object_uses_pooler_output(self):
        out = types.SimpleNamespace(pooler_output=np.array([[3.0, 4.0]]), last_hidden_state=np.zeros((1, 5, 2)))
        np.testing.assert_allclose(features_to_numpy(out), [[0.6, 0.8]], atol=1e-6)

    def test_plain_tensor_like_is_used_directly(self):
        np.testing.assert_allclose(features_to_numpy(np.array([[0.0, 2.0]])), [[0.0, 1.0]], atol=1e-6)

    def test_detach_chain_is_applied(self):
        class T:
            def detach(self): return self
            def cpu(self): return self
            def float(self): return self
            def numpy(self): return np.array([[6.0, 8.0]])
        np.testing.assert_allclose(features_to_numpy(types.SimpleNamespace(pooler_output=T())), [[0.6, 0.8]], atol=1e-6)

    def test_output_is_float32_unit_length(self):
        out = features_to_numpy(types.SimpleNamespace(pooler_output=np.random.rand(4, 512)))
        self.assertEqual(out.dtype, np.float32)
        np.testing.assert_allclose(np.linalg.norm(out, axis=1), 1.0, atol=1e-5)


class FakeEmbedderTest(unittest.TestCase):
    def test_image_vectors_are_normalized_mean_rgb(self):
        vecs = FakeEmbedder().embed_images([solid((255, 0, 0)), solid((0, 0, 200)), solid((0, 0, 0))])
        self.assertEqual(vecs.shape, (3, 3))
        np.testing.assert_allclose(vecs[0], [1, 0, 0], atol=1e-6)
        np.testing.assert_allclose(vecs[1], [0, 0, 1], atol=1e-6)
        np.testing.assert_allclose(np.linalg.norm(vecs, axis=1), 1.0, atol=1e-5)

    def test_text_lookup_and_default(self):
        e = FakeEmbedder()
        np.testing.assert_allclose(e.embed_text("一張紅色的圖"), [1, 0, 0])
        np.testing.assert_allclose(e.embed_text("綠"), [0, 1, 0])
        np.testing.assert_allclose(e.embed_text("藍天"), [0, 0, 1])
        self.assertAlmostEqual(float(np.linalg.norm(e.embed_text("飛機"))), 1.0, places=5)
        self.assertEqual(e.embed_text("飛機").shape, (3,))

    def test_permute_applies_to_image_and_text_and_changes_vectors(self):
        a, b = FakeEmbedder("fake-a"), FakeEmbedder("fake-b", permute=(1, 2, 0))
        red = solid((255, 0, 0))
        self.assertFalse(np.allclose(a.embed_images([red])[0], b.embed_images([red])[0]))
        self.assertAlmostEqual(float(b.embed_images([red])[0] @ b.embed_text("紅")), 1.0, places=5)
        self.assertEqual((a.model_id, b.model_id), ("fake-a", "fake-b"))

    def test_counts_images(self):
        e = FakeEmbedder()
        e.embed_images([solid((1, 2, 3))] * 2)
        e.embed_images([solid((1, 2, 3))])
        self.assertEqual(e.images_embedded, 3)

    def test_model_calls_never_overlap_across_threads(self):
        e = FakeEmbedder(delay=0.02)
        threads = [threading.Thread(target=e.embed_text, args=("紅",)) for _ in range(4)]
        threads += [threading.Thread(target=e.embed_images, args=([solid((9, 9, 9))],)) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(e.max_concurrent, 1)

    def test_fake_embedder_does_not_import_torch(self):
        self.assertNotIn("torch", sys.modules)
        self.assertNotIn("transformers", sys.modules)


class ClipEmbedderTest(unittest.TestCase):
    def test_construct_is_lazy_and_has_model_id(self):
        e = ClipEmbedder("/nonexistent")
        self.assertEqual(e.dim, 512)
        self.assertTrue(e.model_id.startswith("OFA-Sys/chinese-clip-vit-base-patch16@36e679e6"))
        self.assertNotIn("torch", sys.modules)


if __name__ == "__main__":
    unittest.main()
