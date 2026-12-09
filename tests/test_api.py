import logging
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from nas.api import create_app, open_photo_file
from nas.credits import Credits
from nas.embedder import FakeEmbedder
from tests import test_indexer as ti
from tests.test_credits import write_csv

RED, GREEN, BLUE = ti.RED, ti.GREEN, ti.BLUE
LOCAL = "http://localhost"


class ApiCase(ti.IndexerCase):
    def setUp(self):
        super().setUp()
        self.ready = True
        self.dist = Path(self.tmp.name) / "dist"
        self.start_app()

    def start_app(self, dist=None):
        self.credits = Credits(self.settings.credits_file)
        self.app = create_app(self.settings, self.store, self.indexer,
                              lambda: self.embedder if self.ready else None,
                              credits=self.credits, dist_dir=dist or self.dist)
        self.client = TestClient(self.app, base_url=LOCAL)
        self.addCleanup(self.client.close)

    def photo_id(self, name):
        return next(p["id"] for p in self.client.get("/api/photos").json() if p["path"] == name)

    def search(self, q):
        return self.client.post("/api/search", json={"q": q})

    def result_paths(self, q):
        return [r["path"] for r in self.search(q).json()["results"]]


class SearchApiTest(ApiCase):
    def test_returns_20_of_25_descending_with_fields(self):  # AC-4
        for i in range(25):
            ti.make_image(self.photos / f"p{i:02d}.png", (255, i * 10, 0))
        self.poll(12)  # CPU batches are 4 photos each
        res = self.search("紅")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["state"], "ok")
        self.assertEqual(len(body["results"]), 20)
        scores = [r["score"] for r in body["results"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        for r in body["results"]:
            self.assertEqual(set(r), {"id", "path", "sha256", "score", "author", "license"})
        self.assertIn("low_match", body)
        self.assertIn("threshold", body)

    def test_three_photos_three_results(self):  # AC-4
        for name, color in (("r.png", RED), ("g.png", GREEN), ("b.png", BLUE)):
            ti.make_image(self.photos / name, color)
        self.settle()
        paths = self.result_paths("藍")
        self.assertEqual(paths[0], "b.png")
        self.assertEqual(len(paths), 3)

    def test_empty_index_returns_empty_list(self):  # AC-4
        res = self.search("紅")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["results"], [])
        self.assertFalse(res.json()["low_match"])

    def test_blank_queries_rejected(self):  # AC-5
        for body in ({"q": ""}, {"q": "   "}, {}):
            res = self.client.post("/api/search", json=body)
            self.assertEqual(res.status_code, 400, body)
            self.assertEqual(res.json(), {"error": "請輸入要找的內容"})
        self.assertEqual(self.embedder.text_calls, 0)

    def test_length_limit(self):  # AC-5
        res = self.search("紅" * 201)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json(), {"error": "搜尋文字不可超過 200 字"})
        self.assertEqual(self.embedder.text_calls, 0)
        self.assertEqual(self.search("紅" * 200).status_code, 200)

    def test_loading_state_is_200(self):  # AC-20
        self.ready = False
        res = self.search("紅")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"state": "loading", "message": "模型載入中", "results": []})
        self.assertEqual(self.embedder.text_calls, 0)

    def test_low_match_flag(self):  # AC-22
        ti.make_image(self.photos / "r.png", RED)
        self.settle()
        self.assertFalse(self.search("紅").json()["low_match"])
        self.assertTrue(self.search("綠").json()["low_match"])  # red vs green: score 0
        self.assertEqual(self.search("紅").json()["threshold"], self.settings.low_score_threshold)

    def test_threshold_comes_from_settings(self):
        import dataclasses

        self.settings = dataclasses.replace(self.settings, low_score_threshold=0.42)
        self.start_app()
        ti.make_image(self.photos / "r.png", RED)
        self.settle()
        body = self.search("紅").json()
        self.assertEqual(body["threshold"], 0.42)
        self.assertFalse(body["low_match"])
        self.assertEqual(self.search("沒有顏色").json()["threshold"], 0.42)
        self.assertTrue(self.search("綠").json()["low_match"])

    def test_bad_body_is_error_json(self):
        res = self.client.post("/api/search", content=b"not json", headers={"Content-Type": "application/json"})
        self.assertEqual(res.status_code, 422)
        self.assertIn("error", res.json())

    def test_query_not_logged(self):
        ti.make_image(self.photos / "r.png", RED)
        self.settle()
        with self.assertLogs(level="DEBUG") as cm:
            logging.getLogger("probe").info("x")
            self.search("獨特的搜尋字串紅")
        self.assertNotIn("獨特的搜尋字串", "\n".join(cm.output))

    def test_search_failure_is_500_with_error_json_and_no_query_in_log(self):
        ti.make_image(self.photos / "r.png", RED)
        self.settle()

        def boom(text):
            raise RuntimeError("模型壞了")

        self.embedder.embed_text = boom
        with self.assertLogs("nas.api", "ERROR") as cm:
            res = self.search("秘密查詢")
        self.assertEqual(res.status_code, 500)
        self.assertIn("error", res.json())
        self.assertNotIn("秘密查詢", "\n".join(cm.output))


