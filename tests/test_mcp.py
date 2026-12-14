import base64
import hashlib
import json
import secrets
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from starlette.testclient import TestClient

from app.mcp_server import create_server
from mcp.server.transport_security import TransportSecuritySettings

BASE = "http://localhost:3067"
PASSWORD = "correct horse battery"
REDIRECT = "http://localhost:9999/callback"
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}


class McpOAuthTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.state = Path(self.directory.name) / "auth.json"
        mcp, self.provider = create_server(BASE, PASSWORD, self.state, "http://127.0.0.1:1")
        app = mcp.streamable_http_app(stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=["localhost:3067"], allowed_origins=[BASE]))
        self.client = TestClient(app, base_url=BASE, follow_redirects=False)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.directory.cleanup()

    def sign_in(self, password=PASSWORD):
        response = self.client.post("/register", json={
            "redirect_uris": [REDIRECT], "client_name": "<Claude>", "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]})
        self.assertEqual(response.status_code, 201)
        client_id = response.json()["client_id"]
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        response = self.client.get("/authorize", params={
            "response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT, "state": "s1",
            "code_challenge": challenge, "code_challenge_method": "S256", "resource": BASE + "/mcp"})
        self.assertEqual(response.status_code, 302)
        request_id = parse_qs(urlsplit(response.headers["location"]).query)["request"][0]
        page = self.client.get("/login", params={"request": request_id})
        self.assertIn("&lt;Claude&gt;", page.text)
        self.assertEqual(page.headers["x-frame-options"], "DENY")
        response = self.client.post("/login", data={"request": request_id, "password": password})
        if response.status_code != 302:
            return response, None
        query = parse_qs(urlsplit(response.headers["location"]).query)
        self.assertEqual(query["state"], ["s1"])
        response = self.client.post("/token", data={
            "grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": REDIRECT,
            "client_id": client_id, "code_verifier": verifier, "resource": BASE + "/mcp"})
        self.assertEqual(response.status_code, 200)
        return response.json(), client_id

    def mcp(self, token, body):
        return self.client.post("/mcp", json=body, headers={**HEADERS, "Authorization": f"Bearer {token}"})

    def test_requires_token(self):
        response = self.client.post("/mcp", json=INIT, headers=HEADERS)
        self.assertEqual(response.status_code, 401)
        self.assertIn("resource_metadata", response.headers["www-authenticate"])
        self.assertEqual(self.mcp("invalid", INIT).status_code, 401)

    def test_wrong_password_and_lockout(self):
        response, _ = self.sign_in("wrong password")
        self.assertEqual(response.status_code, 401)
        self.provider.failures = [9e18] * 10
        response, _ = self.sign_in()
        self.assertEqual(response.status_code, 429)

    def test_sign_in_lists_tool_and_validates_arguments(self):
        tokens, _ = self.sign_in()
        self.assertEqual(self.mcp(tokens["access_token"], INIT).status_code, 200)
        tools = self.mcp(tokens["access_token"], {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).json()["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools], ["generate_image"])
        result = self.mcp(tokens["access_token"], {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "generate_image", "arguments": {"prompt": "test", "strength": 0.5}}}).json()["result"]
        self.assertTrue(result["isError"])
        self.assertIn("source_image_id", result["content"][0]["text"])
        response = self.client.post("/mcp", json=INIT, headers={
            **HEADERS, "Authorization": f"Bearer {tokens['access_token']}", "Origin": "https://evil.example"})
        self.assertEqual(response.status_code, 403)

    def test_refresh_rotates_tokens_and_state_holds_only_hashes(self):
        tokens, client_id = self.sign_in()
        refresh = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id}
        response = self.client.post("/token", data=refresh)
        self.assertEqual(response.status_code, 200)
        new = response.json()
        self.assertEqual(self.mcp(tokens["access_token"], INIT).status_code, 401)
        self.assertEqual(self.mcp(new["access_token"], INIT).status_code, 200)
        self.assertEqual(self.client.post("/token", data=refresh).status_code, 400)
        saved = self.state.read_text()
        self.assertNotIn(new["access_token"], saved)
        self.assertNotIn(new["refresh_token"], saved)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
        # Tokens survive a restart.
        _, provider = create_server(BASE, PASSWORD, self.state, "http://127.0.0.1:1")
        self.assertIn(json.loads(saved)["access"].popitem()[0], provider.state["access"])


class AdminPageTests(unittest.TestCase):
    def setUp(self):
        from PIL import Image
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.output = root / "outputs"
        self.output.mkdir()
        self.ids = [f"{i:08x}-0000-0000-0000-000000000000" for i in range(3)]
        for image_id in self.ids:
            Image.new("RGB", (640, 512), "teal").save(self.output / f"{image_id}.png")
        (root / "secret.png").write_bytes(b"not listed")
        mcp, self.provider = create_server(BASE, PASSWORD, root / "auth.json", "http://127.0.0.1:1", output_dir=self.output)
        self.client = TestClient(mcp.streamable_http_app(stateless_http=True, json_response=True), base_url=BASE,
                                 follow_redirects=False)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.directory.cleanup()

    def sign_in(self, password=PASSWORD, origin=BASE):
        return self.client.post("/admini/login", data={"password": password}, headers={"Origin": origin} if origin else {})

    def test_requires_sign_in(self):
        page = self.client.get("/admini")
        self.assertIn("Z-Image admin", page.text)
        self.assertIn('name="password"', page.text)
        self.assertIn("script-src 'nonce-", page.headers["content-security-policy"])
        for path in ("/admini/api/images", f"/admini/images/{self.ids[0]}.png", f"/admini/thumbs/{self.ids[0]}.jpg"):
            self.assertEqual(self.client.get(path).status_code, 401, path)
        response = self.client.post("/admini/api/delete", json={"ids": self.ids}, headers={"Origin": BASE})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(len(list(self.output.iterdir())), 3)

    def test_sign_in_checks_password_and_origin(self):
        self.assertEqual(self.sign_in(origin=None).status_code, 403)
        self.assertEqual(self.sign_in(origin="https://evil.example").status_code, 403)
        self.assertEqual(self.sign_in("wrong").status_code, 401)
        self.assertEqual(len(self.provider.failures), 1)  # shares the OAuth lockout
        response = self.sign_in()
        self.assertEqual(response.status_code, 303)
        cookie = response.headers["set-cookie"]
        for flag in ("HttpOnly", "SameSite=strict", "Path=/admini"):
            self.assertIn(flag, cookie)

    def test_browse_and_delete(self):
        self.sign_in()
        self.assertIn("Delete selected", self.client.get("/admini").text)
        data = self.client.get("/admini/api/images?limit=2").json()
        self.assertEqual((data["total"], len(data["images"])), (3, 2))
        self.assertEqual(data["images"][0]["width"], 640)
        image = self.client.get(data["images"][0]["url"])
        self.assertEqual((image.status_code, image.headers["content-type"]), (200, "image/png"))
        thumb = self.client.get(f"/admini/thumbs/{self.ids[0]}.jpg")
        self.assertEqual((thumb.status_code, thumb.headers["content-type"]), (200, "image/jpeg"))
        for path in ("/admini/images/secret.png", "/admini/images/..%2Fsecret.png", "/admini/thumbs/secret.jpg"):
            self.assertEqual(self.client.get(path).status_code, 404, path)
        delete = lambda ids, **kw: self.client.post("/admini/api/delete", json={"ids": ids}, **kw)
        self.assertEqual(delete(self.ids[:2]).status_code, 403)  # no Origin header
        self.assertEqual(delete(["../secret"], headers={"Origin": BASE}).status_code, 400)
        response = delete(self.ids[:2] + [self.ids[0]], headers={"Origin": BASE})
        self.assertEqual(response.json(), {"deleted": 2})
        self.assertEqual(sorted(p.name for p in self.output.iterdir()), [f"{self.ids[2]}.png"])
        self.assertTrue((self.output.parent / "secret.png").exists())
        self.client.post("/admini/logout", headers={"Origin": BASE})
        self.assertEqual(self.client.get("/admini/api/images").status_code, 401)


if __name__ == "__main__":
    unittest.main()
