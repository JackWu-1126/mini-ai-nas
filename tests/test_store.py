import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from nas.store import SCHEMA_VERSION, Store

KEY = (10, 20, 30, 40)


def vec(*v):
    return np.asarray(v, dtype=np.float32)


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "sub" / "index.sqlite3"

    def open(self, model_id="m1"):
        store = Store.open(self.db, model_id)
        self.addCleanup(store.close)
        return store

    def names(self):
        return sorted(p.name for p in self.db.parent.iterdir())


class OpenTest(StoreTestCase):
    def test_fresh_db_has_schema_wal_and_foreign_keys(self):
        s = self.open()
        self.assertEqual(s.get_meta("schema_version"), str(SCHEMA_VERSION))
        self.assertEqual(s.get_meta("model_id"), "m1")
        self.assertEqual(s.conn().execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(s.conn().execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(s.list_photos(), [])

    def test_reopen_keeps_data(self):
        s = self.open()
        s.insert_blob("a", vec(1, 0), "PNG", 1, 1)
        with s.transaction():
            s.upsert_path("x.png", "a", KEY, 1.0)
        s.close()
        s2 = self.open()
        self.assertEqual([p["path"] for p in s2.list_photos()], ["x.png"])

    def test_corrupt_file_is_renamed_with_wal_and_shm(self):
        self.db.parent.mkdir(parents=True)
        self.db.write_bytes(b"this is not sqlite " * 100)
        Path(str(self.db) + "-wal").write_bytes(b"junk wal")
        Path(str(self.db) + "-shm").write_bytes(b"junk shm")
        with self.assertLogs("nas.store", "ERROR"):
            s = self.open()
        corrupt = [n for n in self.names() if ".corrupt-" in n]
        self.assertEqual(len(corrupt), 3)
        suffixes = {n.split(".corrupt-")[1] for n in corrupt}
        self.assertEqual(len(suffixes), 1)
        self.assertEqual({n.split(".corrupt-")[0] for n in corrupt}, {"index.sqlite3", "index.sqlite3-wal", "index.sqlite3-shm"})
        self.assertEqual(s.list_photos(), [])
        self.assertEqual(s.get_meta("schema_version"), str(SCHEMA_VERSION))
        self.assertEqual((self.db.parent / next(n for n in corrupt if n.startswith("index.sqlite3.corrupt"))).read_bytes()[:8], b"this is ")

    def test_quick_check_not_ok_is_treated_as_corruption(self):
        self.open().close()  # a valid database exists
        real_connect = sqlite3.connect

        class Cursor:
            def fetchone(self):
                return ("*** in database main ***\nPage 2: btree error",)

        class Proxy:
            def __init__(self, conn):
                self._c = conn

            def execute(self, sql, *a):
                if sql.strip().upper() == "PRAGMA QUICK_CHECK":
                    return Cursor()
                return self._c.execute(sql, *a)

            def close(self):
                self._c.close()

        def fake_connect(target, *a, **kw):
            conn = real_connect(target, *a, **kw)
            return Proxy(conn) if kw.get("uri") else conn

        with mock.patch("nas.store.sqlite3.connect", fake_connect), self.assertLogs("nas.store", "ERROR"):
            s = self.open()
        self.assertEqual(len([n for n in self.names() if ".corrupt-" in n]), 1)
        self.assertEqual(s.list_photos(), [])

    def make_old_db(self, version):
        self.db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db)
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("INSERT INTO meta VALUES ('schema_version', ?)", (str(version),))
        conn.execute("INSERT INTO meta VALUES ('model_id', 'm1')")
        conn.commit()
        conn.close()

    def test_schema_version_mismatch_renamed_and_rebuilt(self):
        self.make_old_db(0)
        with self.assertLogs("nas.store", "WARNING") as cm:
            s = self.open()
        self.assertTrue(any("索引格式版本" in m for m in cm.output))
        self.assertTrue(any(".schema-v0-" in n for n in self.names()))
        self.assertEqual(s.get_meta("schema_version"), str(SCHEMA_VERSION))
        self.assertEqual(s.list_photos(), [])

    def test_db_without_meta_table_is_treated_as_schema_mismatch(self):
        self.db.parent.mkdir(parents=True)
        conn = sqlite3.connect(self.db)
        conn.execute("CREATE TABLE other (x)")
        conn.commit()
        conn.close()
        with self.assertLogs("nas.store", "WARNING"):
            self.open()
        self.assertTrue(any(".schema-vnone-" in n for n in self.names()))

    def test_model_id_change_clears_paths_and_blobs_with_foreign_keys_on(self):
        s = self.open("m1")
        s.insert_blob("a", vec(1, 0), "PNG", 1, 1)
        with s.transaction():
            s.upsert_path("x.png", "a", KEY, 1.0)
        s.close()
        with self.assertLogs("nas.store", "INFO") as cm:
            s2 = self.open("m2")
        self.assertTrue(any("模型已變更" in m for m in cm.output))
        self.assertEqual(s2.list_photos(), [])
        self.assertFalse(s2.has_blob("a"))
        self.assertEqual(s2.get_meta("model_id"), "m2")

    def test_same_model_id_keeps_data(self):
        s = self.open("m1")
        s.insert_blob("a", vec(1, 0), "PNG", 1, 1)
        s.close()
        self.assertTrue(self.open("m1").has_blob("a"))


class BlobAndPathTest(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.s = self.open()

    def test_insert_blob_twice_does_not_raise_and_reports_false(self):
        self.assertTrue(self.s.insert_blob("a", vec(1, 0), "PNG", 2, 3))
        self.assertFalse(self.s.insert_blob("a", vec(0, 1), "JPEG", 9, 9))
        row = self.s.get_blob("a")
        self.assertEqual((row["format"], row["width"], row["height"]), ("PNG", 2, 3))
        np.testing.assert_array_equal(np.frombuffer(row["embedding"], dtype=np.float32), [1, 0])

    def test_path_needs_existing_blob(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.s.upsert_path("x.png", "missing", KEY, 1.0)

    def test_upsert_keeps_id_and_updates_sha(self):
        self.s.insert_blob("a", vec(1, 0), "PNG", 1, 1)
        self.s.insert_blob("b", vec(0, 1), "PNG", 1, 1)
        first = self.s.upsert_path("x.png", "a", KEY, 1.0)
        again = self.s.upsert_path("x.png", "b", (1, 2, 3, 4), 2.0)
        self.assertEqual(first, again)
        self.assertEqual(self.s.known_paths()["x.png"], (first, "b", (1, 2, 3, 4)))

    def test_delete_path_marks_orphan_only_when_unreferenced(self):
        self.s.insert_blob("a", vec(1, 0), "PNG", 1, 1)
        self.s.upsert_path("x.png", "a", KEY, 1.0)
        self.s.upsert_path("y.png", "a", KEY, 1.0)
        self.s.delete_path("x.png", 100.0)
        self.assertIsNone(self.s.get_blob("a")["orphaned_at"])
        self.s.delete_path("y.png", 101.0)
        self.assertEqual(self.s.get_blob("a")["orphaned_at"], 101.0)

    def test_content_change_orphans_old_blob_unless_still_referenced(self):
        for sha in ("a", "b", "c"):
            self.s.insert_blob(sha, vec(1, 0), "PNG", 1, 1)
        self.s.upsert_path("x.png", "a", KEY, 1.0)
        self.s.upsert_path("x.png", "b", KEY, 50.0)
        self.assertEqual(self.s.get_blob("a")["orphaned_at"], 50.0)
        self.assertIsNone(self.s.get_blob("b")["orphaned_at"])
        self.s.upsert_path("y.png", "c", KEY, 1.0)
        self.s.upsert_path("z.png", "c", KEY, 1.0)
        self.s.upsert_path("y.png", "b", KEY, 60.0)
        self.assertIsNone(self.s.get_blob("c")["orphaned_at"])

    def test_repeated_orphan_marking_keeps_first_time(self):
        self.s.insert_blob("a", vec(1, 0), "PNG", 1, 1)
        self.s.upsert_path("x.png", "a", KEY, 1.0)
        self.s.delete_path("x.png", 100.0)
        self.s._mark_orphan_if_unreferenced("a", 200.0)
        self.assertEqual(self.s.get_blob("a")["orphaned_at"], 100.0)

    def test_pointing_at_orphan_blob_revives_it(self):
        self.s.insert_blob("a", vec(1, 0), "PNG", 1, 1)
        self.s.upsert_path("x.png", "a", KEY, 1.0)
        self.s.delete_path("x.png", 5.0)
        self.assertEqual(self.s.get_blob("a")["orphaned_at"], 5.0)
        self.s.upsert_path("y.png", "a", KEY, 6.0)
        self.assertIsNone(self.s.get_blob("a")["orphaned_at"])

    def test_reap_respects_grace_and_references(self):
        self.s.insert_blob("a", vec(1, 0), "PNG", 1, 1)
        self.s.upsert_path("x.png", "a", KEY, 1.0)
        self.s.delete_path("x.png", 1000.0)
        self.assertEqual(self.s.reap_orphans(1060.0), [])
        self.assertTrue(self.s.has_blob("a"))
        self.assertEqual(self.s.reap_orphans(1121.0), ["a"])
        self.assertFalse(self.s.has_blob("a"))

    def test_reap_never_deletes_referenced_blob_even_if_marked(self):
        self.s.insert_blob("a", vec(1, 0), "PNG", 1, 1)
        self.s.upsert_path("x.png", "a", KEY, 1.0)
        self.s.conn().execute("UPDATE blobs SET orphaned_at = 1.0")
        self.assertEqual(self.s.reap_orphans(10_000.0), [])
        self.assertTrue(self.s.has_blob("a"))

    def test_reap_with_clock_moved_backwards_resets_instead_of_deleting(self):
        self.s.insert_blob("a", vec(1, 0), "PNG", 1, 1)
        self.s.upsert_path("x.png", "a", KEY, 1.0)
        self.s.delete_path("x.png", 5000.0)
        self.assertEqual(self.s.reap_orphans(100.0), [])
        self.assertEqual(self.s.get_blob("a")["orphaned_at"], 100.0)

    def test_transaction_rolls_back_on_error(self):
        self.s.insert_blob("a", vec(1, 0), "PNG", 1, 1)
        with self.assertRaises(RuntimeError):
            with self.s.transaction():
                self.s.upsert_path("x.png", "a", KEY, 1.0)
                raise RuntimeError("boom")
        self.assertEqual(self.s.list_photos(), [])

    def test_list_photos_sorted_and_index_rows_join(self):
        self.s.insert_blob("a", vec(1, 0), "PNG", 1, 1)
        self.s.upsert_path("b.png", "a", KEY, 1.0)
        self.s.upsert_path("a.png", "a", KEY, 1.0)
        self.assertEqual([p["path"] for p in self.s.list_photos()], ["a.png", "b.png"])
        rows = self.s.index_rows()
        self.assertEqual([r[1] for r in rows], ["a.png", "b.png"])
        self.assertEqual(self.s.get_photo(rows[0][0])["format"], "PNG")
        self.assertIsNone(self.s.get_photo(9999))


class ThreadTest(StoreTestCase):
    def test_other_thread_can_read_with_its_own_connection(self):
        s = self.open()
        s.insert_blob("a", vec(1, 0), "PNG", 1, 1)
        s.upsert_path("x.png", "a", KEY, 1.0)
        result, errors = [], []

        def reader():
            try:
                result.append((s.conn(), s.list_photos()))
            except Exception as exc:
                errors.append(exc)

        t = threading.Thread(target=reader)
        t.start()
        t.join()
        self.assertEqual(errors, [])
        self.assertIsNot(result[0][0], s.conn())
        self.assertEqual([p["path"] for p in result[0][1]], ["x.png"])

    def test_reader_sees_committed_writes_while_writer_works(self):
        s = self.open()
        s.insert_blob("a", vec(1, 0), "PNG", 1, 1)
        seen = []
        with s.transaction():
            s.upsert_path("x.png", "a", KEY, 1.0)
            t = threading.Thread(target=lambda: seen.append(s.list_photos()))
            t.start()
            t.join()
        self.assertEqual(seen, [[]])  # WAL: reader is not blocked and sees pre-commit state
        self.assertEqual(len(s.list_photos()), 1)


if __name__ == "__main__":
    unittest.main()
