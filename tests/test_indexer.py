import logging
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from nas.config import Settings
from nas.embedder import FakeEmbedder
from nas.imaging import thumb_path
from nas.indexer import Indexer
from nas.store import Store

RED, GREEN, BLUE = (255, 0, 0), (0, 255, 0), (0, 0, 255)


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def make_image(path: Path, color, size=(8, 8), fmt=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format=fmt)


class IndexerCase(unittest.TestCase):
    ENV: dict = {}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(setattr, Image, "MAX_IMAGE_PIXELS", Image.MAX_IMAGE_PIXELS)
        self.root = Path(self.tmp.name)
        self.photos = self.root / "photos"
        self.photos.mkdir()
        self.env = {"NAS_PHOTO_DIR": str(self.photos), "NAS_DATA_DIR": str(self.root / "data"), **self.ENV}
        self.settings = Settings.from_env(self.env, home=self.root)
        self.clock = Clock()
        self.wall = Clock(1_700_000_000.0)
        self.embedder = FakeEmbedder()
        self.store = None
        self.indexer = self.new_indexer()

    def new_indexer(self, embedder=None, batch_size=None, model_id=None, provider=None):
        if self.store is not None:
            self.store.close()
        embedder = embedder or self.embedder
        self.embedder = embedder
        self.store = Store.open(self.settings.db_path, model_id or embedder.model_id)
        self.addCleanup(self.store.close)
        return Indexer(
            self.settings, self.store, provider or (lambda: embedder),
            clock=self.clock, wall_clock=self.wall, batch_size=batch_size,
        )

    def poll(self, n=1, step=1.0):
        for _ in range(n):
            self.indexer.poll_once()
            self.clock.t += step

    def settle(self):
        """Two scans one second apart: enough for any new file to count as stable."""
        self.poll(2)

    def paths(self):
        return [p["path"] for p in self.store.list_photos()]

    def top(self, text, k=20):
        return [h.path for h in self.indexer.index.query(self.embedder.embed_text(text), k)]


