"""Local-only web server. Do not expose to the internet."""
import json
import logging
import os
import re
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from app.inference import BusyError, Generator, OUTPUT, StorageError

ROOT = Path(__file__).resolve().parent.parent
engine = Generator()
IMAGE_NAME = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.png")


def png_size(path):
    """Read width and height from the PNG header so the gallery can reserve space."""
    try:
        with open(path, "rb") as file:
            header = file.read(24)
    except OSError:
        return {}
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        return {}
    return {"width": int.from_bytes(header[16:20], "big"), "height": int.from_bytes(header[20:24], "big")}


def showcase_page(query):
    """Return one page of generated images, newest first.

    The cursor is the (mtime_ns, name) of the last image already shown, so
    images generated while someone is browsing do not shift later pages.
    """
    limit = query.get("limit", ["20"])[-1]
    if not re.fullmatch(r"[0-9]{1,3}", limit) or not 1 <= int(limit) <= 100:
        raise ValueError("limit must be between 1 and 100.")
    limit = int(limit)
    cursor = query.get("cursor", [None])[-1]
    if cursor is not None:
        mtime, _, name = cursor.partition("_")
        if not re.fullmatch(r"[0-9]{1,20}", mtime) or not IMAGE_NAME.fullmatch(name):
            raise ValueError("Invalid cursor.")
        cursor = (int(mtime), name)
    entries = []
    if OUTPUT.is_dir():
        with os.scandir(OUTPUT) as scan:
            for entry in scan:
                if not IMAGE_NAME.fullmatch(entry.name):
                    continue
                try:
                    if entry.is_file(follow_symlinks=False):
                        entries.append((entry.stat(follow_symlinks=False).st_mtime_ns, entry.name))
                except FileNotFoundError:
                    continue
    entries.sort(reverse=True)
    total = len(entries)
    if cursor is not None:
        entries = [entry for entry in entries if entry < cursor]
    page = entries[:limit]
    return {"images": [{"url": f"/images/{name}", "created_at": mtime / 1e9, **png_size(OUTPUT / name)}
                       for mtime, name in page],
            "total": total,
            "next_cursor": f"{page[-1][0]}_{page[-1][1]}" if len(entries) > limit else None}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # Omit query strings and client addresses from request logs.
        if urlsplit(self.path).path != "/api/status":
            logging.info("%s %s", self.command, urlsplit(self.path).path)

    def respond(self, status, body, content_type="application/json; charset=utf-8"):
        if isinstance(body, dict):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parts = urlsplit(self.path)
        self.path = parts.path
        if self.path == "/api/status":
            return self.respond(200, {"state": engine.state})
        if self.path == "/api/showcase":
            try:
                return self.respond(200, showcase_page(parse_qs(parts.query)))
            except ValueError as exc:
                return self.respond(400, {"error": str(exc)})
        files = {"/": (ROOT / "static/index.html", "text/html; charset=utf-8"),
                 "/showcase": (ROOT / "static/showcase.html", "text/html; charset=utf-8"),
                 "/showcase.js": (ROOT / "static/showcase.js", "text/javascript; charset=utf-8"),
                 "/showcase.css": (ROOT / "static/showcase.css", "text/css; charset=utf-8"),
                 "/app.js": (ROOT / "static/app.js", "text/javascript; charset=utf-8"),
                 "/style.css": (ROOT / "static/style.css", "text/css; charset=utf-8")}
        if self.path in files:
            path, kind = files[self.path]
        elif self.path.startswith("/images/") and IMAGE_NAME.fullmatch(self.path[len("/images/"):]):
            path, kind = OUTPUT / self.path.rsplit("/", 1)[-1], "image/png"
        else:
            return self.respond(404, {"error": "Not found."})
        try:
            self.respond(200, path.read_bytes(), kind)
        except FileNotFoundError:
            self.respond(404, {"error": "Not found."})

    def do_POST(self):
        if self.path != "/api/generate":
            return self.respond(404, {"error": "Not found."})
        # Limit browser cross-origin requests even when another local site is open.
        origin = self.headers.get("Origin")
        allowed_origins = {"http://127.0.0.1:7603", "http://localhost:7603"}
        configured = os.environ.get("ZTURBO_ALLOWED_ORIGINS")
        if configured is None:
            # Optional local config is ignored by Git and contains no code to execute.
            try:
                lines = (ROOT / ".env").read_text(encoding="utf-8").splitlines()
                configured = next((line.partition("=")[2].strip().strip("\"'") for line in lines
                                   if line.partition("=")[0].strip() == "ZTURBO_ALLOWED_ORIGINS"), "")
            except FileNotFoundError:
                configured = ""
        allowed_origins.update(value.strip() for value in configured.split(",") if value.strip())
        if origin and origin not in allowed_origins:
            return self.respond(403, {"error": "Origin not allowed. Open the app at http://127.0.0.1:7603, or configure ZTURBO_ALLOWED_ORIGINS for a trusted origin."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 16_000_000:
                raise ValueError("Invalid or oversized request.")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict) or set(data) - {"prompt", "width", "height", "seed", "image", "mask", "strength"}:
                raise ValueError("Invalid request.")
            result = engine.generate(**data)
            self.respond(200, result)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self.respond(400, {"error": str(exc)})
        except BusyError as exc:
            self.respond(409, {"error": str(exc)})
        except StorageError as exc:
            logging.error("%s", exc)
            self.respond(503, {"error": str(exc)})
        except Exception:
            logging.exception("Inference failed")
            self.respond(503, {"error": "Image generation failed. Check the GPU, driver, memory, and server logs."})


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    server = ThreadingHTTPServer(("127.0.0.1", 7603), Handler)
    def stop_server(signum, frame):
        # shutdown() must run outside the serve_forever thread.
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop_server)
    print("Open http://127.0.0.1:7603", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