class StatusAndListTest(ApiCase):
    def test_status_shape_and_counts(self):
        res = self.client.get("/api/status")
        self.assertEqual(res.json(), {"indexed": 0, "pending": 0, "model_ready": True,
                                      "device": "cpu", "embedded_since_start": 0})
        ti.make_image(self.photos / "a.png", RED)
        self.poll()
        self.assertEqual(self.client.get("/api/status").json()["pending"], 1)
        self.poll()
        body = self.client.get("/api/status").json()
        self.assertEqual((body["indexed"], body["pending"], body["embedded_since_start"]), (1, 0, 1))

    def test_status_device_comes_from_the_embedder(self):
        self.embedder.device = "cuda"
        self.assertEqual(self.client.get("/api/status").json()["device"], "cuda")
        self.embedder.device = "cpu"
        self.assertEqual(self.client.get("/api/status").json()["device"], "cpu")

    def test_status_while_model_loading(self):
        self.ready = False
        body = self.client.get("/api/status").json()
        self.assertFalse(body["model_ready"])
        self.assertIsNone(body["device"])

    def test_photo_list_sorted_by_path(self):
        ti.make_image(self.photos / "b.png", RED)
        ti.make_image(self.photos / "a.png", GREEN)
        self.settle()
        listing = self.client.get("/api/photos").json()
        self.assertEqual([p["path"] for p in listing], ["a.png", "b.png"])
        self.assertEqual(set(listing[0]), {"id", "path", "sha256"})


class EndToEndTest(ApiCase):
    def test_new_photo_appears_and_is_searchable(self):  # AC-1
        ti.make_image(self.photos / "g.png", GREEN)
        self.settle()
        before = self.client.get("/api/status").json()["indexed"]
        ti.make_image(self.photos / "r.png", RED)
        self.settle()
        self.assertEqual(self.client.get("/api/status").json()["indexed"], before + 1)
        self.assertIn("r.png", [p["path"] for p in self.client.get("/api/photos").json()])
        self.assertEqual(self.result_paths("紅")[0], "r.png")

    def test_deleted_photo_disappears(self):  # AC-2
        ti.make_image(self.photos / "g.png", GREEN)
        ti.make_image(self.photos / "r.png", RED)
        self.settle()
        (self.photos / "r.png").unlink()
        self.poll()
        self.assertEqual([p["path"] for p in self.client.get("/api/photos").json()], ["g.png"])
        self.assertNotIn("r.png", self.result_paths("紅"))
        self.assertEqual(self.client.get("/api/status").json()["indexed"], 1)

    def test_restart_reconciles_changes(self):  # AC-6
        for name, color in (("a.png", RED), ("b.png", GREEN), ("c.png", BLUE)):
            ti.make_image(self.photos / name, color)
        self.settle()
        self.store.close()
        (self.photos / "a.png").unlink()
        (self.photos / "c.png").rename(self.photos / "c2.png")
        ti.make_image(self.photos / "d.png", (255, 255, 0))
        ti.make_image(self.photos / "e.png", (255, 0, 255))
        self.indexer = self.new_indexer()
        self.settle()
        self.start_app()
        self.assertEqual([p["path"] for p in self.client.get("/api/photos").json()],
                         ["b.png", "c2.png", "d.png", "e.png"])
        self.assertEqual(self.client.get("/api/status").json()["embedded_since_start"], 2)
        self.assertEqual(self.result_paths("藍")[0], "c2.png")

    def test_content_change_updates_everything(self):  # AC-18
        ti.make_image(self.photos / "x.png", RED)
        self.settle()
        pid = self.photo_id("x.png")
        old = self.client.get(f"/api/photos/{pid}").json()["sha256"]
        ti.make_image(self.photos / "x.png", BLUE, size=(9, 9))
        self.settle()
        new = self.client.get(f"/api/photos/{pid}").json()["sha256"]
        self.assertNotEqual(old, new)
        self.assertEqual(self.result_paths("藍")[0], "x.png")
        self.assertEqual(self.client.get("/api/status").json()["embedded_since_start"], 2)


