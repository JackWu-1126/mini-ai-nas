"""範例圖庫腳本測試：假 CSV、假下載器，完全不連網。"""
import contextlib
import csv
import hashlib
import importlib.util
import io
import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures", "openimages")
_spec = importlib.util.spec_from_file_location("fetch_sample_photos", os.path.join(ROOT, "scripts", "fetch_sample_photos.py"))
fsp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fsp)

META_FILES = {
    fsp.LABELS_URL: "oidv7-val-annotations-human-imagelabels.csv",
    fsp.CLASSES_URL: "oidv7-class-descriptions.csv",
    fsp.IMAGES_URL: "validation-images-with-rotation.csv",
}


class FakeDownloader:
    """依網址回傳 fixture 或假 JPEG；可指定某些照片失敗或內容異常。"""

    def __init__(self, fail=None, bad=None, same_content=None):
        self.fail = dict(fail or {})        # image_id -> 還要失敗幾次（None＝一直失敗）
        self.bad = set(bad or [])           # 回傳非 JPEG
        self.same_content = set(same_content or [])  # 這些照片回傳完全相同的內容
        self.calls = []

    def __call__(self, url):
        self.calls.append(url)
        if url in META_FILES:
            with open(os.path.join(FIX, META_FILES[url]), "rb") as f:
                return f.read()
        assert url.startswith("https://open-images-dataset.s3.amazonaws.com/validation/"), url
        iid = url.rsplit("/", 1)[1][:-4]
        if iid in self.fail:
            n = self.fail[iid]
            if n is None or n > 0:
                if n is not None:
                    self.fail[iid] = n - 1
                raise OSError("fake network error")
        if iid in self.bad:
            return b"<html>not a jpeg</html>"
        if iid in self.same_content:
            return b"\xff\xd8\xff" + b"same"
        return b"\xff\xd8\xff" + iid.encode()

    def photo_calls(self):
        return [u for u in self.calls if u not in META_FILES]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.photo = os.path.join(self.tmp, "nas", "photos")
        self.demo = os.path.join(self.tmp, "nas", "demo-photos")
        self.credits = os.path.join(self.tmp, "nas", "credits.csv")
        self.meta = os.path.join(self.tmp, "meta")
        self.out = []

    def run_main(self, mode, dl, extra=None, demo=None):
        args = [mode, "--photo-dir", self.photo, "--demo-dir", demo or self.demo,
                "--credits", self.credits, "--meta-dir", self.meta] + (extra or [])
        return fsp.main(args, downloader=dl, sleep=lambda s: None, out=self.out.append)

    def prefill_meta(self, drop_label_prefix=None):
        """先把中繼資料放進 meta 目錄（可濾掉某些照片的標籤），腳本會直接沿用。"""
        os.makedirs(self.meta, exist_ok=True)
        for name in META_FILES.values():
            shutil.copy(os.path.join(FIX, name), self.meta)
        if drop_label_prefix:
            p = os.path.join(self.meta, "oidv7-val-annotations-human-imagelabels.csv")
            with open(p, encoding="utf-8") as f:
                lines = f.readlines()
            with open(p, "w", encoding="utf-8") as f:
                f.writelines(l for l in lines if not l.startswith(drop_label_prefix))

    def candidates(self, seed=fsp.DEFAULT_SEED):
        self.prefill_meta()
        return fsp.find_candidates(
            os.path.join(self.meta, "oidv7-val-annotations-human-imagelabels.csv"),
            os.path.join(self.meta, "oidv7-class-descriptions.csv"),
            os.path.join(self.meta, "validation-images-with-rotation.csv"), seed)

    def read_credits(self):
        with open(self.credits, encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))


