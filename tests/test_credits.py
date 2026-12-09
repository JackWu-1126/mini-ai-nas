import csv
import os
import tempfile
import unittest
from pathlib import Path

from nas.credits import FIELDS, Credits

HEADER = ["sha256", "image_id", "set", "filename", "title", "author",
          "author_profile_url", "license", "license_url", "source_url"]


def write_csv(path, rows, bom=False):
    os.makedirs(os.path.dirname(os.fspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8-sig" if bom else "utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEADER)
        w.writeheader()
        for row in rows:
            w.writerow({**{h: "" for h in HEADER}, **row})


class CreditsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "credits.csv"

    def test_lookup_by_sha256(self):
        write_csv(self.path, [{"sha256": "aa", "author": "王小明", "license": "CC BY 2.0", "title": "海",
                               "author_profile_url": "http://p", "license_url": "http://l", "source_url": "http://s"}])
        got = Credits(self.path).lookup("aa")
        self.assertEqual(got, {"author": "王小明", "author_profile_url": "http://p", "license": "CC BY 2.0",
                               "license_url": "http://l", "source_url": "http://s", "title": "海"})
        self.assertEqual(set(got), set(FIELDS))

    def test_unknown_hash_gives_all_none(self):
        write_csv(self.path, [{"sha256": "aa", "author": "x"}])
        self.assertEqual(Credits(self.path).lookup("bb"), {name: None for name in FIELDS})

    def test_missing_file_gives_all_none(self):
        self.assertEqual(Credits(self.path).lookup("aa")["author"], None)

    def test_empty_cells_are_none_and_bom_tolerated(self):
        write_csv(self.path, [{"sha256": "aa", "author": "  ", "license": "CC BY 2.0"}], bom=True)
        got = Credits(self.path).lookup("aa")
        self.assertIsNone(got["author"])
        self.assertEqual(got["license"], "CC BY 2.0")

    def test_reloads_when_mtime_changes(self):
        write_csv(self.path, [{"sha256": "aa", "author": "舊"}])
        credits = Credits(self.path)
        self.assertEqual(credits.lookup("aa")["author"], "舊")
        write_csv(self.path, [{"sha256": "aa", "author": "新"}])  # same size
        st = os.stat(self.path)
        os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        self.assertEqual(credits.lookup("aa")["author"], "新")

    def test_not_reread_when_file_unchanged(self):
        write_csv(self.path, [{"sha256": "aa", "author": "舊"}])
        credits = Credits(self.path)
        credits.lookup("aa")
        st = os.stat(self.path)
        loads = []
        original = credits._load
        credits._load = lambda: loads.append(1) or original()
        credits.lookup("aa")
        credits.lookup("aa")
        self.assertEqual(loads, [])
        self.assertEqual(os.stat(self.path).st_mtime_ns, st.st_mtime_ns)

    def test_file_appearing_later_is_picked_up(self):
        credits = Credits(self.path)
        self.assertIsNone(credits.lookup("aa")["author"])
        write_csv(self.path, [{"sha256": "aa", "author": "後來"}])
        self.assertEqual(credits.lookup("aa")["author"], "後來")

    def test_file_removed_clears_credits(self):
        write_csv(self.path, [{"sha256": "aa", "author": "x"}])
        credits = Credits(self.path)
        credits.lookup("aa")
        self.path.unlink()
        self.assertIsNone(credits.lookup("aa")["author"])

    def test_unreadable_file_does_not_raise(self):
        self.path.write_bytes(b"\xff\xfe\x00bad")
        with self.assertLogs("nas.credits", "WARNING"):
            self.assertIsNone(Credits(self.path).lookup("aa")["author"])


if __name__ == "__main__":
    unittest.main()