class CacheTest(ApiCase):
    def setUp(self):
        super().setUp()
        ti.make_image(self.photos / "x.png", RED)
        self.settle()
        self.pid = self.photo_id("x.png")
        self.sha = self.client.get(f"/api/photos/{self.pid}").json()["sha256"]

    def change_content(self):
        ti.make_image(self.photos / "x.png", BLUE, size=(9, 9))
        self.settle()
        new = self.client.get(f"/api/photos/{self.pid}").json()["sha256"]
        self.assertNotEqual(new, self.sha)
        return new

    def test_matching_version_is_cached_for_a_day(self):  # AC-18
        for kind in ("thumb", "full"):
            res = self.client.get(f"/api/photos/{self.pid}/{kind}?v={self.sha}")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.headers["Cache-Control"], "private, max-age=86400, immutable")
            self.assertEqual(res.headers["ETag"], f'"{self.sha}"')

    def test_missing_or_stale_version_is_not_cached(self):  # AC-18
        for kind in ("thumb", "full"):
            for query in ("", "?v=" + "0" * 64, "?v="):
                res = self.client.get(f"/api/photos/{self.pid}/{kind}{query}")
                self.assertEqual(res.status_code, 200)
                self.assertEqual(res.headers["Cache-Control"], "no-cache")
                self.assertNotIn("max-age", res.headers["Cache-Control"])
                self.assertEqual(res.headers["ETag"], f'"{self.sha}"')

    def test_after_content_change_old_url_gets_new_content(self):  # AC-18
        old_thumb = self.client.get(f"/api/photos/{self.pid}/thumb?v={self.sha}").content
        new = self.change_content()
        fresh = self.client.get(f"/api/photos/{self.pid}/thumb?v={new}")
        self.assertEqual(fresh.headers["Cache-Control"], "private, max-age=86400, immutable")
        self.assertEqual(fresh.headers["ETag"], f'"{new}"')
        self.assertNotEqual(fresh.content, old_thumb)
        stale = self.client.get(f"/api/photos/{self.pid}/thumb?v={self.sha}")
        self.assertEqual(stale.headers["Cache-Control"], "no-cache")
        self.assertEqual(stale.headers["ETag"], f'"{new}"')
        self.assertEqual(stale.content, fresh.content)

    def test_if_none_match_gives_304(self):  # AC-18
        for kind in ("thumb", "full"):
            url = f"/api/photos/{self.pid}/{kind}?v={self.sha}"
            res = self.client.get(url, headers={"If-None-Match": f'"{self.sha}"'})
            self.assertEqual(res.status_code, 304)
            self.assertEqual(res.content, b"")
            self.assertEqual(res.headers["ETag"], f'"{self.sha}"')
            res = self.client.get(url, headers={"If-None-Match": '"other"'})
            self.assertEqual(res.status_code, 200)
        new = self.change_content()
        res = self.client.get(f"/api/photos/{self.pid}/thumb?v={new}", headers={"If-None-Match": f'"{self.sha}"'})
        self.assertEqual(res.status_code, 200)

    def test_thumb_is_a_jpeg_and_full_is_the_original(self):
        thumb = self.client.get(f"/api/photos/{self.pid}/thumb?v={self.sha}")
        self.assertEqual(thumb.headers["Content-Type"], "image/jpeg")
        self.assertEqual(thumb.content[:2], b"\xff\xd8")
        full = self.client.get(f"/api/photos/{self.pid}/full?v={self.sha}")
        self.assertEqual(full.content, (self.photos / "x.png").read_bytes())
        self.assertEqual(full.headers["Content-Length"], str(len(full.content)))

    def test_missing_thumb_file_is_404(self):
        for p in (self.settings.thumbs_dir).rglob("*.jpg"):
            p.unlink()
        self.assertEqual(self.client.get(f"/api/photos/{self.pid}/thumb?v={self.sha}").status_code, 404)

    def test_content_type_follows_blob_format_not_extension(self):  # AC-18
        ti.make_image(self.photos / "png_named.jpg", GREEN, fmt="PNG")
        ti.make_image(self.photos / "jpeg_named.png", (200, 200, 0), fmt="JPEG")
        ti.make_image(self.photos / "w.webp", (0, 200, 200), fmt="WEBP")
        self.settle()
        expected = {"png_named.jpg": "image/png", "jpeg_named.png": "image/jpeg", "w.webp": "image/webp"}
        for name, mime in expected.items():
            res = self.client.get(f"/api/photos/{self.photo_id(name)}/full")
            self.assertEqual(res.headers["Content-Type"], mime, name)


