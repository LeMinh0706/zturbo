"""Local-only web server. Do not expose to the internet."""
import json
import logging
import os
import re
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from app.inference import BusyError, Generator, OUTPUT

ROOT = Path(__file__).resolve().parent.parent
engine = Generator()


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
        self.path = urlsplit(self.path).path
        if self.path == "/api/status":
            return self.respond(200, {"state": engine.state})
        if self.path == "/api/showcase":
            images = []
            if OUTPUT.is_dir():
                for path in OUTPUT.iterdir():
                    if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.png", path.name):
                        continue
                    try:
                        if path.is_file() and not path.is_symlink():
                            images.append({"url": f"/images/{path.name}", "created_at": path.stat().st_mtime})
                    except FileNotFoundError:
                        continue
            images.sort(key=lambda item: item["created_at"], reverse=True)
            return self.respond(200, {"images": images})
        files = {"/": (ROOT / "static/index.html", "text/html; charset=utf-8"),
                 "/showcase": (ROOT / "static/showcase.html", "text/html; charset=utf-8"),
                 "/showcase.js": (ROOT / "static/showcase.js", "text/javascript; charset=utf-8"),
                 "/showcase.css": (ROOT / "static/showcase.css", "text/css; charset=utf-8"),
                 "/app.js": (ROOT / "static/app.js", "text/javascript; charset=utf-8"),
                 "/style.css": (ROOT / "static/style.css", "text/css; charset=utf-8")}
        if self.path in files:
            path, kind = files[self.path]
        elif re.fullmatch(r"/images/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.png", self.path):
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
