import os
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from nas.tools import fetch_model


def _fake_hub(calls, hf_home_seen=None):
    def snapshot_download(**kwargs):
        calls.append(kwargs)
        if hf_home_seen is not None:
            hf_home_seen.append(os.environ.get("HF_HOME"))
        return kwargs["local_dir"]

    return SimpleNamespace(snapshot_download=snapshot_download)


class FetchModelTest(unittest.TestCase):
    def test_download_arguments(self):
        calls = []
        env = {"NAS_DATA_DIR": "/tmp/nasdata", "NAS_MODEL_DIR": "/tmp/nasmodel"}
        with mock.patch.dict(os.environ, env), \
                mock.patch.dict(sys.modules, {"huggingface_hub": _fake_hub(calls)}), \
                mock.patch("os.makedirs"):
            fetch_model.download()
        self.assertEqual(len(calls), 1)
        c = calls[0]
        self.assertEqual(c["repo_id"], "OFA-Sys/chinese-clip-vit-base-patch16")
        self.assertEqual(c["revision"], "36e679e65c2a2fead755ae21162091293ad37834")
        self.assertEqual(c["allow_patterns"], [
            "config.json", "preprocessor_config.json", "tokenizer_config.json",
            "special_tokens_map.json", "tokenizer.json", "vocab.txt", "pytorch_model.bin",
        ])
        self.assertEqual(c["local_dir"], "/tmp/nasmodel")

    def test_default_model_dir_under_data_dir(self):
        env = {k: v for k, v in os.environ.items() if k not in ("NAS_MODEL_DIR", "NAS_DATA_DIR")}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(
                fetch_model.model_dir(),
                os.path.expanduser("~/.local/share/mini-ai-nas/models/chinese-clip-vit-base-patch16"),
            )
        with mock.patch.dict(os.environ, {"NAS_DATA_DIR": "/d"}, clear=True):
            self.assertEqual(fetch_model.model_dir(), "/d/models/chinese-clip-vit-base-patch16")

    def test_hf_home_set_before_import(self):
        calls, seen = [], []
        with mock.patch.dict(os.environ, {"NAS_DATA_DIR": "/d", "HF_HOME": "/shared"}), \
                mock.patch.dict(sys.modules, {"huggingface_hub": _fake_hub(calls, seen)}), \
                mock.patch("os.makedirs"):
            fetch_model.download()
        self.assertEqual(seen, [os.path.join("/d", "hf")])

    def test_import_does_not_load_huggingface_hub(self):
        code = "import sys, nas.tools.fetch_model; sys.exit(1 if 'huggingface_hub' in sys.modules else 0)"
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_main_prints_path_and_returns_zero(self):
        calls = []
        with mock.patch.dict(os.environ, {"NAS_MODEL_DIR": "/tmp/m"}), \
                mock.patch.dict(sys.modules, {"huggingface_hub": _fake_hub(calls)}), \
                mock.patch("os.makedirs"), mock.patch("builtins.print") as p:
            self.assertEqual(fetch_model.main(), 0)
        p.assert_called_once_with("/tmp/m")


if __name__ == "__main__":
    unittest.main()