class UnknownFormatTest(ApiCase):
    def test_unknown_blob_format_is_not_served(self):
        ti.make_image(self.photos / "a.png", RED)
        self.settle()
        conn = sqlite3.connect(self.settings.db_path)
        conn.execute("UPDATE blobs SET format = 'GIF'")
        conn.commit()
        conn.close()
        pid = self.photo_id("a.png")
        self.assertEqual(self.client.get(f"/api/photos/{pid}/full").status_code, 404)


class PhotoDetailTest(ApiCase):
    def test_detail_with_and_without_credits(self):  # AC-13, AC-19
        ti.make_image(self.photos / "a.png", RED, size=(8, 6))
        self.settle()
        pid = self.photo_id("a.png")
        sha = self.client.get(f"/api/photos/{pid}").json()["sha256"]
        res = self.client.get(f"/api/photos/{pid}").json()
        self.assertEqual(set(res), {"id", "path", "sha256", "width", "height", "author", "author_profile_url",
                                    "license", "license_url", "source_url", "title"})
        self.assertEqual((res["width"], res["height"]), (8, 6))
        for name in ("author", "author_profile_url", "license", "license_url", "source_url", "title"):
            self.assertIsNone(res[name])
        write_csv(self.settings.credits_file, [{
            "sha256": sha, "title": "紅色", "author": "Jane", "author_profile_url": "https://f/jane",
            "license": "CC BY 2.0", "license_url": "https://cc/by/2.0", "source_url": "https://f/1"}])
        res = self.client.get(f"/api/photos/{pid}").json()
        self.assertEqual((res["author"], res["license"], res["title"]), ("Jane", "CC BY 2.0", "紅色"))
        self.assertEqual(res["source_url"], "https://f/1")
        self.assertEqual(res["author_profile_url"], "https://f/jane")
        self.assertEqual(res["license_url"], "https://cc/by/2.0")
        self.assertEqual(self.search("紅").json()["results"][0]["author"], "Jane")

    def test_credits_follow_content_after_rename(self):  # AC-19
        ti.make_image(self.photos / "a.png", RED)
        self.settle()
        sha = self.client.get("/api/photos").json()[0]["sha256"]
        write_csv(self.settings.credits_file, [{"sha256": sha, "author": "Jane", "license": "CC BY 2.0"}])
        (self.photos / "a.png").rename(self.photos / "renamed.png")
        self.settle()
        res = self.client.get(f"/api/photos/{self.photo_id('renamed.png')}").json()
        self.assertEqual(res["author"], "Jane")

    def test_unknown_id_is_404_with_error_json(self):
        res = self.client.get("/api/photos/9999")
        self.assertEqual(res.status_code, 404)
        self.assertIn("error", res.json())

    def test_non_integer_id_is_422(self):
        res = self.client.get("/api/photos/abc")
        self.assertEqual(res.status_code, 422)
        self.assertIn("error", res.json())