class SelectionTest(Base):
    def ids(self, c, key):
        return [r["ImageID"] for r in c[key]]

    def test_license_filter(self):
        c = self.candidates()
        self.assertNotIn("badlic_cat", self.ids(c, "cat"))

    def test_rotation_and_confidence_and_missing_row(self):
        ids = self.ids(self.candidates(), "cat")
        self.assertNotIn("rot_cat", ids)       # 有旋轉
        self.assertIn("rot0_cat", ids)         # 旋轉 0 可用
        self.assertNotIn("lowconf_cat", ids)   # Confidence != 1
        self.assertNotIn("missing_image_row", ids)  # 不在 images csv
        self.assertNotIn("noimg_row", ids)

    def test_category_rules(self):
        c = self.candidates()
        self.assertNotIn("nosnow_mtn", self.ids(c, "snow_mountain"))
        self.assertEqual(len(self.ids(c, "snow_mountain")), 24)  # Mountain 與 Mountain range 都算
        self.assertNotIn("night_only", self.ids(c, "city_night"))
        self.assertIn("nightbldg", self.ids(c, "city_night"))
        self.assertNotIn("nightbldg", self.ids(c, "building"))   # 建築排除有 Night
        self.assertNotIn("pizza_food_only", self.ids(c, "food"))  # 食物排除 Pizza
        self.assertIn("pizza_food_only", self.ids(c, "pizza"))
        self.assertEqual(len(self.ids(c, "beach_coast")), 25)  # 24 張加 beachcat

    def test_one_category_per_image(self):
        c = self.candidates()
        allids = [i for k in c for i in self.ids(c, k)]
        self.assertEqual(len(allids), len(set(allids)))
        self.assertNotIn("catdog", self.ids(c, "dog"))
        self.assertNotIn("beachcat", self.ids(c, "cat"))

    def test_deterministic_and_seed_changes_order(self):
        a = self.ids(self.candidates("s1"), "dog")
        b = self.ids(self.candidates("s1"), "dog")
        c = self.ids(self.candidates("s2"), "dog")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_ranking_uses_sha1_of_seed_and_id(self):
        ids = self.ids(self.candidates("abc"), "flower")
        expected = sorted(ids, key=lambda i: hashlib.sha1(("abc" + i).encode()).hexdigest())
        self.assertEqual(ids, expected)

    def test_quotas(self):
        q = fsp.quotas(self.candidates())
        for k in ("beach_coast", "cat", "pizza", "snow_mountain", "city_night"):
            self.assertEqual(q[k], (2, 20))
        for k in ("dog", "flower", "car", "food", "building"):
            self.assertEqual(q[k], (2, 40))
        self.assertEqual(sum(d for d, m in q.values()), 20)
        self.assertEqual(sum(m for d, m in q.values()), 300)


class PlanTest(Base):
    def test_plan_downloads_only_metadata(self):
        dl = FakeDownloader()
        self.assertEqual(self.run_main("--plan", dl), 0)
        self.assertEqual(sorted(dl.calls), sorted(META_FILES))
        self.assertEqual(dl.photo_calls(), [])
        self.assertFalse(os.path.exists(self.photo))
        self.assertFalse(os.path.exists(self.credits))
        text = "\n".join(self.out)
        self.assertIn("可用 24", text)
        self.assertIn("預計下載 320 張", text)
        self.assertIn("MB", text)

    def test_metadata_cached(self):
        self.run_main("--plan", FakeDownloader())
        dl = FakeDownloader()
        self.run_main("--plan", dl)
        self.assertEqual(dl.calls, [])

    def keep_cats(self, n):
        """只留下 n 張貓（移除其他貓的標籤列）。"""
        self.prefill_meta()
        p = os.path.join(self.meta, "oidv7-val-annotations-human-imagelabels.csv")
        with open(p, encoding="utf-8") as f:
            lines = f.readlines()

        def drop(line):
            iid = line.split(",")[0]
            if iid.startswith("cat") and iid[3:].isdigit():
                return int(iid[3:]) >= n
            return iid in ("rot0_cat", "catdog", "noimg_row")
        with open(p, "w", encoding="utf-8") as f:
            f.writelines(l for l in lines if not drop(l))

    def test_core_category_below_12_fails_nonzero(self):
        self.keep_cats(11)
        self.assertNotEqual(self.run_main("--plan", FakeDownloader()), 0)
        self.assertIn("cat=11", "\n".join(self.out))

    def test_core_category_exactly_12_ok(self):
        self.keep_cats(12)
        self.assertEqual(self.run_main("--plan", FakeDownloader()), 0)

    def test_yes_refuses_when_core_short_and_downloads_no_photos(self):
        self.prefill_meta(drop_label_prefix="pizza")
        dl = FakeDownloader()
        self.assertNotEqual(self.run_main("--yes", dl), 0)
        self.assertEqual(dl.photo_calls(), [])
        self.assertFalse(os.path.exists(self.credits))

    def test_requires_mode(self):
        self.assertNotEqual(fsp.main([], downloader=FakeDownloader(), out=self.out.append), 0)


