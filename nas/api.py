"""FastAPI app: search, photo list/detail, thumbnails and originals, static frontend."""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .credits import Credits
from .imaging import thumb_path
from .search import QueryError, search

log = logging.getLogger("nas.api")

ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
CONTENT_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
CACHE_VERSIONED = "private, max-age=86400, immutable"
CACHE_REVALIDATE = "no-cache"
DEFAULT_DIST = Path(__file__).resolve().parent.parent / "web" / "dist"


class SearchBody(BaseModel):
    q: str = ""


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _inside(real: str, root_real: str) -> bool:
    return real == root_real or real.startswith(root_real.rstrip(os.sep) + os.sep)


def open_photo_file(root, relpath: str):
    """Open a photo under root read-only, or None: it must stay inside root after
    resolving, and be a regular, non-symlink file."""
    joined = os.path.join(os.fspath(root), relpath)
    if not _inside(os.path.realpath(joined), os.path.realpath(root)):
        return None
    try:
        st = os.lstat(joined)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return None
        return os.open(joined, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None


def _iter_fd(fd: int, chunk: int = 1024 * 1024):
    try:
        while True:
            data = os.read(fd, chunk)
            if not data:
                return
            yield data
    finally:
        os.close(fd)


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    for item in header.split(","):
        item = item.strip()
        if item.startswith("W/"):
            item = item[2:]
        if item == etag or item == "*":
            return True
    return False


def create_app(settings, store, indexer, embedder_provider, credits=None, dist_dir=None) -> FastAPI:
    """embedder_provider() returns the loaded embedder, or None while the model is loading."""
    credits = credits if credits is not None else Credits(settings.credits_file)
    dist = Path(dist_dir) if dist_dir is not None else DEFAULT_DIST
    has_dist = (dist / "index.html").is_file()
    if not has_dist:
        log.warning("前端尚未建置（找不到 %s）", dist / "index.html")

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        return _error(exc.status_code, str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        return _error(422, "參數不正確")

    @app.post("/api/search")
    def api_search(body: SearchBody):
        try:
            return search(body.q, embedder_provider(), indexer.index, credits, settings.low_score_threshold)
        except QueryError as exc:
            return _error(400, str(exc))
        except Exception:
            log.exception("搜尋失敗")  # the query text is deliberately not logged
            return _error(500, "搜尋失敗，請稍後再試")

    @app.get("/api/status")
    def api_status():
        embedder = embedder_provider()
        status = indexer.status()
        return {
            "indexed": status["indexed"],
            "pending": status["pending"],
            "model_ready": embedder is not None,
            "device": getattr(embedder, "device", None) if embedder is not None else None,
            "embedded_since_start": status["embedded_since_start"],
        }

    @app.get("/api/photos")
    def api_photos():
        return store.list_photos()

    def _photo_or_404(photo_id: int) -> dict:
        photo = store.get_photo(photo_id)
        if photo is None:
            raise HTTPException(404, "找不到這張照片")
        return photo

    @app.get("/api/photos/{photo_id}")
    def api_photo(photo_id: int):
        photo = _photo_or_404(photo_id)
        credit = credits.lookup(photo["sha256"])
        return {
            "id": photo["id"], "path": photo["path"], "sha256": photo["sha256"],
            "width": photo["width"], "height": photo["height"],
            "author": credit["author"], "author_profile_url": credit["author_profile_url"],
            "license": credit["license"], "license_url": credit["license_url"],
            "source_url": credit["source_url"], "title": credit["title"],
        }

    def _cache_headers(photo: dict, v: str | None) -> dict:
        etag = f'"{photo["sha256"]}"'
        cache = CACHE_VERSIONED if v == photo["sha256"] else CACHE_REVALIDATE
        return {"ETag": etag, "Cache-Control": cache}

    @app.get("/api/photos/{photo_id}/thumb")
    def api_thumb(photo_id: int, request: Request, v: str | None = None):
        photo = _photo_or_404(photo_id)
        headers = _cache_headers(photo, v)
        if _etag_matches(request.headers.get("if-none-match"), headers["ETag"]):
            return Response(status_code=304, headers=headers)
        try:
            data = thumb_path(settings.thumbs_dir, photo["sha256"]).read_bytes()
        except OSError:
            raise HTTPException(404, "找不到縮圖") from None
        return Response(data, media_type="image/jpeg", headers=headers)

    @app.get("/api/photos/{photo_id}/full")
    def api_full(photo_id: int, request: Request, v: str | None = None):
        photo = _photo_or_404(photo_id)
        media_type = CONTENT_TYPES.get(photo["format"])
        if media_type is None:
            raise HTTPException(404, "找不到這張照片")
        headers = _cache_headers(photo, v)
        if _etag_matches(request.headers.get("if-none-match"), headers["ETag"]):
            return Response(status_code=304, headers=headers)
        fd = open_photo_file(settings.photo_dir, photo["path"])
        if fd is None:
            raise HTTPException(404, "找不到這張照片")
        headers["Content-Length"] = str(os.fstat(fd).st_size)
        return StreamingResponse(_iter_fd(fd), media_type=media_type, headers=headers)

    if has_dist:
        assets = dist / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")

        @app.get("/")
        def index_page():
            return FileResponse(dist / "index.html")
    else:
        @app.get("/")
        def index_missing():
            return PlainTextResponse("前端尚未建置", status_code=503)

    return app