class ReconcileTest(IndexerCase):
    def test_new_image_becomes_searchable_after_two_scans(self):  # AC-1
        make_image(self.photos / "green.png", GREEN)
        make_image(self.photos / "red.png", RED)
        self.poll()
        self.assertEqual(self.indexer.status()["indexed"], 0)
        self.assertEqual(self.indexer.status()["pending"], 2)
        self.poll()
        self.assertEqual(self.paths(), ["green.png", "red.png"])
        self.assertEqual(self.indexer.status(), {"indexed": 2, "pending": 0, "embedded_since_start": 2})
        self.assertEqual(self.top("綠色")[0], "green.png")
        self.assertEqual(self.top("紅色")[0], "red.png")
        self.assertTrue(thumb_path(self.settings.thumbs_dir, self.store.list_photos()[0]["sha256"]).exists())

    def test_file_needs_one_second_of_stability(self):
        make_image(self.photos / "a.png", RED)
        self.poll(2, step=0.4)  # two scans but only 0.4 s apart
        self.assertEqual(self.paths(), [])
        self.clock.t += 0.3
        self.poll(1)
        self.assertEqual(self.paths(), ["a.png"])

    def test_file_still_changing_is_not_indexed_until_it_stops(self):
        make_image(self.photos / "a.png", RED, size=(8, 8))
        self.poll()
        make_image(self.photos / "a.png", RED, size=(40, 40))  # changed between scans (copy in progress)
        self.poll()
        self.assertEqual(self.paths(), [])
        self.poll()
        self.assertEqual(self.paths(), ["a.png"])

    def test_realtime_thread_indexes_within_10_seconds(self):  # AC-1 (real clock)
        self.settings = Settings.from_env({**self.env, "NAS_POLL_SECONDS": "0.2"}, home=self.root)
        indexer = Indexer(self.settings, self.store, lambda: self.embedder)
        stop = threading.Event()
        t = threading.Thread(target=indexer.run_forever, args=(stop,))
        t.start()
        try:
            make_image(self.photos / "new.png", BLUE)
            start = time.monotonic()
            while time.monotonic() - start < 10 and indexer.status()["indexed"] < 1:
                time.sleep(0.05)
            self.assertEqual(indexer.status()["indexed"], 1)
            os.remove(self.photos / "new.png")
            start = time.monotonic()
            while time.monotonic() - start < 10 and indexer.status()["indexed"] > 0:
                time.sleep(0.05)
            self.assertEqual(indexer.status()["indexed"], 0)
        finally:
            stop.set()
            t.join(5)
        self.assertFalse(t.is_alive())

    def test_deleted_file_disappears(self):  # AC-2
        make_image(self.photos / "red.png", RED)
        make_image(self.photos / "green.png", GREEN)
        self.settle()
        os.remove(self.photos / "red.png")
        self.poll()  # deletions need no stability wait
        self.assertEqual(self.paths(), ["green.png"])
        self.assertEqual(self.indexer.status()["indexed"], 1)
        self.assertEqual(self.top("紅"), ["green.png"])

    def test_startup_reconcile_after_offline_changes(self):  # AC-6
        for name, color in (("a.png", RED), ("b.png", GREEN), ("c.png", BLUE)):
            make_image(self.photos / name, color)
        self.settle()
        before = {p["path"]: p["sha256"] for p in self.store.list_photos()}
        self.store.close()
        make_image(self.photos / "d.png", (200, 200, 0))
        make_image(self.photos / "e.png", (0, 200, 200))
        os.remove(self.photos / "a.png")
        os.rename(self.photos / "b.png", self.photos / "b2.png")
        embedder = FakeEmbedder()
        self.indexer = self.new_indexer(embedder=embedder)
        self.settle()
        self.assertEqual(self.paths(), ["b2.png", "c.png", "d.png", "e.png"])
        self.assertEqual(self.indexer.embedded_since_start, 2)
        self.assertEqual(embedder.images_embedded, 2)  # rename reused the vector
        now = {p["path"]: p["sha256"] for p in self.store.list_photos()}
        self.assertEqual(now["b2.png"], before["b.png"])
        self.assertEqual(self.indexer.status()["indexed"], 4)

    def test_rename_and_copy_reuse_vector_without_recompute(self):
        make_image(self.photos / "a.png", RED)
        self.settle()
        os.rename(self.photos / "a.png", self.photos / "moved.png")
        shutil.copy(self.photos / "moved.png", self.photos / "copy.png")
        self.settle()
        self.assertEqual(self.paths(), ["copy.png", "moved.png"])
        self.assertEqual(self.embedder.images_embedded, 1)
        self.assertEqual(self.indexer.embedded_since_start, 1)
        self.assertEqual(len(self.indexer.index), 2)

    def test_touch_without_content_change_is_not_recomputed(self):
        make_image(self.photos / "a.png", RED)
        self.settle()
        os.utime(self.photos / "a.png", (1, 1))
        self.settle()
        self.assertEqual(self.embedder.images_embedded, 1)
        self.assertEqual(self.paths(), ["a.png"])

    def test_subfolders_use_posix_relpath(self):
        make_image(self.photos / "trip" / "day1" / "a.png", RED)
        self.settle()
        self.assertEqual(self.paths(), ["trip/day1/a.png"])

    def test_embedder_not_ready_waits_but_reuse_still_works(self):
        ready = {"e": None}
        self.indexer = self.new_indexer(provider=lambda: ready["e"])
        make_image(self.photos / "a.png", RED)
        self.settle()
        self.assertEqual((self.paths(), self.indexer.status()["pending"]), ([], 1))
        ready["e"] = self.embedder
        self.poll()
        self.assertEqual((self.paths(), self.indexer.status()["pending"]), (["a.png"], 0))
        ready["e"] = None  # model gone again: renames still need no model
        os.rename(self.photos / "a.png", self.photos / "b.png")
        self.settle()
        self.assertEqual(self.paths(), ["b.png"])
        self.assertEqual(self.embedder.images_embedded, 1)


