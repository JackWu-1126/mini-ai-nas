import unittest
from pathlib import Path

from nas.config import Settings


class SettingsTest(unittest.TestCase):
    def test_defaults(self):
        s = Settings.from_env({}, home=Path("/home/u"))
        self.assertEqual(s.photo_dir, Path("/home/u/nas/photos"))
        self.assertEqual(s.data_dir, Path("/home/u/.local/share/mini-ai-nas"))
        self.assertEqual(s.credits_file, Path("/home/u/nas/credits.csv"))
        self.assertEqual(s.model_dir, Path("/home/u/.local/share/mini-ai-nas/models/chinese-clip-vit-base-patch16"))
        self.assertEqual(s.db_path, Path("/home/u/.local/share/mini-ai-nas/index.sqlite3"))
        self.assertEqual(s.thumbs_dir, Path("/home/u/.local/share/mini-ai-nas/thumbs"))
        self.assertEqual((s.port, s.device), (18650, "auto"))
        self.assertEqual((s.max_file_mb, s.max_pixels, s.poll_seconds), (50, 50_000_000, 1.0))
        self.assertEqual(s.low_score_threshold, 0.40)
        self.assertEqual(s.max_file_bytes, 50 * 1024 * 1024)

    def test_overrides_and_tilde(self):
        env = {
            "NAS_PHOTO_DIR": "~/pics", "NAS_DATA_DIR": "/data", "NAS_PORT": "9000", "NAS_DEVICE": "CPU",
            "NAS_MAX_FILE_MB": "7", "NAS_MAX_PIXELS": "10000", "NAS_POLL_SECONDS": "0.2",
            "NAS_LOW_SCORE_THRESHOLD": "0.4",
        }
        s = Settings.from_env(env, home=Path("/home/u"))
        self.assertEqual(s.photo_dir, Path("/home/u/pics"))
        self.assertEqual(s.data_dir, Path("/data"))
        self.assertEqual(s.model_dir, Path("/data/models/chinese-clip-vit-base-patch16"))
        self.assertEqual((s.port, s.device, s.max_file_mb, s.max_pixels), (9000, "cpu", 7, 10000))
        self.assertEqual((s.poll_seconds, s.low_score_threshold), (0.2, 0.4))

    def test_empty_value_means_default(self):
        s = Settings.from_env({"NAS_PORT": "  ", "NAS_DEVICE": ""}, home=Path("/h"))
        self.assertEqual((s.port, s.device), (18650, "auto"))

    def test_invalid_values_raise(self):
        for env in (
            {"NAS_DEVICE": "tpu"}, {"NAS_PORT": "abc"}, {"NAS_PORT": "70000"}, {"NAS_PORT": "0"},
            {"NAS_MAX_FILE_MB": "0"}, {"NAS_MAX_PIXELS": "-5"}, {"NAS_POLL_SECONDS": "0"},
        ):
            with self.subTest(env=env), self.assertRaises(ValueError):
                Settings.from_env(env, home=Path("/h"))

    def test_no_host_setting(self):
        self.assertFalse(hasattr(Settings.from_env({"NAS_HOST": "0.0.0.0"}, home=Path("/h")), "host"))


if __name__ == "__main__":
    unittest.main()
