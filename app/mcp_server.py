"""Remote MCP server that lets Claude generate images on this machine.

Tool calls are forwarded to the local web API (app.server), so the model is
loaded only once. Every MCP request requires an OAuth access token; the only
way to obtain one is to enter ZTURBO_MCP_PASSWORD on this server's login page.

Required settings (environment or the project's .env file):
  ZTURBO_MCP_PUBLIC_URL  public HTTPS origin, e.g. https://image-mcp.example.com
  ZTURBO_MCP_PASSWORD    login password, at least 12 characters
Optional:
  ZTURBO_MCP_PORT        loopback port to listen on (default 3067)
  ZTURBO_API             local web API (default http://127.0.0.1:7603)
  ZTURBO_MCP_STATE       OAuth state file (default .mcp-state/auth.json)
  ZTURBO_OUTPUT          generated images, for the /admini page (default outputs)
"""
import asyncio
import base64
import hashlib
import hmac
import html
import io
import json
import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Annotated
from urllib.parse import parse_qs, urlsplit

import httpx
from pydantic import Field
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from app.admin import add_admin_routes
from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError,
                                      RefreshToken, TokenError, construct_redirect_uri)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

ROOT = Path(__file__).resolve().parent.parent
SCOPE = "images"
ACCESS_TTL = 3600
REFRESH_TTL = 30 * 86400
CODE_TTL = 300
LOGIN_TTL = 600
MAX_CLIENTS = 100
MAX_FAILURES, FAILURE_WINDOW = 10, 900
IMAGE_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
log = logging.getLogger("zturbo.mcp")


