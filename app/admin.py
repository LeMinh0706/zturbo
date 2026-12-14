"""Password-protected /admini page on the public MCP host: browse and delete generated images.

Sign-in uses ZTURBO_MCP_PASSWORD and shares the OAuth login's lockout. Sessions are
random tokens kept in memory (hashed) behind an HttpOnly, SameSite=Strict cookie, and
every state-changing request must come from the same origin.
"""
import asyncio
import hashlib
import html
import io
import json
import secrets
import threading
import time
from urllib.parse import parse_qs

from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from app.gallery import IMAGE_NAME, list_page

COOKIE = "ztb_admin"
SESSION_TTL = 12 * 3600
THUMB_SIZE = 480


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


LOGIN = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Admin · Z-Image</title>
<style nonce="{nonce}">body{{font-family:system-ui,sans-serif;background:#f4f3ec;color:#283829;display:grid;place-items:center;min-height:100vh;margin:0}}
form{{background:#fff;padding:32px;border:1px solid #e1e7dc;width:min(340px,90vw)}}h1{{font-size:20px;margin:0 0 16px}}
input{{width:100%;box-sizing:border-box;padding:10px;margin:8px 0 16px;border:1px solid #d5ddcf}}
button{{width:100%;padding:11px;background:#748d65;color:#fff;border:0;cursor:pointer}}.error{{color:#b04a3a;font-size:14px}}</style></head>
<body><form method="post" action="/admini/login"><h1>Z-Image admin</h1><p class="error">{error}</p>
<label for="password">Password</label><input id="password" name="password" type="password" autocomplete="current-password" required autofocus>
<button type="submit">Sign in</button></form></body></html>"""

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Admin · Z-Image</title>
<style nonce="{nonce}">
*{{box-sizing:border-box}}body{{font-family:system-ui,sans-serif;background:#f4f3ec;color:#283829;margin:0}}
header{{position:sticky;top:0;z-index:2;background:#f4f3ecf2;border-bottom:1px solid #dfe3d6;padding:14px 24px;display:flex;gap:12px;align-items:center;flex-wrap:wrap}}
h1{{font-size:18px;margin:0 auto 0 0}}#count{{color:#7d8b76;font-size:13px}}
button{{font:inherit;font-size:13px;padding:8px 14px;border:1px solid #d5ddcf;background:#fff;color:#4d6044;cursor:pointer}}
button:disabled{{opacity:.5;cursor:default}}#delete{{background:#b04a3a;border-color:#b04a3a;color:#fff}}
main{{padding:24px;display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:18px}}
figure{{margin:0;background:#fff;border:2px solid transparent;position:relative}}figure.selected{{border-color:#b04a3a}}
figure img{{display:block;width:100%;height:auto;background:#e9eee4;cursor:pointer}}
figcaption{{display:flex;align-items:center;gap:8px;padding:8px 10px;font-size:12px;color:#7d8b76}}
figcaption a{{margin-left:auto;color:#4d6044}}figcaption .remove{{padding:2px 8px;font-size:12px;color:#b04a3a;border-color:#ecd2cc}}
#more{{grid-column:1/-1;justify-self:center;margin:12px 0 32px}}#more[hidden],#empty[hidden]{{display:none}}
#empty{{grid-column:1/-1;text-align:center;color:#7d8b76;padding:80px 0}}#error{{color:#b04a3a;padding:0 24px}}
</style></head><body>
<header><h1>Z-Image admin</h1><span id="count">Loading…</span>
<button id="select-all" type="button">Select loaded</button><button id="clear" type="button" disabled>Clear</button>
<button id="delete" type="button" disabled>Delete selected</button>
<form method="post" action="/admini/logout"><button type="submit">Sign out</button></form></header>
<p id="error" role="alert"></p>
<main id="grid"><p id="empty" hidden>No images.</p><button id="more" type="button" hidden>Load more</button></main>
<script nonce="{nonce}">
const grid = document.getElementById('grid'), more = document.getElementById('more'), selected = new Set();
let cursor = null, done = false, loading = false, total = 0;
const $ = id => document.getElementById(id);
function refresh() {{
  $('count').textContent = `${{total}} image${{total === 1 ? '' : 's'}}` + (selected.size ? ` · ${{selected.size}} selected` : '');
  $('delete').disabled = $('clear').disabled = !selected.size;
  $('empty').hidden = grid.querySelectorAll('figure').length > 0;
}}
function toggle(card, id) {{
  if (selected.has(id)) selected.delete(id); else selected.add(id);
  card.classList.toggle('selected', selected.has(id)); card.querySelector('input').checked = selected.has(id); refresh();
}}
function addCard(item) {{
  const id = item.url.split('/').pop().replace('.png', '');
  const card = document.createElement('figure'); card.dataset.id = id;
  const img = document.createElement('img'); img.src = `/admini/thumbs/${{id}}.jpg`; img.loading = 'lazy'; img.alt = 'Generated image';
  if (item.width && item.height) {{ img.width = item.width; img.height = item.height; }}
  img.addEventListener('click', () => toggle(card, id));
  const cap = document.createElement('figcaption');
  const box = document.createElement('input'); box.type = 'checkbox'; box.setAttribute('aria-label', 'Select image');
  box.addEventListener('change', () => toggle(card, id));
  const date = document.createElement('span'); date.textContent = new Date(item.created_at * 1000).toLocaleString();
  const open = document.createElement('a'); open.href = item.url; open.target = '_blank'; open.rel = 'noopener'; open.textContent = 'Open';
  const remove = document.createElement('button'); remove.type = 'button'; remove.className = 'remove'; remove.textContent = 'Delete';
  remove.addEventListener('click', () => remove_ids([id]));
  cap.append(box, date, open, remove); card.append(img, cap); grid.insertBefore(card, $('empty'));
}}
async function api(path, options) {{
  const response = await fetch(path, options);
  if (response.status === 401) {{ location.reload(); throw new Error('Signed out.'); }}
  const data = await response.json().catch(() => ({{}}));
  if (!response.ok) throw new Error(data.error || 'Request failed.');
  return data;
}}
async function load() {{
  if (loading || done) return;
  loading = true; more.disabled = true; $('error').textContent = '';
  try {{
    const params = new URLSearchParams({{limit: 40}}); if (cursor) params.set('cursor', cursor);
    const data = await api(`/admini/api/images?${{params}}`);
    data.images.forEach(addCard); total = data.total; cursor = data.next_cursor; done = !cursor;
  }} catch (error) {{ $('error').textContent = error.message; }}
  finally {{ loading = false; more.disabled = false; more.hidden = done; refresh(); }}
  if (!done && !$('error').textContent && more.getBoundingClientRect().top < innerHeight + 600) requestAnimationFrame(load);
}}
async function remove_ids(ids) {{
  if (!ids.length || !confirm(`Delete ${{ids.length}} image${{ids.length === 1 ? '' : 's'}} permanently?`)) return;
  $('error').textContent = '';
  try {{
    const data = await api('/admini/api/delete', {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{ids}})}});
    for (const id of ids) {{ grid.querySelector(`figure[data-id="${{id}}"]`)?.remove(); selected.delete(id); }}
    total = Math.max(0, total - data.deleted); refresh();
  }} catch (error) {{ $('error').textContent = error.message; }}
}}
$('delete').addEventListener('click', () => remove_ids([...selected]));
$('clear').addEventListener('click', () => {{ selected.clear(); grid.querySelectorAll('figure').forEach(c => {{ c.classList.remove('selected'); c.querySelector('input').checked = false; }}); refresh(); }});
$('select-all').addEventListener('click', () => {{ grid.querySelectorAll('figure').forEach(c => {{ selected.add(c.dataset.id); c.classList.add('selected'); c.querySelector('input').checked = true; }}); refresh(); }});
more.addEventListener('click', load);
new IntersectionObserver(e => {{ if (e.some(x => x.isIntersecting)) load(); }}, {{rootMargin: '600px'}}).observe(more);
load();
</script></body></html>"""


def add_admin_routes(mcp, provider, output_dir, public_url):
    origin = public_url.rstrip("/")
    secure = origin.startswith("https://")
    sessions = {}  # sha256(token) -> expires_at
    lock = threading.Lock()

    def signed_in(request):
        token = request.cookies.get(COOKIE)
        if not token:
            return False
        with lock:
            expires = sessions.get(digest(token))
            if expires and expires > time.time():
                return True
            sessions.pop(digest(token), None)
        return False

    def same_origin(request):
        return request.headers.get("origin") == origin

    def page(template, status=200, **values):
        nonce = secrets.token_urlsafe(16)
        csp = (f"default-src 'none'; img-src 'self'; connect-src 'self'; style-src 'nonce-{nonce}'; "
               f"script-src 'nonce-{nonce}'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        body = template.format(nonce=nonce, **values)
        return HTMLResponse(body, status, headers={
            "Content-Security-Policy": csp, "Cache-Control": "no-store", "X-Frame-Options": "DENY",
            "Referrer-Policy": "same-origin", "X-Content-Type-Options": "nosniff"})

    def denied():
        return JSONResponse({"error": "Sign in again."}, 401, headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/admini", methods=["GET"], include_in_schema=False)
    async def admin_home(request: Request):
        return page(PAGE) if signed_in(request) else page(LOGIN, error="")

    @mcp.custom_route("/admini/login", methods=["POST"], include_in_schema=False)
    async def admin_login(request: Request):
        if not same_origin(request):
            return Response("Forbidden.", 403)
        body = await request.body()
        password = parse_qs(body.decode("utf-8", "replace")).get("password", [""])[0] if len(body) <= 4096 else ""
        try:
            with provider.lock:
                ok = provider.check_password(password)
        except PermissionError as exc:
            return page(LOGIN, 429, error=html.escape(str(exc)))
        if not ok:
            return page(LOGIN, 401, error="Incorrect password.")
        token = secrets.token_urlsafe(32)
        now = time.time()
        with lock:
            for key in [k for k, v in sessions.items() if v <= now]:
                del sessions[key]
            sessions[digest(token)] = now + SESSION_TTL
        response = RedirectResponse("/admini", 303)
        response.set_cookie(COOKIE, token, max_age=SESSION_TTL, path="/admini", secure=secure,
                            httponly=True, samesite="strict")
        return response

    @mcp.custom_route("/admini/logout", methods=["POST"], include_in_schema=False)
    async def admin_logout(request: Request):
        if not same_origin(request):
            return Response("Forbidden.", 403)
        token = request.cookies.get(COOKIE)
        if token:
            with lock:
                sessions.pop(digest(token), None)
        response = RedirectResponse("/admini", 303)
        response.delete_cookie(COOKIE, path="/admini", secure=secure, httponly=True, samesite="strict")
        return response

    @mcp.custom_route("/admini/api/images", methods=["GET"], include_in_schema=False)
    async def admin_images(request: Request):
        if not signed_in(request):
            return denied()
        try:
            data = list_page(output_dir, parse_qs(request.url.query), url_prefix="/admini/images/")
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/admini/images/{name}", methods=["GET"], include_in_schema=False)
    async def admin_image(request: Request):
        name = request.path_params["name"]
        if not signed_in(request):
            return denied()
        path = output_dir / name
        if not IMAGE_NAME.fullmatch(name) or not path.is_file():
            return Response("Not found.", 404)
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})

    def thumbnail(path):
        from PIL import Image
        with Image.open(path) as image:
            image = image.convert("RGB")
            image.thumbnail((THUMB_SIZE, THUMB_SIZE))
            out = io.BytesIO()
            image.save(out, "JPEG", quality=82)
            return out.getvalue()

    @mcp.custom_route("/admini/thumbs/{name}", methods=["GET"], include_in_schema=False)
    async def admin_thumb(request: Request):
        name = request.path_params["name"]
        if not signed_in(request):
            return denied()
        png = name[:-4] + ".png" if name.endswith(".jpg") else ""
        path = output_dir / png
        if not IMAGE_NAME.fullmatch(png) or not path.is_file():
            return Response("Not found.", 404)
        try:
            data = await asyncio.to_thread(thumbnail, path)
        except (OSError, ValueError):
            return Response("Not found.", 404)
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

    @mcp.custom_route("/admini/api/delete", methods=["POST"], include_in_schema=False)
    async def admin_delete(request: Request):
        if not signed_in(request):
            return denied()
        if not same_origin(request):
            return JSONResponse({"error": "Forbidden."}, 403)
        try:
            ids = json.loads(await request.body()).get("ids")
        except (ValueError, AttributeError):
            ids = None
        if not isinstance(ids, list) or not 1 <= len(ids) <= 200 or not all(
                isinstance(i, str) and IMAGE_NAME.fullmatch(i + ".png") for i in ids):
            return JSONResponse({"error": "Send ids: a list of 1 to 200 image ids."}, 400)
        deleted = 0
        for image_id in set(ids):
            try:
                (output_dir / f"{image_id}.png").unlink()
                deleted += 1
            except FileNotFoundError:
                continue
        return JSONResponse({"deleted": deleted}, headers={"Cache-Control": "no-store"})
