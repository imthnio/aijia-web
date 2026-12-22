import http.client
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server
from server import _extract_live_url, _hash_password, _verify_password


class HelperTests(unittest.TestCase):
    def test_password_hash_roundtrip(self):
        record = _hash_password("correct horse battery staple")
        self.assertTrue(_verify_password("correct horse battery staple", record))
        self.assertFalse(_verify_password("wrong", record))
        self.assertNotIn("correct horse", str(record))

    def test_extract_live_url_variants(self):
        self.assertEqual(_extract_live_url({"liveFlv": "https://cdn.example/a.ts"}), "https://cdn.example/a.ts")
        self.assertEqual(_extract_live_url({"stream": {"url": "http://cdn.example/b.m3u8"}}), "http://cdn.example/b.m3u8")
        self.assertEqual(_extract_live_url({"code": 0, "msg": "ok"}), "")
        self.assertEqual(_extract_live_url({"url": "javascript:alert(1)"}), "")


class QuietHandler(server.Handler):
    def log_message(self, fmt, *args):
        pass


class ServerHardeningTests(unittest.TestCase):
    password = "test-password-for-server-hardening"

    def setUp(self):
        self._old_password = os.environ.get("AIJIA_WEB_PASSWORD")
        os.environ["AIJIA_WEB_PASSWORD"] = self.password
        self.tmp = tempfile.TemporaryDirectory()
        self.state = server.AppState(self.tmp.name)
        self.httpd = server.AijiaHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.httpd.app = self.state
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.state.streams.closed.set()
        self.state.streams.stop_all()
        self.tmp.cleanup()
        if self._old_password is None:
            os.environ.pop("AIJIA_WEB_PASSWORD", None)
        else:
            os.environ["AIJIA_WEB_PASSWORD"] = self._old_password

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        try:
            conn.request(method, path, body=payload, headers=hdrs)
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def login(self):
        status, headers, raw = self.request("POST", "/api/auth/login", {"password": self.password})
        self.assertEqual(status, 200)
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        return cookie, json.loads(raw)["csrf"]

    def raw_exchange(self, payload):
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(payload)
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        return b"".join(chunks)

    def test_unauthenticated_status_does_not_leak_bound_account(self):
        self.state.account.creds = {"phone": "13800138000", "vss_token": "secret-token", "sd_token": ""}
        status, _, raw = self.request("GET", "/api/auth/status")
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertFalse(payload["authenticated"])
        self.assertEqual(payload["account"], {"logged_in": False})
        self.assertNotIn(b"138", raw)
        # Once the web session is authenticated the masked status is still available.
        cookie, _ = self.login()
        status, _, raw = self.request("GET", "/api/auth/status", headers={"Cookie": cookie})
        payload = json.loads(raw)
        self.assertTrue(payload["authenticated"])
        self.assertEqual(payload["account"]["phone"], "138****8000")
        self.assertNotIn(b"secret-token", raw)

    def test_non_ascii_csrf_header_is_rejected_as_403(self):
        cookie, _ = self.login()
        status, _, raw = self.request(
            "POST",
            "/api/cameras/cam1/ptz",
            {"direction": 1, "action": "start"},
            {"Cookie": cookie, "X-CSRF-Token": "caf\xe9"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(raw)["error"]["code"], "csrf")

    def test_rejected_post_body_is_drained_for_keepalive(self):
        cookie, _ = self.login()
        body = b'{"direction":1,"action":"start"}'
        first = (
            b"POST /api/cameras/cam1/ptz HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            + b"Cookie: " + cookie.encode("ascii") + b"\r\nX-CSRF-Token: wrong\r\n"
            + b"Content-Type: application/json\r\nContent-Length: " + str(len(body)).encode("ascii")
            + b"\r\n\r\n" + body
        )
        second = b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
        raw = self.raw_exchange(first + second)
        self.assertEqual(re.findall(rb"HTTP/1\.1 (\d{3})", raw), [b"403", b"200"])
        self.assertIn(b'"ok":true', raw)

    def test_successful_post_with_unread_body_keeps_connection_in_sync(self):
        cookie, csrf = self.login()
        body = b"{}"
        first = (
            b"POST /api/auth/logout HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            + b"Cookie: " + cookie.encode("ascii") + b"\r\nX-CSRF-Token: " + csrf.encode("ascii")
            + b"\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n" + body
        )
        second = b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
        raw = self.raw_exchange(first + second)
        self.assertEqual(re.findall(rb"HTTP/1\.1 (\d{3})", raw), [b"200", b"200"])
        self.assertIn(b'"ok":true', raw)

    def test_concurrent_failed_logins_are_capped(self):
        def attempt(index):
            status, _, _ = self.request("POST", "/api/auth/login", {"password": "wrong-%d" % index})
            return status

        with ThreadPoolExecutor(max_workers=20) as pool:
            codes = list(pool.map(attempt, range(20)))
        self.assertEqual(codes.count(401), 10)
        self.assertEqual(codes.count(429), 10)

    def test_trusted_proxy_uses_forwarded_client_ip_for_rate_limit(self):
        self.state.trust_proxy = True
        headers = {"X-Forwarded-For": "198.51.100.7, 203.0.113.9"}
        for _ in range(10):
            status, _, _ = self.request("POST", "/api/auth/login", {"password": "wrong"}, headers)
            self.assertEqual(status, 401)
        status, _, _ = self.request("POST", "/api/auth/login", {"password": "wrong"}, headers)
        self.assertEqual(status, 429)
        # A different real client behind the same proxy gets its own bucket.
        other = {"X-Forwarded-For": "203.0.113.10"}
        status, _, _ = self.request("POST", "/api/auth/login", {"password": "wrong"}, other)
        self.assertEqual(status, 401)

    def test_head_stream_sends_no_body(self):
        stream_id = "a" * 24
        directory = os.path.join(self.state.streams.root, stream_id)
        os.makedirs(directory)
        with open(os.path.join(directory, "index.m3u8"), "wb") as handle:
            handle.write(b"#EXTM3U\n")

        class DummyProc:
            def poll(self):
                return None

        self.state.streams.streams[stream_id] = types.SimpleNamespace(
            id=stream_id, device_id="cam1", kind="live", directory=directory,
            proc=DummyProc(), last_access=time.time(), created=time.time(),
        )
        self.addCleanup(self.state.streams.streams.pop, stream_id, None)
        cookie, _ = self.login()
        request = (
            "HEAD /streams/%s/index.m3u8 HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: %s\r\nConnection: close\r\n\r\n"
            % (stream_id, cookie)
        ).encode("ascii")
        raw = self.raw_exchange(request)
        head, _, body = raw.partition(b"\r\n\r\n")
        self.assertTrue(head.startswith(b"HTTP/1.1 200 OK"))
        self.assertIn(b"Content-Length: 8", head)
        self.assertEqual(body, b"")
        status, _, data = self.request("GET", "/streams/%s/index.m3u8" % stream_id, headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertEqual(data, b"#EXTM3U\n")

    def test_stop_stream_accepts_frontend_stop_suffix(self):
        class ExitedProc:
            def poll(self):
                return 0

        class DummyLog:
            def close(self):
                pass

        for index, path in enumerate(("/api/streams/%s/stop", "/api/streams/%s")):
            stream_id = ("b" if index == 0 else "c") * 24
            directory = os.path.join(self.state.streams.root, stream_id)
            os.makedirs(directory)
            self.state.streams.streams[stream_id] = types.SimpleNamespace(
                id=stream_id, device_id="cam1", kind="live", directory=directory,
                proc=ExitedProc(), log_handle=DummyLog(), log_path="", referer="",
            )
            if index == 0:
                cookie, csrf = self.login()
            status, _, raw = self.request(
                "POST", path % stream_id, {},
                {"Cookie": cookie, "X-CSRF-Token": csrf},
            )
            self.assertEqual(status, 200, raw)
            self.assertEqual(json.loads(raw), {"ok": True})
            self.assertNotIn(stream_id, self.state.streams.streams)
            self.assertFalse(os.path.exists(directory))

    def test_example_placeholder_password_is_refused(self):
        os.environ["AIJIA_WEB_PASSWORD"] = server.PLACEHOLDER_PASSWORD
        with tempfile.TemporaryDirectory() as data_dir:
            with self.assertRaises(SystemExit) as caught:
                server.AppState(data_dir)
        self.assertIn("AIJIA_WEB_PASSWORD", str(caught.exception))

    def test_cameras_endpoint_merges_v1_h5player_devices(self):
        self.state.account.creds = {
            "phone": "17800009340",
            "vss_token": "vss-tok",
            "sd_token": "sd-tok",
            "vss_expire": int((time.time() + 86400) * 1000),
            "token_expire": int((time.time() + 7 * 86400) * 1000),
        }
        orig_v2 = self.state.account.client.get_devices
        orig_h5 = self.state.account.client._h5_post
        self.addCleanup(setattr, self.state.account.client, "get_devices", orig_v2)
        self.addCleanup(setattr, self.state.account.client, "_h5_post", orig_h5)
        self.state.account.client.get_devices = lambda phone, vss: []
        self.state.account.client._h5_post = lambda path, params: {
            "code": "0",
            "data": {
                "devicelist": [
                    {
                        "deviceid": "xxxxS_607ea47ea0d3",
                        "devicename": "铁头",
                        "cameraModelId": "IPC_CM_JZ_CMSXJ26B",
                        "onlineStatus": "available",
                        "deviceStatus": "On",
                        "comment": "['HWDID':'123','FEATURE':53]",
                        "settingValues": {"deviceType": "CMSXJ26B", "model": "IPC"},
                        "region": "file-jn2-node-media.camera.komect.com:50443/cds",
                        "unifiedId": "218847460",
                    },
                    {
                        "deviceid": "non_camera_sensor",
                        "devicename": "传感器",
                        "onlineStatus": "available",
                        "deviceStatus": "On",
                        "settingValues": {"deviceType": "SENSOR", "model": "GATEWAY"},
                    },
                ]
            },
        }
        cookie, _ = self.login()
        status, _, raw = self.request("GET", "/api/cameras", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        cameras = json.loads(raw)["cameras"]
        self.assertEqual(len(cameras), 1)
        self.assertEqual(cameras[0]["id"], "xxxxS_607ea47ea0d3")
        self.assertEqual(cameras[0]["name"], "铁头")
        self.assertEqual(cameras[0]["model"], "CMSXJ26B")
        self.assertTrue(cameras[0]["online"])
        self.assertTrue(cameras[0]["support_ptz"])


if __name__ == "__main__":
    unittest.main()
