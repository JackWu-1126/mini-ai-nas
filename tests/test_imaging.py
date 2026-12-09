import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from nas import imaging
from nas.imaging import ImageRejected, load_image, make_thumbnail, thumb_path


class NameFilterTest(unittest.TestCase):
    def test_hidden(self):
        self.assertTrue(imaging.is_hidden(".x.png"))
        self.assertFalse(imaging.is_hidden("x.png"))

    def test_zone_identifier(self):
        self.assertTrue(imaging.is_zone_identifier("a.png:Zone.Identifier"))
        self.assertFalse(imaging.is_zone_identifier("a.png"))

    def test_extensions_case_insensitive(self):
        for n in ("a.jpg", "a.JPEG", "a.Png", "a.webp"):
            self.assertTrue(imaging.has_supported_extension(n), n)
        for n in ("a.gif", "a.txt", "a", "a.png.bak", "a.png:Zone.Identifier"):
            self.assertFalse(imaging.has_supported_extension(n), n)


class LoadImageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(setattr, Image, "MAX_IMAGE_PIXELS", Image.MAX_IMAGE_PIXELS)  # load_image changes it globally
        self.dir = Path(self.tmp.name)

    def path(self, name):
        return self.dir / name

    def test_png_ok(self):
        Image.new("RGB", (30, 20), (1, 2, 3)).save(self.path("a.png"))
        got = load_image(self.path("a.png"), 10_000)
        self.assertEqual((got.format, got.width, got.height, got.image.mode), ("PNG", 30, 20, "RGB"))

    def test_format_comes_from_content_not_extension(self):
        Image.new("RGB", (4, 4)).save(self.path("really_png.jpg"), format="PNG")
        self.assertEqual(load_image(self.path("really_png.jpg"), 10_000).format, "PNG")

    def test_gif_content_rejected(self):
        Image.new("P", (4, 4)).save(self.path("a.png"), format="GIF")
        with self.assertRaises(ImageRejected):
            load_image(self.path("a.png"), 10_000)

    def test_text_file_rejected(self):
        self.path("fake.jpg").write_text("not an image")
        with self.assertRaises(ImageRejected):
            load_image(self.path("fake.jpg"), 10_000)

    def test_truncated_jpeg_rejected(self):
        buf = io.BytesIO()
        Image.effect_noise((200, 200), 80).convert("RGB").save(buf, format="JPEG")
        self.path("t.jpg").write_bytes(buf.getvalue()[: len(buf.getvalue()) // 2])
        with self.assertRaises(ImageRejected):
            load_image(self.path("t.jpg"), 10_000_000)

    def test_pixel_limit_checked_before_decoding(self):
        Image.new("RGB", (120, 100)).save(self.path("big.png"))  # 12000 px: over 10000 but under Pillow's 2x bomb error
        with mock.patch("PIL.PngImagePlugin.PngImageFile.load", side_effect=AssertionError("load() was called")):
            with self.assertRaises(ImageRejected) as cm:
                load_image(self.path("big.png"), 10_000)
        self.assertIn("像素", str(cm.exception))

    def test_pixel_limit_boundary(self):
        Image.new("RGB", (100, 100)).save(self.path("eq.png"))
        Image.new("RGB", (101, 100)).save(self.path("over.png"))
        self.assertEqual(load_image(self.path("eq.png"), 10_000).width, 100)  # exactly the limit: allowed
        with self.assertRaises(ImageRejected):
            load_image(self.path("over.png"), 10_000)  # one row over: rejected

    def test_far_over_limit_also_rejected(self):
        Image.new("RGB", (300, 300)).save(self.path("huge.png"))
        with self.assertRaises(ImageRejected):
            load_image(self.path("huge.png"), 10_000)

    def test_exif_orientation_applied(self):
        img = Image.new("RGB", (40, 10), (200, 0, 0))
        exif = Image.Exif()
        exif[0x0112] = 6  # rotate 90 CW when displayed
        img.save(self.path("r.jpg"), exif=exif)
        got = load_image(self.path("r.jpg"), 10_000)
        self.assertEqual((got.width, got.height), (10, 40))

    def test_thumbnail_is_jpeg_within_320(self):
        thumb = Image.open(io.BytesIO(make_thumbnail(Image.new("RGB", (1000, 500), (9, 9, 9)))))
        self.assertEqual(thumb.format, "JPEG")
        self.assertEqual(max(thumb.size), 320)
        self.assertEqual(thumb.size, (320, 160))

    def test_thumb_path_layout(self):
        self.assertEqual(thumb_path(Path("/t"), "abcdef"), Path("/t/ab/abcdef.jpg"))


if __name__ == "__main__":
    unittest.main()