class DownloadTest(Base):
    def test_full_download_and_credits(self):
        dl = FakeDownloader()
        self.assertEqual(self.run_main("--yes", dl), 0)
        main_files = os.listdir(self.photo)
        demo_files = os.listdir(self.demo)
        self.assertEqual(len(main_files), 300)
        self.assertEqual(len(demo_files), 20)
        self.assertFalse(set(main_files) & set(demo_files))  # 示範與主圖庫不重疊
        rows = self.read_credits()
        self.assertEqual(len(rows), 320)
        self.assertEqual(list(rows[0].keys()), fsp.CREDITS_FIELDS)
        self.assertEqual(len({r["sha256"] for r in rows}), 320)
        for r in rows:
            folder = self.photo if r["set"] == "main" else self.demo
            self.assertIn(r["set"], ("main", "demo"))
            with open(os.path.join(folder, r["filename"]), "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), r["sha256"])
            self.assertEqual(r["filename"], r["image_id"] + ".jpg")
            self.assertEqual(r["license"], "CC BY 2.0")
            self.assertEqual(r["license_url"], "https://creativecommons.org/licenses/by/2.0/")
            self.assertEqual(r["source_url"], "https://www.flickr.com/photos/u/" + r["image_id"])
            self.assertEqual(r["author"], "作者 " + r["image_id"])
            self.assertTrue(r["author_profile_url"].startswith("https://www.flickr.com/people/"))
            self.assertEqual(r["title"], "標題, " + r["image_id"])  # 含逗號的欄位要正確引號
        # 沒有任何一張不符授權／旋轉的照片被抓
        ids = {r["image_id"] for r in rows}
        self.assertFalse(ids & {"badlic_cat", "rot_cat", "lowconf_cat"})

    def test_demo_dir_inside_photo_dir_rejected(self):
        for demo in (self.photo, os.path.join(self.photo, "demo")):
            dl = FakeDownloader()
            self.assertNotEqual(self.run_main("--yes", dl, demo=demo), 0)
            self.assertEqual(dl.photo_calls(), [])
            self.assertFalse(os.path.exists(self.credits))
            self.assertFalse(os.path.exists(os.path.join(self.photo, "demo")))

    def test_demo_dir_sibling_with_same_prefix_allowed(self):
        self.assertEqual(self.run_main("--yes", FakeDownloader(), demo=self.photo + "-demo"), 0)

    def test_retry_then_success(self):
        dl = FakeDownloader(fail={})
        # 先找出 cat 的第一張候選，讓它失敗 2 次後成功
        first = self.candidates()["cat"][0]["ImageID"]
        dl.fail[first] = 2
        self.assertEqual(self.run_main("--yes", dl), 0)
        url = fsp.PHOTO_URL.format(first)
        self.assertEqual(dl.calls.count(url), 3)
        self.assertIn(first, {r["image_id"] for r in self.read_credits()})

    def test_three_failures_fall_to_next_candidate(self):
        cands = [r["ImageID"] for r in self.candidates()["cat"]]
        dl = FakeDownloader(fail={cands[0]: None})
        self.assertEqual(self.run_main("--yes", dl), 0)
        self.assertEqual(dl.calls.count(fsp.PHOTO_URL.format(cands[0])), 3)  # 重試 3 次後放棄
        rows = self.read_credits()
        got = [r["image_id"] for r in rows if r["image_id"] in cands]
        self.assertNotIn(cands[0], got)
        self.assertEqual(got, cands[1:23])  # 仍補滿 22 張（2 示範＋20 主）
        self.assertEqual([r["set"] for r in rows if r["image_id"] == cands[1]], ["demo"])

    def test_non_jpeg_skipped_and_not_saved(self):
        cands = [r["ImageID"] for r in self.candidates()["pizza"]]
        dl = FakeDownloader(bad={cands[0]})
        self.assertEqual(self.run_main("--yes", dl), 0)
        self.assertNotIn(cands[0] + ".jpg", os.listdir(self.photo) + os.listdir(self.demo))
        self.assertNotIn(cands[0], {r["image_id"] for r in self.read_credits()})
        self.assertEqual(len([r for r in self.read_credits() if r["image_id"] in cands]), 22)

    def test_duplicate_content_not_listed_twice(self):
        cands = [r["ImageID"] for r in self.candidates()["cat"]]
        dl = FakeDownloader(same_content={cands[0], cands[1]})
        self.assertEqual(self.run_main("--yes", dl), 0)
        rows = self.read_credits()
        self.assertEqual(len({r["sha256"] for r in rows}), len(rows))
        self.assertIn(cands[0], {r["image_id"] for r in rows})
        self.assertNotIn(cands[1], {r["image_id"] for r in rows})


class ShortfallAndLeftoverTest(Base):
    def drop_cats(self, keep):
        """貓只留 keep 張（其餘標籤列移除）。"""
        self.prefill_meta()
        p = os.path.join(self.meta, "oidv7-val-annotations-human-imagelabels.csv")
        with open(p, encoding="utf-8") as f:
            lines = f.readlines()

        def drop(line):
            iid = line.split(",")[0]
            if iid.startswith("cat") and iid[3:].isdigit():
                return int(iid[3:]) >= keep
            return iid in ("rot0_cat", "catdog", "noimg_row")
        with open(p, "w", encoding="utf-8") as f:
            f.writelines(l for l in lines if not drop(l))

    def test_shortfall_after_download_exits_nonzero(self):
        self.drop_cats(12)  # 貓剛好 12 張，其中一張下載失敗
        dl = FakeDownloader(fail={"cat03": None})
        self.assertNotEqual(self.run_main("--yes", dl), 0)
        text = "\n".join(self.out)
        self.assertIn("沒有湊滿", text)
        self.assertIn("cat：示範 2/2，主圖庫 9/10", text)
        self.assertNotIn("完成", text)

    def test_no_shortfall_exits_zero(self):
        self.assertEqual(self.run_main("--yes", FakeDownloader()), 0)
        self.assertIn("完成", "\n".join(self.out))

    def test_leftover_files_listed_not_deleted_and_nonzero(self):
        os.makedirs(self.photo)
        os.makedirs(self.demo)
        mine = os.path.join(self.photo, "my-own.jpg")
        old = os.path.join(self.demo, "oldid.jpg")
        for path in (mine, old):
            with open(path, "wb") as f:
                f.write(b"x")
        self.assertNotEqual(self.run_main("--yes", FakeDownloader()), 0)
        self.assertTrue(os.path.exists(mine))
        self.assertTrue(os.path.exists(old))
        text = "\n".join(self.out)
        self.assertIn("my-own.jpg", text)
        self.assertIn("oldid.jpg", text)
        self.assertEqual(len(self.read_credits()), 320)

    def test_rerun_same_state_is_clean(self):
        self.assertEqual(self.run_main("--yes", FakeDownloader()), 0)
        self.assertEqual(self.run_main("--yes", FakeDownloader()), 0)

    def test_credits_written_incrementally_survives_interrupt(self):
        class Boom(FakeDownloader):
            def __call__(self, url):
                if url not in META_FILES and len(self.photo_calls()) >= 5:
                    raise KeyboardInterrupt
                return super().__call__(url)
        with self.assertRaises(KeyboardInterrupt):
            self.run_main("--yes", Boom())
        rows = self.read_credits()
        self.assertEqual(len(rows), 5)
        for r in rows:
            folder = self.photo if r["set"] == "main" else self.demo
            self.assertTrue(os.path.exists(os.path.join(folder, r["filename"])))
        self.assertFalse(os.path.exists(self.credits + ".part"))


class BomAndWarnTest(Base):
    def test_csv_with_utf8_bom_is_read(self):
        self.prefill_meta()
        for name in META_FILES.values():
            p = os.path.join(self.meta, name)
            with open(p, "rb") as f:
                data = f.read()
            with open(p, "wb") as f:
                f.write(b"\xef\xbb\xbf" + data)
        self.assertEqual(self.run_main("--plan", FakeDownloader()), 0)
        self.assertIn("預計下載 320 張", "\n".join(self.out))

    def test_missing_display_name_warns_on_stderr(self):
        self.prefill_meta()
        p = os.path.join(self.meta, "oidv7-class-descriptions.csv")
        with open(p, encoding="utf-8") as f:
            lines = [l for l in f if not l.rstrip().endswith(",Skyline")]
        with open(p, "w", encoding="utf-8") as f:
            f.writelines(lines)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.run_main("--plan", FakeDownloader())
        self.assertIn("Skyline", err.getvalue())
        self.assertIn("警告", err.getvalue())

    def test_no_warning_when_all_names_present(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.run_main("--plan", FakeDownloader())
        self.assertEqual(err.getvalue(), "")


class MiscTest(Base):
    def test_quota_remainder_goes_to_earlier_categories(self):
        cands = {k: [{}] * 100 for k, *_ in fsp.CATEGORIES}
        cands["cat"] = [{}] * 16  # 貓主圖庫 14 張，核心共 94，剩 206 = 5*41+1
        q = fsp.quotas(cands)
        self.assertEqual(q["cat"], (2, 14))
        self.assertEqual([q[k][1] for k in ("dog", "flower", "car", "food", "building")],
                         [42, 41, 41, 41, 41])
        self.assertEqual(sum(m for _d, m in q.values()), 300)

    def test_inside_uses_realpath(self):
        photo = os.path.join(self.tmp, "photos")
        os.makedirs(os.path.join(photo, "sub"))
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        self.assertTrue(fsp.inside(photo, photo))
        self.assertTrue(fsp.inside(os.path.join(photo, "sub"), photo))
        self.assertTrue(fsp.inside(os.path.join(photo, "sub", "..", "sub"), photo))
        self.assertFalse(fsp.inside(os.path.join(photo, "..", "other"), photo))
        self.assertFalse(fsp.inside(photo + "-demo", photo))
        link = os.path.join(self.tmp, "link")
        try:
            os.symlink(photo, link)
        except (OSError, NotImplementedError):
            self.skipTest("無法建立符號連結")
        self.assertTrue(fsp.inside(link, photo))
        self.assertTrue(fsp.inside(os.path.join(link, "sub"), photo))
        sneaky = os.path.join(photo, "sneak")
        os.symlink(other, sneaky)
        self.assertFalse(fsp.inside(sneaky, photo))
        self.assertTrue(fsp.inside(photo, link))

    def test_estimated_size_is_reasonable(self):
        self.run_main("--plan", FakeDownloader())
        m = re.search(r"預計下載 (\d+) 張，約 (\d+) MB", "\n".join(self.out))
        self.assertEqual(int(m.group(1)), 320)
        self.assertTrue(30 <= int(m.group(2)) <= 100, m.group(2))

    def test_urlopen_called_with_30_second_timeout(self):
        calls = []

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b"data"

        def fake_urlopen(url, timeout=None):
            calls.append((url, timeout))
            return Resp()
        with mock.patch.object(fsp.urllib.request, "urlopen", fake_urlopen):
            self.assertEqual(fsp.http_get("https://example.invalid/x"), b"data")
        self.assertEqual(calls, [("https://example.invalid/x", 30)])


if __name__ == "__main__":
    unittest.main()
