"""Service entry point: python -m nas."""

from __future__ import annotations

import logging
import os
import sys
import threading

import uvicorn

from .api import create_app
from .config import Settings
from .embedder import ClipEmbedder
from .indexer import Indexer
from .store import Store

log = logging.getLogger("nas")

HOST = "127.0.0.1"


class ModelHolder:
    """Shared between the loader thread (writer) and the API / indexer (readers)."""

    def __init__(self) -> None:
        self.embedder = None

    def get(self):
        return self.embedder


def load_model(factories, holder: ModelHolder, exit_fn) -> bool:
    """Try each factory in turn (e.g. configured device, then CPU). If all fail, exit_fn(1)."""
    for attempt, factory in enumerate(factories, start=1):
        try:
            embedder = factory()
            embedder.load()
        except Exception:
            log.exception("模型載入失敗（第 %d 次）", attempt)
            continue
        holder.embedder = embedder
        log.info("模型已載入")
        return True
    log.error("模型載入最終失敗，結束程式交給 systemd 重啟")
    exit_fn(1)
    return False


def default_factories(settings):
    """First try the configured device; the retry is forced onto the CPU."""
    return [
        lambda: ClipEmbedder(settings.model_dir, settings.device),
        lambda: ClipEmbedder(settings.model_dir, "cpu"),
    ]


def main(argv=None, env=None, run_server=None, exit_fn=None, embedder_factories=None) -> int:
    logging.basicConfig(stream=sys.stdout, level=logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s", force=True)
    settings = Settings.from_env(env)
    run_server = run_server or uvicorn.run
    exit_fn = exit_fn or os._exit
    if embedder_factories is None:
        embedder_factories = default_factories(settings)
    # model_id comes from settings, not from the loaded model, so the index can open at once
    model_id = embedder_factories[0]().model_id

    store = Store.open(settings.db_path, model_id)
    holder = ModelHolder()
    indexer = Indexer(settings, store, holder.get)
    stop = threading.Event()
    loader = threading.Thread(target=load_model, args=(embedder_factories, holder, exit_fn),
                              name="model-loader", daemon=True)
    worker = threading.Thread(target=indexer.run_forever, args=(stop,), name="indexer", daemon=True)
    loader.start()
    worker.start()
    app = create_app(settings, store, indexer, holder.get)
    log.info("listening on %s:%d", HOST, settings.port)
    try:
        run_server(app, host=HOST, port=settings.port, server_header=False, proxy_headers=False)
    finally:
        stop.set()
        worker.join(timeout=5)
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