class ContentChangeTest(IndexerCase):
    def test_same_path_new_content_updates_vector(self):  # AC-18
        make_image(self.photos / "x.png", RED)
        self.settle()
        photo_id = self.store.list_photos()[0]["id"]
        old_sha = self.store.list_photos()[0]["sha256"]
        make_image(self.photos / "x.png", BLUE, size=(40, 40))
        self.settle()
        photo = self.store.list_photos()[0]
        self.assertEqual(photo["id"], photo_id)
        self.assertNotEqual(photo["sha256"], old_sha)
        self.assertEqual(self.top("藍")[0], "x.png")
        self.assertAlmostEqual(self.indexer.index.query(self.embedder.embed_text("藍"))[0].score, 1.0, places=4)
        self.assertEqual(self.indexer.embedded_since_start, 2)
        self.assertEqual(len(self.indexer.index), 1)

    def test_content_change_orphans_old_blob_then_reaps_it(self):
        make_image(self.photos / "x.png", RED)
        self.settle()
        old_sha = self.store.list_photos()[0]["sha256"]
        old_thumb = thumb_path(self.settings.thumbs_dir, old_sha)
        self.assertTrue(old_thumb.exists())
        make_image(self.photos / "x.png", BLUE, size=(40, 40))
        self.settle()
        new_sha = self.store.list_photos()[0]["sha256"]
        self.assertEqual(self.store.get_blob(old_sha)["orphaned_at"], self.wall.t)
        self.assertIsNone(self.store.get_blob(new_sha)["orphaned_at"])
        self.assertTrue(old_thumb.exists())
        self.wall.t += 121
        self.poll()
        self.assertIsNone(self.store.get_blob(old_sha))
        self.assertFalse(old_thumb.exists())
        self.assertIsNotNone(self.store.get_blob(new_sha))
        self.assertTrue(thumb_path(self.settings.thumbs_dir, new_sha).exists())

    def test_old_blob_still_used_by_another_path_is_not_orphaned(self):
        make_image(self.photos / "x.png", RED)
        shutil.copy(self.photos / "x.png", self.photos / "y.png")
        self.settle()
        old_sha = self.store.list_photos()[0]["sha256"]
        make_image(self.photos / "x.png", BLUE, size=(40, 40))
        self.settle()
        self.assertIsNone(self.store.get_blob(old_sha)["orphaned_at"])
        self.wall.t += 500
        self.poll()
        self.assertIsNotNone(self.store.get_blob(old_sha))


class OrphanTest(IndexerCase):
    def test_orphaned_at_uses_wall_clock_and_survives_restart(self):
        make_image(self.photos / "a.png", RED)
        self.settle()
        sha = self.store.list_photos()[0]["sha256"]
        os.remove(self.photos / "a.png")
        self.poll()
        self.assertEqual(self.store.get_blob(sha)["orphaned_at"], 1_700_000_000.0)
        thumb = thumb_path(self.settings.thumbs_dir, sha)
        self.assertTrue(thumb.exists())
        self.store.close()

        self.clock = Clock(5.0)  # monotonic clock restarts from zero after a reboot
        self.wall.t += 60
        self.indexer = self.new_indexer()
        self.poll()
        self.assertIsNotNone(self.store.get_blob(sha))
        self.wall.t += 61  # 121 s after orphaning
        self.poll()
        self.assertIsNone(self.store.get_blob(sha))
        self.assertFalse(thumb.exists())

    def test_move_within_grace_reuses_blob(self):
        make_image(self.photos / "a.png", RED)
        self.settle()
        os.rename(self.photos / "a.png", self.photos / "b.png")
        self.poll()  # old path gone, new path not yet stable
        self.assertEqual(self.paths(), [])
        self.poll()
        self.assertEqual(self.paths(), ["b.png"])
        self.assertEqual(self.embedder.images_embedded, 1)
        self.assertIsNone(self.store.get_blob(self.store.list_photos()[0]["sha256"])["orphaned_at"])

    def test_orphans_not_reaped_while_work_is_queued(self):
        make_image(self.photos / "a.png", RED)
        self.settle()
        sha = self.store.list_photos()[0]["sha256"]
        os.remove(self.photos / "a.png")
        self.poll()
        self.wall.t += 1000
        make_image(self.photos / "b.png", BLUE)  # queue not empty: candidate waiting for stability
        self.poll()
        self.assertIsNotNone(self.store.get_blob(sha))
        self.settle()
        self.assertIsNone(self.store.get_blob(sha))