def setting(name, default=None):
    """Read a setting from the environment, then from the Git-ignored .env file."""
    if name in os.environ:
        return os.environ[name]
    try:
        for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == name:
                return value.strip().strip("\"'")
    except FileNotFoundError:
        pass
    return default


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class PasswordAuthProvider:
    """OAuth 2.1 authorization server for a single owner who logs in with a password.

    Clients register dynamically. Access and refresh tokens are stored only as
    SHA-256 hashes in a JSON file so that clients stay signed in across restarts.
    """

    def __init__(self, public_url, password, state_path):
        self.public_url = public_url
        self.resource = f"{public_url}/mcp"
        self.password = digest(password)
        self.state_path = Path(state_path)
        self.lock = threading.Lock()
        self.pending = {}  # login request id -> (expires_at, client_id, AuthorizationParams)
        self.codes = {}  # authorization code -> AuthorizationCode
        self.failures = []
        try:
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.state = {}
        for key in ("clients", "access", "refresh"):
            self.state.setdefault(key, {})

    def save(self):
        now = time.time()
        for kind in ("access", "refresh"):
            self.state[kind] = {k: v for k, v in self.state[kind].items() if v["expires_at"] > now}
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(self.state, file)
        os.replace(temporary, self.state_path)

    # Client registration -------------------------------------------------
    async def get_client(self, client_id):
        data = self.state["clients"].get(client_id)
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def register_client(self, client_info):
        with self.lock:
            clients = self.state["clients"]
            clients[client_info.client_id] = client_info.model_dump(mode="json", exclude_none=True)
            if len(clients) > MAX_CLIENTS:
                oldest = sorted(clients, key=lambda c: clients[c].get("client_id_issued_at") or 0)
                for client_id in oldest[:len(clients) - MAX_CLIENTS]:
                    del clients[client_id]
            self.save()

    # Authorization -------------------------------------------------------
    async def authorize(self, client, params: AuthorizationParams):
        if params.resource and params.resource.rstrip("/") != self.resource:
            raise AuthorizeError(error="invalid_request", error_description="Unknown resource.")
        now = time.time()
        with self.lock:
            self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
            request_id = secrets.token_urlsafe(32)
            self.pending[request_id] = (now + LOGIN_TTL, client.client_id, params)
        return f"{self.public_url}/login?request={request_id}"

    def login_request(self, request_id):
        entry = self.pending.get(request_id or "")
        return entry if entry and entry[0] > time.time() else None

    def locked_out(self):
        now = time.time()
        self.failures = [t for t in self.failures if t > now - FAILURE_WINDOW]
        return len(self.failures) >= MAX_FAILURES

    def check_password(self, password):
        """Compare in constant time; the caller holds the lock. Shared by OAuth and /admini."""
        if self.locked_out():
            raise PermissionError("Too many failed attempts. Try again in 15 minutes.")
        if hmac.compare_digest(digest(password), self.password):
            return True
        self.failures.append(time.time())
        return False

    def complete_login(self, request_id, password):
        """Return the client redirect URL after a correct password, or None."""
        with self.lock:
            if not self.check_password(password):
                return None
            entry = self.pending.pop(request_id, None)
            if not entry or entry[0] <= time.time():
                raise LookupError("This sign-in request expired. Start again from Claude.")
            _, client_id, params = entry
            code = secrets.token_urlsafe(32)
            self.codes[code] = AuthorizationCode(
                code=code, scopes=params.scopes or [SCOPE], expires_at=time.time() + CODE_TTL,
                client_id=client_id, code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                resource=self.resource, subject="owner")
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    async def load_authorization_code(self, client, authorization_code):
        code = self.codes.get(authorization_code)
        if code and code.client_id == client.client_id and code.expires_at > time.time():
            return code
        return None

    async def exchange_authorization_code(self, client, authorization_code):
        with self.lock:
            if self.codes.pop(authorization_code.code, None) is None:
                raise TokenError(error="invalid_grant", error_description="Authorization code already used.")
            return self.issue(client.client_id, authorization_code.scopes, secrets.token_hex(16))

    # Tokens ----------------------------------------------------------------
    def issue(self, client_id, scopes, family):
        """Create an access and refresh token pair; the caller holds the lock."""
        access, refresh, now = secrets.token_urlsafe(32), secrets.token_urlsafe(48), int(time.time())
        record = {"client_id": client_id, "scopes": scopes, "family": family}
        self.state["access"][digest(access)] = {**record, "expires_at": now + ACCESS_TTL}
        self.state["refresh"][digest(refresh)] = {**record, "expires_at": now + REFRESH_TTL}
        self.save()
        return OAuthToken(access_token=access, expires_in=ACCESS_TTL, scope=" ".join(scopes), refresh_token=refresh)

    def revoke_family(self, family):
        for kind in ("access", "refresh"):
            self.state[kind] = {k: v for k, v in self.state[kind].items() if v["family"] != family}

    async def load_refresh_token(self, client, refresh_token):
        record = self.state["refresh"].get(digest(refresh_token))
        if record and record["client_id"] == client.client_id and record["expires_at"] > time.time():
            return RefreshToken(token=refresh_token, client_id=record["client_id"], scopes=record["scopes"],
                                expires_at=record["expires_at"], resource=self.resource, subject="owner")
        return None

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        with self.lock:
            record = self.state["refresh"].pop(digest(refresh_token.token), None)
            if record is None:
                raise TokenError(error="invalid_grant", error_description="Refresh token already used.")
            if not set(scopes or []) <= set(record["scopes"]):
                raise TokenError(error="invalid_scope", error_description="Requested scope was not granted.")
            # Rotate: the old access token of this sign-in stops working too.
            self.revoke_family(record["family"])
            return self.issue(client.client_id, scopes or record["scopes"], record["family"])

    async def load_access_token(self, token):
        record = self.state["access"].get(digest(token))
        if record and record["expires_at"] > time.time():
            return AccessToken(token=token, client_id=record["client_id"], scopes=record["scopes"],
                               expires_at=record["expires_at"], resource=self.resource, subject="owner")
        return None

    async def revoke_token(self, token):
        with self.lock:
            key = digest(token.token)
            record = self.state["access"].get(key) or self.state["refresh"].get(key)
            if record:
                self.revoke_family(record["family"])
                self.save()


LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Sign in · Z-Image</title>
<style>body{{font-family:system-ui,sans-serif;background:#f4f3ec;color:#283829;display:grid;place-items:center;min-height:100vh;margin:0}}
form{{background:#fff;padding:32px;border:1px solid #e1e7dc;width:min(360px,90vw)}}h1{{font-size:20px;margin:0 0 8px}}
p{{color:#6f7d69;font-size:14px;line-height:1.5}}input{{width:100%;box-sizing:border-box;padding:10px;margin:8px 0 16px;border:1px solid #d5ddcf}}
button{{width:100%;padding:11px;background:#748d65;color:#fff;border:0;cursor:pointer}}.error{{color:#b04a3a}}</style></head>
<body><form method="post" action="/login"><h1>Z-Image image generation</h1>
<p><strong>{client}</strong> wants to generate images on this machine. It will be sent back to <strong>{target}</strong>.</p>
<p class="error">{error}</p><input type="hidden" name="request" value="{request}">
<label for="password">Password</label><input id="password" name="password" type="password" autocomplete="current-password" required autofocus>
<button type="submit">Allow</button></form></body></html>"""
PAGE_HEADERS = {"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"}


def create_server(public_url, password, state_path, api_url, preview_size=1024, output_dir=None):
    provider = PasswordAuthProvider(public_url, password, state_path)
    mcp = MCPServer(
        name="zturbo-images",
        instructions="Generates images with Z-Image-Turbo on the owner's GPU. One image per call; "
                     "calls are queued behind other generations and take roughly 15-40 seconds.",
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=public_url, resource_server_url=f"{public_url}/mcp", validate_token_resource=True,
            required_scopes=[SCOPE], revocation_options=RevocationOptions(enabled=True),
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE])))

    async def login_page(request_id, error="", status=200):
        entry = provider.login_request(request_id)
        if not entry:
            return HTMLResponse("This sign-in request expired. Start again from Claude.", 400, headers=PAGE_HEADERS)
        client = await provider.get_client(entry[1])
        name = (client.client_name if client else None) or "An MCP client"
        page = LOGIN_PAGE.format(client=html.escape(name), target=html.escape(urlsplit(str(entry[2].redirect_uri)).netloc),
                                 request=html.escape(request_id), error=html.escape(error))
        return HTMLResponse(page, status, headers=PAGE_HEADERS)

    @mcp.custom_route("/login", methods=["GET", "POST"], include_in_schema=False)
    async def login(request: Request):
        if request.method == "GET":
            return await login_page(request.query_params.get("request", ""))
        body = await request.body()
        if len(body) > 4096:
            return PlainTextResponse("Request too large.", 413)
        form = parse_qs(body.decode("utf-8", "replace"))
        request_id, password = form.get("request", [""])[0], form.get("password", [""])[0]
        try:
            target = provider.complete_login(request_id, password)
        except PermissionError as exc:
            return await login_page(request_id, str(exc), 429)
        except LookupError as exc:
            return HTMLResponse(html.escape(str(exc)), 400, headers=PAGE_HEADERS)
        if target is None:
            log.warning("Failed MCP sign-in attempt")
            return await login_page(request_id, "Incorrect password.", 401)
        return RedirectResponse(target, 302, headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/healthz", methods=["GET"], include_in_schema=False)
    async def healthz(request: Request):
        return PlainTextResponse("ok")

    def preview(png, width, height):
        from PIL import Image as PILImage
        with PILImage.open(io.BytesIO(png)) as image:
            image = image.convert("RGB")
            image.thumbnail((preview_size, preview_size))
            out = io.BytesIO()
            image.save(out, "JPEG", quality=85)
            return out.getvalue()

    def as_source(png, width, height):
        from PIL import Image as PILImage
        with PILImage.open(io.BytesIO(png)) as image:
            image = image.convert("RGB").resize((width, height), PILImage.LANCZOS)
            out = io.BytesIO()
            image.save(out, "PNG")
            return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()

    @mcp.tool()
    async def generate_image(
        prompt: Annotated[str, Field(description="Detailed description of the image: subject, setting, style, lighting, composition. English works best. 1-4000 characters.")],
        width: Annotated[int, Field(description="Width in pixels: 512-1024, multiple of 32.")] = 1024,
        height: Annotated[int, Field(description="Height in pixels: 512-1024, multiple of 32.")] = 1024,
        seed: Annotated[int | str | None, Field(description="Optional seed (integer or text) to reproduce a result. Omit for a random image.")] = None,
        source_image_id: Annotated[str | None, Field(description="Optional image_id of an earlier result to redraw (image-to-image), e.g. to restyle it or make a variation.")] = None,
        strength: Annotated[float | None, Field(description="With source_image_id only: how much to change, 0.2 (keep almost everything) to 1.0 (keep only rough colors). Default 0.6.")] = None,
    ) -> list:
        """Generate one image with Z-Image-Turbo on the owner's local GPU and return a preview.

        The result includes image_id and the actual seed. Pass image_id as source_image_id
        in a later call to redraw that image.
        """
        payload = {"prompt": prompt, "width": width, "height": height, "seed": seed}
        async with httpx.AsyncClient(base_url=api_url, timeout=httpx.Timeout(10, read=300)) as client:
            if source_image_id is not None:
                if not IMAGE_ID.fullmatch(source_image_id):
                    raise ToolError("source_image_id must be an image_id returned by generate_image.")
                response = await client.get(f"/images/{source_image_id}.png")
                if response.status_code != 200:
                    raise ToolError("No image with that source_image_id exists on the server.")
                if type(width) is not int or type(height) is not int or not (512 <= width <= 1024 and 512 <= height <= 1024):
                    raise ToolError("Width and height must be between 512 and 1024 and divisible by 32.")
                payload["image"] = await asyncio.to_thread(as_source, response.content, width, height)
                payload["strength"] = 0.6 if strength is None else strength
            elif strength is not None:
                raise ToolError("strength is only used together with source_image_id.")
            # Wait briefly if the GPU is busy; keep the call well under proxy timeouts.
            deadline = time.monotonic() + 45
            while True:
                try:
                    response = await client.post("/api/generate", json=payload)
                except httpx.HTTPError as exc:
                    raise ToolError("The image server is not reachable. Make sure it is running.") from exc
                if response.status_code != 409 or time.monotonic() > deadline:
                    break
                await asyncio.sleep(3)
            try:
                data = response.json()
            except ValueError:
                data = {}
            if response.status_code != 200:
                raise ToolError(data.get("error") or f"Image generation failed (HTTP {response.status_code}).")
            image = await client.get(data["url"])
            if image.status_code != 200:
                raise ToolError("The image was generated but could not be read back.")
        jpeg = await asyncio.to_thread(preview, image.content, data["width"], data["height"])
        meta = {key: data[key] for key in ("image_id", "seed", "width", "height", "elapsed_ms")}
        meta["note"] = "The preview is a JPEG; the full-resolution PNG is kept on the server."
        return [Image(data=jpeg, format="jpeg"), json.dumps(meta)]

    add_admin_routes(mcp, provider, Path(output_dir) if output_dir else ROOT / "outputs", public_url)
    return mcp, provider


def main():
    logging.basicConfig(level=logging.INFO)
    public_url = (setting("ZTURBO_MCP_PUBLIC_URL") or "").rstrip("/")
    password = setting("ZTURBO_MCP_PASSWORD") or ""
    parts = urlsplit(public_url)
    local = parts.hostname in ("localhost", "127.0.0.1")
    if parts.scheme not in ("https", "http") or (parts.scheme == "http" and not local) or not parts.netloc or parts.path:
        raise SystemExit("Set ZTURBO_MCP_PUBLIC_URL to the public HTTPS origin, e.g. https://image-mcp.example.com")
    if len(password) < 12:
        raise SystemExit("Set ZTURBO_MCP_PASSWORD to a password of at least 12 characters.")
    port = int(setting("ZTURBO_MCP_PORT", "3067"))
    state = setting("ZTURBO_MCP_STATE", str(ROOT / ".mcp-state" / "auth.json"))
    mcp, provider = create_server(public_url, password, state, setting("ZTURBO_API", "http://127.0.0.1:7603"),
                                  output_dir=setting("ZTURBO_OUTPUT", str(ROOT / "outputs")))
    try:
        provider.save()  # Fail now, not when a client first registers.
    except OSError as exc:
        raise SystemExit(f"Cannot write the OAuth state file {state}: {exc.strerror}. "
                         f"Make its folder writable by uid {os.getuid()}.") from exc
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[parts.netloc, f"127.0.0.1:{port}", f"localhost:{port}"],
        allowed_origins=[f"{parts.scheme}://{parts.netloc}"])
    print(f"MCP endpoint: {public_url}/mcp (listening on 127.0.0.1:{port})", flush=True)
    mcp.run("streamable-http", host="127.0.0.1", port=port, stateless_http=True, json_response=True,
            transport_security=security)


if __name__ == "__main__":
    main()