class PathSafetyTest(ApiCase):
    def setUp(self):
        super().setUp()
        ti.make_image(self.photos / "a.png", RED)
        self.settle()
        self.pid = self.photo_id("a.png")
        self.outside = Path(self.tmp.name) / "outside.png"
        Image.new("RGB", (3, 3), (1, 2, 3)).save(self.outside)

    def full(self):
        return self.client.get(f"/api/photos/{self.pid}/full")

    def test_traversal_in_url_is_rejected(self):  # AC-15
        for ident in ("..%2F..%2Fetc%2Fpasswd", "%2Fetc%2Fpasswd", "../../etc/passwd", "1%2F..%2F..%2Fx"):
            for kind in ("full", "thumb", ""):
                res = self.client.get(f"/api/photos/{ident}/{kind}".rstrip("/"))
                self.assertGreaterEqual(res.status_code, 400, ident)
                self.assertLess(res.status_code, 500, ident)
                self.assertNotIn(b"root:", res.content)

    def test_relpath_escaping_the_folder_is_404(self):  # AC-15
        conn = sqlite3.connect(self.settings.db_path)
        conn.execute("UPDATE paths SET relpath = ? WHERE id = ?", ("../outside.png", self.pid))
        conn.commit()
        conn.close()
        self.assertEqual(self.full().status_code, 404)

    def test_absolute_relpath_is_404(self):  # AC-15
        conn = sqlite3.connect(self.settings.db_path)
        conn.execute("UPDATE paths SET relpath = ? WHERE id = ?", (str(self.outside), self.pid))
        conn.commit()
        conn.close()
        self.assertEqual(self.full().status_code, 404)

    def _symlink(self, target):
        link = self.photos / "a.png"
        link.unlink()
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("cannot create symlinks here")

    def test_symlink_to_outside_is_404(self):  # AC-15
        self._symlink(self.outside)
        self.assertEqual(self.full().status_code, 404)

    def test_symlink_inside_folder_is_404(self):  # AC-15
        ti.make_image(self.photos / "other.png", GREEN)
        self._symlink(self.photos / "other.png")
        self.assertEqual(self.full().status_code, 404)

    def test_sibling_folder_with_same_prefix_is_rejected(self):  # AC-15
        from nas.api import _inside

        self.assertFalse(_inside("/data/photos-old/x.jpg", "/data/photos"))
        self.assertTrue(_inside("/data/photos/x.jpg", "/data/photos"))
        self.assertTrue(_inside("/data/photos", "/data/photos"))
        sibling = Path(self.tmp.name) / "photos-old"
        sibling.mkdir()
        Image.new("RGB", (3, 3)).save(sibling / "x.png")
        self.assertIsNone(open_photo_file(self.photos, "../photos-old/x.png"))
        self.assertIsNotNone(open_photo_file(self.photos, "a.png"))

    def test_directory_is_not_served(self):
        (self.photos / "sub").mkdir()
        self.assertIsNone(open_photo_file(self.photos, "sub"))

    def test_normal_file_is_served(self):
        self.assertEqual(self.full().status_code, 200)

    def test_missing_file_is_404(self):
        (self.photos / "a.png").unlink()
        self.assertEqual(self.full().status_code, 404)


class HostAndCorsTest(ApiCase):
    def test_allowed_hosts(self):  # AC-21
        for host in ("localhost:18650", "127.0.0.1:18650", "localhost", "127.0.0.1"):
            self.assertEqual(self.client.get("/api/status", headers={"Host": host}).status_code, 200, host)

    def test_other_hosts_rejected(self):  # AC-21
        for host in ("evil.example", "192.168.1.5:18650", "evil.example:18650", "0.0.0.0:18650"):
            self.assertEqual(self.client.get("/api/status", headers={"Host": host}).status_code, 400, host)
            self.assertEqual(self.client.post("/api/search", json={"q": "紅"}, headers={"Host": host}).status_code, 400)

    def test_no_cors_headers(self):  # AC-21
        for res in (
            self.client.get("/api/status", headers={"Origin": "http://evil.example"}),
            self.client.options("/api/search", headers={"Origin": "http://evil.example",
                                                         "Access-Control-Request-Method": "POST"}),
            self.client.post("/api/search", json={"q": "紅"}, headers={"Origin": "http://evil.example"}),
        ):
            self.assertFalse([h for h in res.headers if h.lower().startswith("access-control-")])


class StaticFrontendTest(ApiCase):
    def test_503_when_dist_missing(self):
        res = self.client.get("/")
        self.assertEqual(res.status_code, 503)
        self.assertIn("前端尚未建置", res.text)

    def test_warning_logged_when_dist_missing(self):
        with self.assertLogs("nas.api", "WARNING"):
            self.start_app()

    def test_serves_index_and_assets_when_dist_exists(self):
        dist = Path(self.tmp.name) / "built"
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text('<div id="root"></div>', encoding="utf-8")
        (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
        self.start_app(dist=dist)
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertIn('id="root"', res.text)
        self.assertEqual(self.client.get("/assets/app.js").status_code, 200)
        self.assertEqual(self.client.get("/assets/../index.html").status_code in (200, 404), True)

    def test_default_dist_path_is_web_dist(self):
        from nas.api import DEFAULT_DIST

        self.assertEqual(DEFAULT_DIST, Path(__file__).resolve().parent.parent / "web" / "dist")


if __name__ == "__main__":
    unittest.main()