class BatchTest(IndexerCase):
    def test_searchable_after_first_batch(self):
        self.indexer = self.new_indexer(batch_size=4)
        for i in range(10):
            make_image(self.photos / f"p{i:02d}.png", (i * 20, 100, 255 - i * 20))
        self.poll()  # first sighting
        self.poll()  # first batch
        self.assertEqual(len(self.indexer.index), 4)
        self.assertEqual(self.indexer.status()["indexed"], 4)
        self.assertEqual(self.indexer.status()["pending"], 6)
        self.assertEqual(len(self.top("紅")), 4)
        os.remove(self.photos / "p00.png")
        os.rename(self.photos / "p01.png", self.photos / "q01.png")
        self.poll()  # reflects delete/rename without waiting for all 10
        self.assertNotIn("p00.png", self.paths())
        self.assertNotIn("p01.png", self.paths())
        self.assertNotIn("q01.png", self.paths())  # new path still has to be seen twice
        self.assertNotIn("p00.png", [h.path for h in self.indexer.index.query(self.embedder.embed_text("紅"))])
        self.poll(3)
        self.assertEqual(self.indexer.status()["pending"], 0)
        self.assertEqual(self.indexer.status()["indexed"], 9)
        self.assertIn("q01.png", self.paths())
        self.assertEqual(len(self.paths()), 9)

    def test_default_batch_size_follows_device(self):
        for dev, n in (("cpu", 4), ("cuda", 16)):
            with self.subTest(dev=dev):
                for f in self.photos.iterdir():
                    f.unlink()
                shutil.rmtree(self.settings.data_dir, ignore_errors=True)
                self.indexer = self.new_indexer(embedder=FakeEmbedder(device=dev))
                for i in range(20):
                    make_image(self.photos / f"p{i:02d}.png", (i * 10, 5, 5))
                self.poll(2)
                self.assertEqual(self.indexer.status()["indexed"], n)

    def test_run_forever_does_not_sleep_while_batches_remain(self):
        self.indexer = self.new_indexer(batch_size=1)
        for i, c in enumerate((RED, GREEN, BLUE)):
            make_image(self.photos / f"{i}.png", c)
        waits = []
        clock = self.clock

        class Stop:
            def is_set(self_):
                return len(waits) >= 4

            def wait(self_, timeout):
                waits.append(timeout)
                clock.t += 1.0

        self.indexer.run_forever(Stop())
        p = self.settings.poll_seconds
        self.assertEqual(waits, [p, 0, 0, p])
        self.assertEqual(self.indexer.status()["indexed"], 3)

    def test_duplicate_content_in_one_batch(self):
        make_image(self.photos / "a.png", RED)
        shutil.copy(self.photos / "a.png", self.photos / "b.png")
        self.poll()
        with self.assertNoLogs("nas.indexer", logging.WARNING):
            self.poll()
        self.assertEqual(self.paths(), ["a.png", "b.png"])
        self.assertEqual(self.embedder.images_embedded, 1)
        self.assertEqual(self.indexer.embedded_since_start, 1)
        self.assertEqual(len(self.indexer.index), 2)
        os.utime(self.photos / "b.png", (5, 5))  # same content, new mtime: must not be treated as a bad file
        with self.assertNoLogs("nas.indexer", logging.WARNING):
            self.settle()
        self.assertEqual(self.paths(), ["a.png", "b.png"])
        self.assertEqual(self.embedder.images_embedded, 1)

    def test_duplicates_beyond_batch_limit_still_one_vector(self):
        self.indexer = self.new_indexer(batch_size=1)
        make_image(self.photos / "a.png", RED)
        shutil.copy(self.photos / "a.png", self.photos / "b.png")
        make_image(self.photos / "c.png", BLUE)
        self.poll(4)
        self.assertEqual(self.paths(), ["a.png", "b.png", "c.png"])
        self.assertEqual(self.embedder.images_embedded, 2)
        self.assertEqual(self.indexer.embedded_since_start, 2)


