import logging
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import nas.__main__ as entry
from nas.embedder import FakeEmbedder


class LoadableFake(FakeEmbedder):
    def load(self):
        pass


class BrokenFake(FakeEmbedder):
    def load(self):
        raise RuntimeError("載入失敗")


class MainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.env = {"NAS_PHOTO_DIR": str(root / "photos"), "NAS_DATA_DIR": str(root / "data"),
                    "NAS_CREDITS_FILE": str(root / "credits.csv"), "NAS_PORT": "18999"}
        self.addCleanup(logging.getLogger().handlers.clear)

    def test_listens_on_localhost_only(self):  # AC-7
        run = mock.Mock()
        code = entry.main(env=self.env, run_server=run, exit_fn=mock.Mock(),
                          embedder_factories=[LoadableFake])
        self.assertEqual(code, 0)
        run.assert_called_once()
        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs["host"], "127.0.0.1")
        self.assertEqual(kwargs["port"], 18999)
        self.assertIs(kwargs["server_header"], False)
        self.assertIs(kwargs["proxy_headers"], False)
        self.assertEqual(entry.HOST, "127.0.0.1")

    def test_default_uvicorn_run_gets_localhost(self):  # AC-7
        with mock.patch.object(entry.uvicorn, "run") as run:
            entry.main(env=self.env, exit_fn=mock.Mock(), embedder_factories=[LoadableFake])
        self.assertEqual(run.call_args.kwargs["host"], "127.0.0.1")

    def test_app_is_built_and_threads_stop_after_server_returns(self):
        seen = {}

        def run(app, **kwargs):
            seen["app"] = app
            seen["threads"] = {t.name for t in threading.enumerate()}

        entry.main(env=self.env, run_server=run, exit_fn=mock.Mock(), embedder_factories=[LoadableFake])
        self.assertIn("indexer", seen["threads"])
        self.assertTrue(hasattr(seen["app"], "routes"))
        self.assertNotIn("indexer", {t.name for t in threading.enumerate()})

    def test_model_loads_in_background_and_becomes_ready(self):
        holder = entry.ModelHolder()
        exit_fn = mock.Mock()
        self.assertIsNone(holder.get())
        self.assertTrue(entry.load_model([LoadableFake], holder, exit_fn))
        self.assertIsInstance(holder.get(), LoadableFake)
        exit_fn.assert_not_called()

    def test_retry_with_next_factory_after_failure(self):
        holder = entry.ModelHolder()
        exit_fn = mock.Mock()
        with self.assertLogs("nas", "ERROR"):
            ok = entry.load_model([BrokenFake, LoadableFake], holder, exit_fn)
        self.assertTrue(ok)
        self.assertIsInstance(holder.get(), LoadableFake)
        exit_fn.assert_not_called()

    def test_final_failure_exits_with_code_1(self):
        holder = entry.ModelHolder()
        exit_fn = mock.Mock()
        with self.assertLogs("nas", "ERROR"):
            ok = entry.load_model([BrokenFake, BrokenFake], holder, exit_fn)
        self.assertFalse(ok)
        self.assertIsNone(holder.get())
        exit_fn.assert_called_once_with(1)

    def test_main_exits_1_when_loader_fails(self):
        exit_fn = mock.Mock()
        seen = {}

        def run(app, **kwargs):
            for t in threading.enumerate():
                if t.name == "model-loader":
                    t.join(5)
            seen["called"] = exit_fn.call_args

        with self.assertLogs("nas", "ERROR"):
            entry.main(env=self.env, run_server=run, exit_fn=exit_fn, embedder_factories=[BrokenFake])
        self.assertEqual(seen["called"], mock.call(1))

    def test_default_factories_use_configured_device_then_cpu(self):
        from nas.config import Settings

        made = []

        class Recorder:
            model_id = "rec"

            def __init__(self, model_dir, device_setting="auto"):
                made.append((str(model_dir), device_setting))

        settings = Settings.from_env({**self.env, "NAS_DEVICE": "cuda", "NAS_MODEL_DIR": "/m/dir"})
        with mock.patch.object(entry, "ClipEmbedder", Recorder):
            first, second = entry.default_factories(settings)
            first()
            second()
        self.assertEqual(made, [("/m/dir", "cuda"), ("/m/dir", "cpu")])

    def test_main_uses_default_factories_when_none_given(self):
        made = []

        class Recorder(LoadableFake):
            def __init__(self, model_dir, device_setting="auto"):
                super().__init__()
                made.append(device_setting)

        with mock.patch.object(entry, "ClipEmbedder", Recorder):
            entry.main(env={**self.env, "NAS_DEVICE": "cpu"}, run_server=mock.Mock(), exit_fn=mock.Mock())
        self.assertEqual(made[0], "cpu")

    def test_store_opened_with_model_id_before_model_loads(self):
        entry.main(env=self.env, run_server=mock.Mock(), exit_fn=mock.Mock(),
                   embedder_factories=[lambda: BrokenFake(model_id="fake-x")])
        import sqlite3

        conn = sqlite3.connect(Path(self.env["NAS_DATA_DIR"]) / "index.sqlite3")
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT value FROM meta WHERE key='model_id'").fetchone()[0], "fake-x")


if __name__ == "__main__":
    unittest.main()