class BadFileTest(IndexerCase):
    def test_bad_files_are_skipped_with_one_log_line_each(self):  # AC-3
        make_image(self.photos / "good.png", GREEN)
        (self.photos / "notes.txt").write_text("hello")
        (self.photos / "fake.jpg").write_text("this is text, not a jpeg")
        make_image(self.photos / "anim.gif", RED, fmt="GIF")
        import io
        buf = io.BytesIO()
        Image.effect_noise((200, 200), 80).convert("RGB").save(buf, format="JPEG")
        (self.photos / "cut.jpg").write_bytes(buf.getvalue()[: len(buf.getvalue()) // 2])
        with self.assertLogs("nas.indexer", logging.INFO) as cm:
            self.settle()
        self.assertEqual(self.paths(), ["good.png"])
        text = "\n".join(cm.output)
        for name in ("notes.txt", "fake.jpg", "anim.gif", "cut.jpg"):
            self.assertEqual(sum(name in line for line in cm.output), 1, f"{name}:\n{text}")
        self.assertIn("不支援的格式", [l for l in cm.output if "notes.txt" in l][0])
        with self.assertNoLogs("nas.indexer", logging.INFO):
            self.poll(3)  # same bad files again: silent
        self.assertEqual(self.paths(), ["good.png"])
        self.assertEqual(self.indexer.status()["pending"], 0)

    def test_bad_file_is_retried_after_it_changes(self):
        (self.photos / "later.jpg").write_text("not yet")
        with self.assertLogs("nas.indexer", logging.WARNING):
            self.settle()
        make_image(self.photos / "later.jpg", RED, fmt="JPEG")
        self.settle()
        self.assertEqual(self.paths(), ["later.jpg"])

    def test_total_embedder_outage_blames_no_file_and_keeps_queue(self):
        class Boom(FakeEmbedder):
            def embed_images(self, images):
                raise MemoryError()

        self.indexer = self.new_indexer(embedder=Boom())
        make_image(self.photos / "a.png", RED)
        self.poll(1)
        with self.assertLogs("nas.indexer", logging.WARNING):
            self.poll(30)
        self.assertEqual((self.paths(), self.indexer.status()["pending"]), ([], 1))
        self.assertNotIn("a.png", self.indexer._skipped)

    def test_outage_then_recovery_indexes_everything(self):
        class Flip(FakeEmbedder):
            down = True

            def embed_images(self, images):
                if self.down:
                    raise MemoryError()
                return super().embed_images(images)

        flip = Flip()
        self.indexer = self.new_indexer(embedder=flip)
        for i in range(6):
            make_image(self.photos / f"{i}.png", (i * 40, 10, 10))
        with self.assertLogs("nas.indexer", logging.WARNING):
            self.poll(6)
        self.assertEqual((self.paths(), self.indexer.status()["pending"]), ([], 6))
        flip.down = False
        self.poll(15)
        self.assertEqual(len(self.paths()), 6)
        self.assertEqual(self.indexer.status(), {"indexed": 6, "pending": 0, "embedded_since_start": 6})
        self.assertEqual(self.indexer._embed_failures, 0)
        self.assertEqual(self.indexer._outage_level, 0)

    def test_outage_keeps_already_indexed_paths(self):
        class Flip(FakeEmbedder):
            down = False

            def embed_images(self, images):
                if self.down:
                    raise MemoryError()
                return super().embed_images(images)

        flip = Flip()
        self.indexer = self.new_indexer(embedder=flip)
        make_image(self.photos / "a.png", RED)
        make_image(self.photos / "b.png", GREEN)
        self.settle()
        flip.down = True
        make_image(self.photos / "a.png", BLUE, size=(40, 40))  # overwritten with valid new content
        make_image(self.photos / "c.png", RED, size=(30, 30))
        with self.assertLogs("nas.indexer", logging.WARNING):
            self.poll(12)
        self.assertEqual(self.paths(), ["a.png", "b.png"])
        self.assertEqual(len(self.indexer.index), 2)
        self.assertEqual(self.top("綠")[0], "b.png")
        flip.down = False
        self.poll(70)
        self.assertEqual(self.paths(), ["a.png", "b.png", "c.png"])

    def test_outage_backoff_interval_is_honored(self):
        times = []
        clock = self.clock

        class Down(FakeEmbedder):
            def embed_images(self, images):
                if not times or times[-1] != clock.t:
                    times.append(clock.t)
                raise MemoryError()

        self.indexer = self.new_indexer(embedder=Down())
        make_image(self.photos / "a.png", RED)
        with self.assertLogs("nas.indexer", logging.WARNING):
            self.poll(300)
        gaps = [b - a for a, b in zip(times, times[1:])]
        self.assertEqual(gaps[:2], [1, 1])  # first two batch failures retry on the next round
        self.assertEqual(gaps[2:7], [5, 10, 30, 60, 60])  # then 5, 10, 30, capped at 60

    def test_failure_counter_resets_after_successful_batch_and_after_per_file_success(self):
        class Flaky(FakeEmbedder):
            fails = 2

            def embed_images(self, images):
                if self.fails > 0:
                    self.fails -= 1
                    raise RuntimeError("transient")
                return super().embed_images(images)

        flaky = Flaky()
        self.indexer = self.new_indexer(embedder=flaky)
        make_image(self.photos / "a.png", RED)
        with self.assertLogs("nas.indexer", logging.WARNING):
            self.poll(4)
        self.assertEqual(self.paths(), ["a.png"])
        self.assertEqual(self.indexer._embed_failures, 0)  # batch success reset it

        class Poison(FakeEmbedder):
            def embed_images(self, images):
                if any(img.getpixel((0, 0)) == BLUE for img in images):
                    raise RuntimeError("bad image")
                return super().embed_images(images)

        self.indexer = self.new_indexer(embedder=Poison())
        self.indexer._embed_failures = 0
        make_image(self.photos / "b.png", GREEN)
        make_image(self.photos / "z_poison.png", BLUE)
        with self.assertLogs("nas.indexer", logging.WARNING):
            self.poll(6)
        self.assertIn("b.png", self.paths())
        self.assertEqual(self.indexer._embed_failures, 0)  # per-file success reset it

    def test_retry_after_batch_failure_does_not_spin(self):
        class Boom(FakeEmbedder):
            def embed_images(self, images):
                raise RuntimeError("x")

        self.indexer = self.new_indexer(embedder=Boom(), batch_size=1)
        for i, c in enumerate((RED, GREEN, BLUE)):
            make_image(self.photos / f"{i}.png", c)
        waits = []
        clock = self.clock

        class Stop:
            def is_set(self_):
                return len(waits) >= 4

            def wait(self_, timeout):
                waits.append(timeout)
                clock.t += 1.0

        with self.assertLogs("nas.indexer", logging.WARNING):
            self.indexer.run_forever(Stop())
        self.assertNotIn(0, waits)  # 3 files, batch of 1: backlog exists but failing retries must wait

    def test_dropped_path_that_is_fixed_is_not_dropped_again(self):
        make_image(self.photos / "a.png", RED)
        self.settle()
        (self.photos / "a.png").write_bytes(b"junk" * 10)
        with self.assertLogs("nas.indexer", logging.WARNING):
            self.settle()
        self.assertEqual(self.paths(), [])
        make_image(self.photos / "a.png", GREEN, size=(40, 40))
        self.settle()
        self.assertEqual(self.paths(), ["a.png"])
        self.poll(4)
        self.assertEqual(self.paths(), ["a.png"])
        self.assertEqual(len(self.indexer.index), 1)

    def test_transient_batch_failure_is_retried_and_everything_gets_indexed(self):
        class Flaky(FakeEmbedder):
            fails = 1

            def embed_images(self, images):
                if self.fails > 0:
                    self.fails -= 1
                    raise RuntimeError("transient")
                return super().embed_images(images)

        flaky = Flaky()
        self.indexer = self.new_indexer(embedder=flaky)
        for name, c in (("a.png", RED), ("b.png", GREEN), ("c.png", BLUE)):
            make_image(self.photos / name, c)
        with self.assertLogs("nas.indexer", logging.WARNING):
            self.poll(4)
        self.assertEqual(self.paths(), ["a.png", "b.png", "c.png"])

    def test_one_poison_file_does_not_drag_down_the_rest_of_its_batch(self):
        class Poison(FakeEmbedder):
            def embed_images(self, images):
                if any(img.getpixel((0, 0)) == BLUE for img in images):
                    raise RuntimeError("bad image")
                return super().embed_images(images)

        self.indexer = self.new_indexer(embedder=Poison())
        for name, c in (("a.png", RED), ("b_poison.png", BLUE), ("c.png", GREEN)):
            make_image(self.photos / name, c)
        with self.assertLogs("nas.indexer", logging.WARNING) as cm:
            self.poll(6)
        self.assertEqual(self.paths(), ["a.png", "c.png"])
        self.assertEqual(sum("b_poison.png" in l for l in cm.output), 1)
        self.assertEqual(self.indexer.status()["pending"], 0)

    def test_indexed_path_overwritten_with_non_image_leaves_index(self):
        make_image(self.photos / "a.png", RED)
        make_image(self.photos / "b.png", GREEN)
        self.settle()
        sha = self.store.get_photo(self.store.list_photos()[0]["id"])["sha256"]
        (self.photos / "a.png").write_bytes(b"not an image at all" * 5)
        with self.assertLogs("nas.indexer", logging.WARNING) as cm:
            self.settle()
        self.assertEqual(sum("a.png" in l for l in cm.output), 1)
        self.assertEqual(self.paths(), ["b.png"])
        self.assertEqual(self.indexer.status()["indexed"], 1)
        self.assertNotIn("a.png", self.top("紅"))
        self.assertEqual(self.store.get_blob(sha)["orphaned_at"], self.wall.t)
        self.assertEqual((self.photos / "a.png").read_bytes(), b"not an image at all" * 5)  # file untouched
        with self.assertNoLogs("nas.indexer", logging.WARNING):
            self.poll(2)

    def test_indexed_path_overwritten_with_oversize_file_leaves_index(self):
        self.settings = Settings.from_env({**self.env, "NAS_MAX_FILE_MB": "1"}, home=self.root)
        self.indexer = self.new_indexer()
        make_image(self.photos / "a.png", RED)
        self.settle()
        self.assertEqual(self.paths(), ["a.png"])
        make_image(self.photos / "a.png", RED, size=(40, 40))
        with open(self.photos / "a.png", "ab") as f:
            f.write(b"\0" * (1024 * 1024 + 10))
        with self.assertLogs("nas.indexer", logging.WARNING):
            self.settle()
        self.assertEqual((self.paths(), self.indexer.status()["indexed"]), ([], 0))
        self.assertTrue((self.photos / "a.png").exists())

    def test_indexed_path_overwritten_with_oversize_pixels_leaves_index(self):
        self.settings = Settings.from_env({**self.env, "NAS_MAX_PIXELS": "10000"}, home=self.root)
        self.indexer = self.new_indexer()
        make_image(self.photos / "a.png", RED, size=(50, 50))
        self.settle()
        make_image(self.photos / "a.png", RED, size=(120, 100))
        with self.assertLogs("nas.indexer", logging.WARNING):
            self.settle()
        self.assertEqual(self.paths(), [])

    def test_candidate_deleted_before_it_stabilizes(self):
        make_image(self.photos / "a.png", RED)
        self.poll()
        self.assertEqual(self.indexer.status()["pending"], 1)
        os.remove(self.photos / "a.png")
        self.poll(2)
        self.assertEqual((self.indexer.status()["pending"], self.paths()), (0, []))

    def test_restart_without_changes_loads_memory_index_on_first_poll(self):
        make_image(self.photos / "a.png", RED)
        make_image(self.photos / "b.png", GREEN)
        self.settle()
        self.indexer = self.new_indexer()
        self.assertEqual(len(self.indexer.index), 0)
        self.indexer.poll_once()  # nothing changed on disk
        self.assertEqual(len(self.indexer.index), 2)
        self.assertEqual(self.top("紅")[0], "a.png")
        self.assertEqual(self.indexer.embedded_since_start, 0)

    def test_bad_file_does_not_block_others(self):
        (self.photos / "a_bad.png").write_text("junk")
        make_image(self.photos / "b_ok.png", RED)
        with self.assertLogs("nas.indexer", logging.WARNING):
            self.settle()
        self.assertEqual(self.paths(), ["b_ok.png"])


class LimitsTest(IndexerCase):
    ENV = {"NAS_MAX_PIXELS": "10000", "NAS_MAX_FILE_MB": "1"}

    def test_oversized_pixels_skipped_without_decoding(self):  # AC-23
        make_image(self.photos / "big.png", RED, size=(120, 100))
        make_image(self.photos / "ok.png", GREEN, size=(50, 50))
        from PIL.PngImagePlugin import PngImageFile
        real_load = PngImageFile.load
        loaded_sizes = []

        def spy(self_img):
            loaded_sizes.append(self_img.size)
            return real_load(self_img)

        with mock.patch("PIL.PngImagePlugin.PngImageFile.load", spy), \
                self.assertLogs("nas.indexer", logging.WARNING) as cm:
            self.settle()
        self.assertEqual(self.paths(), ["ok.png"])
        self.assertIn((50, 50), loaded_sizes)
        self.assertNotIn((120, 100), loaded_sizes)
        self.assertEqual(sum("big.png" in l and "像素" in l for l in cm.output), 1)

    def test_oversized_file_skipped_before_hashing(self):  # AC-23
        big = self.photos / "big.png"
        make_image(big, RED, size=(40, 40))
        with open(big, "ab") as f:
            f.write(b"\0" * (1024 * 1024 + 10))
        make_image(self.photos / "ok.png", GREEN)
        with mock.patch("nas.indexer.sha256_file", wraps=__import__("nas.indexer").indexer.sha256_file) as h, \
                self.assertLogs("nas.indexer", logging.WARNING) as cm:
            self.settle()
        self.assertEqual(self.paths(), ["ok.png"])
        self.assertEqual([c.args[0].endswith("ok.png") for c in h.call_args_list], [True])
        self.assertEqual(sum("big.png" in l and "MB" in l for l in cm.output), 1)


class FolderTest(IndexerCase):
    def test_missing_photo_dir_is_created(self):
        missing = self.root / "new" / "photos"
        self.settings = Settings.from_env({**self.env, "NAS_PHOTO_DIR": str(missing)}, home=self.root)
        with self.assertLogs("nas.indexer", logging.INFO) as cm:
            indexer = Indexer(self.settings, self.store, lambda: self.embedder)
        self.assertTrue(missing.is_dir())
        self.assertEqual(len(cm.output), 1)
        with self.assertNoLogs("nas.indexer", logging.INFO):
            Indexer(self.settings, self.store, lambda: self.embedder)  # exists now: no message
        indexer.poll_once()

    def test_first_poll_with_missing_folder_still_loads_memory_index(self):
        make_image(self.photos / "a.png", RED)
        make_image(self.photos / "b.png", GREEN)
        self.settle()
        self.indexer = self.new_indexer()
        os.rename(self.photos, self.root / "away")
        with self.assertLogs("nas.indexer", logging.WARNING):
            self.indexer.poll_once()
        self.assertEqual(self.indexer.status()["indexed"], 2)
        self.assertEqual(self.top("紅")[0], "a.png")

    def test_folder_vanishing_keeps_index_and_warns_once(self):
        make_image(self.photos / "a.png", RED)
        self.settle()
        moved = self.root / "moved"
        os.rename(self.photos, moved)
        with self.assertLogs("nas.indexer", logging.WARNING) as cm:
            self.poll(3)
        self.assertEqual(len(cm.output), 1)
        self.assertEqual(self.paths(), ["a.png"])
        self.assertEqual(len(self.indexer.index), 1)
        self.assertFalse(self.photos.exists())  # not re-created
        os.rename(moved, self.photos)
        self.poll()
        self.assertEqual(self.paths(), ["a.png"])
        os.rename(self.photos, moved)
        with self.assertLogs("nas.indexer", logging.WARNING) as cm:  # warns again for a new outage
            self.poll()
        self.assertEqual(len(cm.output), 1)


class FilterTest(IndexerCase):
    def test_hidden_and_symlinks_are_ignored(self):
        outside = self.root / "outside"
        make_image(outside / "o.png", RED)
        make_image(self.photos / "real.png", GREEN)
        make_image(self.photos / ".hidden.png", RED)
        make_image(self.photos / ".thumbs" / "x.png", RED)
        try:
            os.symlink(self.photos / "real.png", self.photos / "link_in.png")
            os.symlink(outside / "o.png", self.photos / "link_out.png")
            os.symlink(outside, self.photos / "linkdir")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not supported here")
        self.settle()
        self.assertEqual(self.paths(), ["real.png"])

    def test_zone_identifier_files_are_quiet(self):
        make_image(self.photos / "a.png", RED)
        (self.photos / "a.png:Zone.Identifier").write_text("[ZoneTransfer]\nZoneId=3")
        with self.assertNoLogs("nas.indexer", logging.INFO):
            self.settle()
        self.assertEqual(self.paths(), ["a.png"])

    def test_extension_is_case_insensitive(self):
        make_image(self.photos / "A.PNG", RED)
        self.settle()
        self.assertEqual(self.paths(), ["A.PNG"])


class ModelChangeTest(IndexerCase):
    def test_model_id_change_rebuilds(self):
        a = FakeEmbedder("fake-a")
        self.indexer = self.new_indexer(embedder=a)
        for name, c in (("r.png", RED), ("g.png", GREEN), ("b.png", BLUE)):
            make_image(self.photos / name, c)
        self.settle()
        self.assertEqual(a.images_embedded, 3)
        self.store.close()

        b = FakeEmbedder("fake-b", permute=(1, 2, 0))
        with self.assertLogs("nas.store", logging.INFO):
            self.indexer = self.new_indexer(embedder=b)
        self.settle()
        self.assertEqual(self.paths(), ["b.png", "g.png", "r.png"])
        self.assertEqual(self.indexer.embedded_since_start, 3)
        self.assertEqual(b.images_embedded, 3)
        self.assertEqual(len(self.indexer.index), 3)
        self.assertEqual(self.top("紅")[0], "r.png")
        self.assertEqual(self.top("綠")[0], "g.png")

    def test_thumbnails_survive_model_change(self):
        self.indexer = self.new_indexer(embedder=FakeEmbedder("fake-a"))
        make_image(self.photos / "r.png", RED)
        self.settle()
        thumb = thumb_path(self.settings.thumbs_dir, self.store.list_photos()[0]["sha256"])
        self.assertTrue(thumb.exists())
        self.indexer = self.new_indexer(embedder=FakeEmbedder("fake-b"))
        self.assertTrue(thumb.exists())


if __name__ == "__main__":
    unittest.main()
