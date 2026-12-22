#!/usr/bin/env python3
"""Aijia Web — self-hosted camera dashboard for 移动爱家.

Standard library only. Run: python3 server.py
"""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import os
import queue
import secrets
import sys
import threading
import time
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from aijia import __version__
from aijia.account import AccountManager
from aijia.client import AijiaError
from aijia.streams import STREAM_ID_RE, SEGMENT_RE, StreamError, StreamManager

ROOT = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(ROOT, "static")
PBKDF2_ROUNDS = 260_000
SESSION_TTL = 30 * 86400
PLACEHOLDER_PASSWORD = "change-this-to-a-long-random-password"


def _hash_password(password: str, salt: bytes | None = None) -> dict:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return {"salt": salt.hex(), "hash": digest.hex(), "rounds": PBKDF2_ROUNDS}


def _verify_password(password: str, record: dict) -> bool:
    try:
        salt = bytes.fromhex(record["salt"])
        expected = bytes.fromhex(record["hash"])
        rounds = int(record["rounds"])
    except Exception:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
    return hmac.compare_digest(actual, expected)


def _extract_live_url(data: dict) -> str:
    top_keys = (
        "flv", "liveFlv", "url", "liveUrl", "flvUrl", "playUrl", "streamUrl",
        "h264Url", "hlsUrl", "address", "videoUrl", "liveAddress",
    )
    nested_keys = ("url", "flv", "liveFlv", "hls", "h264Url", "address", "playUrl", "streamUrl")

    def http(value):
        if isinstance(value, str):
            value = value.strip()
            if value.startswith("http://") or value.startswith("https://"):
                return value
        return None

    for key in top_keys:
        found = http(data.get(key))
        if found:
            return found
    for value in data.values():
        if isinstance(value, dict):
            for key in nested_keys:
                found = http(value.get(key))
                if found:
                    return found
    for value in data.values():
        found = http(value)
        if found:
            return found
    return ""


class AppState:
    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        os.makedirs(data_dir, mode=0o700, exist_ok=True)
        self.config_path = os.path.join(data_dir, "config.json")
        self.generated_password: str | None = None
        self.config = self._load_config()
        self.account = AccountManager(data_dir, self.config["device_id"])
        self.streams = StreamManager(data_dir, self.account)
        self.sessions: dict[str, dict] = {}
        self.sessions_lock = threading.Lock()
        self.attempts: dict[str, list[float]] = {}
        self.attempts_lock = threading.Lock()
        self.pending: dict[str, dict] = {}
        self.pending_lock = threading.Lock()
        self.cookie_secure = os.environ.get("AIJIA_COOKIE_SECURE", "0") == "1"
        self.trust_proxy = os.environ.get("AIJIA_TRUST_PROXY", "0") == "1"

    def _load_config(self) -> dict:
        config = {}
        try:
            with open(self.config_path, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
                if isinstance(loaded, dict):
                    config = loaded
        except (OSError, ValueError):
            pass
        if not config.get("device_id"):
            config["device_id"] = secrets.token_hex(16)
        env_password = os.environ.get("AIJIA_WEB_PASSWORD", "")
        if env_password.strip() == PLACEHOLDER_PASSWORD:
            raise SystemExit(
                "AIJIA_WEB_PASSWORD 仍是 .env.example 中的示例值，请改成你自己的高强度随机密码后重启。"
            )
        if env_password:
            if not config.get("password") or not _verify_password(env_password, config["password"]):
                config["password"] = _hash_password(env_password)
            config.pop("env_fingerprint", None)
        elif not config.get("password"):
            password = secrets.token_urlsafe(10)
            config["password"] = _hash_password(password)
            self.generated_password = password
        fd = os.open(self.config_path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(config, handle, ensure_ascii=False, indent=2)
        os.replace(self.config_path + ".tmp", self.config_path)
        return config

    def check_password(self, password: str) -> bool:
        return _verify_password(password, self.config["password"])

    def reserve_login_attempt(self, ip: str) -> float | None:
        """Atomically claim a login slot so concurrent guesses cannot bypass the limit."""
        now = time.time()
        with self.attempts_lock:
            recent = [t for t in self.attempts.get(ip, []) if now - t < 300]
            if len(recent) >= 10:
                self.attempts[ip] = recent
                return None
            recent.append(now)
            self.attempts[ip] = recent
            return now

    def release_login_attempt(self, ip: str, stamp: float) -> None:
        """Return a reserved slot after a successful login."""
        with self.attempts_lock:
            recent = self.attempts.get(ip)
            if not recent:
                return
            try:
                recent.remove(stamp)
            except ValueError:
                return
            if recent:
                self.attempts[ip] = recent
            else:
                self.attempts.pop(ip, None)

    def new_session(self) -> tuple[str, str]:
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        now = time.time()
        with self.sessions_lock:
            for key in [k for k, v in self.sessions.items() if now - v["seen"] > SESSION_TTL]:
                self.sessions.pop(key, None)
            self.sessions[token] = {"csrf": csrf, "seen": now}
        return token, csrf

    def session(self, token: str | None) -> dict | None:
        if not token:
            return None
        with self.sessions_lock:
            data = self.sessions.get(token)
            if data and time.time() - data["seen"] <= SESSION_TTL:
                data["seen"] = time.time()
                return data
        return None

    def drop_session(self, token: str | None) -> None:
        if token:
            with self.sessions_lock:
                self.sessions.pop(token, None)

    def new_qr(self) -> dict:
        result = self.account.client.query_qrcode()
        qr_id = secrets.token_urlsafe(18)
        now = time.time()
        with self.pending_lock:
            for key in [k for k, v in self.pending.items() if now - v["created"] > 700]:
                self.pending.pop(key, None)
            if len(self.pending) >= 12:
                oldest = min(self.pending, key=lambda k: self.pending[k]["created"])
                self.pending.pop(oldest, None)
            self.pending[qr_id] = {"upstream": result["qr_token"], "created": now, "last_poll": 0.0, "cached": None}
        return {"id": qr_id, "qr_url": result["qr_url"], "expires_in": 600}

    def poll_qr(self, qr_id: str) -> dict:
        now = time.time()
        with self.pending_lock:
            item = self.pending.get(qr_id)
            if not item:
                return {"state": "expired", "message": "二维码已失效，请刷新"}
            if now - item["created"] > 600:
                self.pending.pop(qr_id, None)
                return {"state": "expired", "message": "二维码已过期，请刷新"}
            if item["cached"]:
                cached = item["cached"]
                item["cached"] = None
                if cached.get("state") == "success":
                    self.pending.pop(qr_id, None)
                return cached
            if now - item["last_poll"] < 1.2:
                return {"state": "waiting", "message": "等待手机扫码确认"}
            item["last_poll"] = now
            upstream = item["upstream"]
        result = self.account.client.poll_login(upstream)
        if result.get("state") == "success":
            try:
                self.account.finish_login(result["phone"], result["vss_token"], int(result.get("vss_expire") or 0))
            except AijiaError as exc:
                with self.pending_lock:
                    self.pending.pop(qr_id, None)
                return {"state": "error", "message": exc.message}
            with self.pending_lock:
                self.pending.pop(qr_id, None)
            return {"state": "success", "account": self.account.public_status()}
        if result.get("state") == "expired":
            with self.pending_lock:
                self.pending.pop(qr_id, None)
        else:
            with self.pending_lock:
                if qr_id in self.pending:
                    self.pending[qr_id]["cached"] = result
        return result

    def stop_device_streams(self, device_id: str) -> None:
        with self.streams.lock:
            for stream in list(self.streams.streams.values()):
                if stream.device_id == device_id:
                    self.streams.stop(stream.id)


class Handler(BaseHTTPRequestHandler):
    server_version = "AijiaWeb/" + __version__
    protocol_version = "HTTP/1.1"
    timeout = 30

    def version_string(self):
        return self.server_version

    @property
    def app(self) -> AppState:
        return self.server.app  # type: ignore[attr-defined]

    # -------------------------------------------------------------- plumbing
    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s %s\n" % (time.strftime("%H:%M:%S"), self.address_string(), fmt % args))

    def _cookie_token(self) -> str | None:
        raw = self.headers.get("Cookie", "")
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except Exception:
            return None
        morsel = cookie.get("aijia_session")
        return morsel.value if morsel else None

    def _auth(self) -> dict | None:
        return self.app.session(self._cookie_token())

    def _common_headers(self, content_type: str, length: int, cache: str = "no-store") -> None:
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self' wss://wsrelay.blurams.cn:50843; "
            "worker-src 'self' blob:; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )

    def _drain_request_body(self) -> None:
        """Discard an unread request body so HTTP/1.1 keep-alive stays in sync."""
        if getattr(self, "_body_read", False):
            return
        self._body_read = True
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        if length <= 0:
            return
        if length > 1_048_576:
            self.close_connection = True
            return
        remaining = length
        try:
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 65536))
                if not chunk:
                    self.close_connection = True
                    return
                remaining -= len(chunk)
        except OSError:
            self.close_connection = True

    def _send_json(self, status: int, payload: dict, extra_headers: dict | None = None) -> None:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._drain_request_body()
        headers = dict(extra_headers or {})
        if self.close_connection and not any(key.lower() == "connection" for key in headers):
            headers["Connection"] = "close"
        self.send_response(status)
        self._common_headers("application/json; charset=utf-8", len(raw))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def _error(self, status: int, message: str, code: str = "") -> None:
        self._send_json(status, {"error": {"message": message, "code": code}})

    def _body_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        if length > 1_048_576:
            raise ValueError("请求体过大")
        if length <= 0:
            self._body_read = True
            return {}
        raw = self.rfile.read(length)
        self._body_read = True
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ValueError("请求 JSON 格式错误")
        if not isinstance(data, dict):
            raise ValueError("请求 JSON 格式错误")
        return data

    def _check_csrf(self, session: dict) -> bool:
        supplied = self.headers.get("X-CSRF-Token", "")
        if not supplied:
            return False
        return hmac.compare_digest(supplied.encode("utf-8"), session["csrf"].encode("utf-8"))

    def _is_https(self) -> bool:
        return self.app.cookie_secure or self.headers.get("X-Forwarded-Proto", "").lower() == "https"

    def _set_cookie(self, value: str, max_age: int) -> str:
        cookie = "aijia_session=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d" % (value, max_age)
        if self._is_https():
            cookie += "; Secure"
        return cookie

    def _serve_static(self, relative: str) -> None:
        candidate = os.path.realpath(os.path.join(STATIC, relative))
        if not (candidate == STATIC or candidate.startswith(STATIC + os.sep)) or not os.path.isfile(candidate):
            self._error(404, "Not found")
            return
        try:
            with open(candidate, "rb") as handle:
                data = handle.read()
        except OSError:
            self._error(404, "Not found")
            return
        ctype = mimetypes.guess_type(candidate)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        cache = "public, max-age=86400" if relative.startswith("vendor/") else "no-store"
        self.send_response(200)
        self._common_headers(ctype, len(data), cache)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    # ---------------------------------------------------------------- verbs
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def _route(self, method: str):
        self._body_read = False
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)
            if method == "GET" and not path.startswith("/api/") and not path.startswith("/streams/"):
                if path == "/":
                    self._serve_static("index.html")
                elif path == "/favicon.svg":
                    self._serve_static("favicon.svg")
                elif path.startswith("/static/"):
                    self._serve_static(path[len("/static/"):])
                else:
                    self._error(404, "Not found")
                return
            if method == "GET" and path == "/api/health":
                self._send_json(200, {"ok": True, "version": __version__, "ffmpeg": self.app.streams.available()})
                return
            if method == "GET" and path == "/api/auth/status":
                session = self._auth()
                account = self.app.account.public_status() if session else {"logged_in": False}
                self._send_json(200, {"authenticated": bool(session), "csrf": session["csrf"] if session else None, "account": account, "version": __version__, "ffmpeg": self.app.streams.available()})
                return
            if method == "POST" and path == "/api/auth/login":
                self._login()
                return
            if not path.startswith("/api/") and not path.startswith("/streams/"):
                self._error(404, "Not found")
                return
            session = self._auth()
            if not session:
                self._error(401, "请先输入访问密码", "unauthorized")
                return
            if method == "POST" and not self._check_csrf(session):
                self._error(403, "安全校验失败，请刷新页面重试", "csrf")
                return
            if path.startswith("/streams/"):
                if method != "GET":
                    self._error(405, "Method not allowed")
                    return
                self._serve_stream(path)
                return
            self._api(method, path, query, session)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except AijiaError as exc:
            status = 401 if exc.code == "not_logged_in" else 502
            self._error(status, exc.message, exc.code)
        except StreamError as exc:
            self._error(503, str(exc), "stream")
        except ValueError as exc:
            self._error(400, str(exc), "bad_request")
        except Exception as exc:  # never leak credentials or stack traces
            sys.stderr.write("[error] %s: %s\n" % (type(exc).__name__, exc))
            self._error(500, "服务器内部错误", "internal")

    # --------------------------------------------------------------- login
    def _client_ip(self) -> str:
        if self.app.trust_proxy:
            forwarded = self.headers.get("X-Forwarded-For", "")
            if forwarded:
                # The right-most entry is the address appended by our nearest trusted proxy.
                candidate = forwarded.split(",")[-1].strip()
                if candidate:
                    return candidate
        return self.client_address[0]

    def _login(self):
        ip = self._client_ip()
        stamp = self.app.reserve_login_attempt(ip)
        if stamp is None:
            self._error(429, "尝试次数过多，请 5 分钟后再试", "rate_limited")
            return
        try:
            body = self._body_json()
        except ValueError as exc:
            self._error(400, str(exc))
            return
        password = str(body.get("password") or "")
        if len(password) > 256 or not self.app.check_password(password):
            self._error(401, "访问密码错误", "bad_password")
            return
        self.app.release_login_attempt(ip, stamp)
        token, csrf = self.app.new_session()
        self._send_json(200, {"ok": True, "csrf": csrf, "authenticated": True, "account": self.app.account.public_status(), "ffmpeg": self.app.streams.available()}, {"Set-Cookie": self._set_cookie(token, SESSION_TTL)})

    # ------------------------------------------------------------------ API
    def _api(self, method: str, path: str, query: dict, session: dict):
        app = self.app
        if method == "POST" and path == "/api/auth/logout":
            app.drop_session(self._cookie_token())
            self._send_json(200, {"ok": True}, {"Set-Cookie": self._set_cookie("", 0)})
            return
        if path == "/api/account/status" and method == "GET":
            self._send_json(200, {"account": app.account.public_status()})
            return
        if method == "POST" and path == "/api/account/logout":
            app.streams.stop_all()
            app.account.logout()
            self._send_json(200, {"ok": True})
            return
        if method == "POST" and path == "/api/account/qr":
            self._send_json(200, app.new_qr())
            return
        if method == "GET" and path.startswith("/api/account/qr/"):
            self._send_json(200, app.poll_qr(path.rsplit("/", 1)[1]))
            return
        if method == "GET" and path == "/api/cameras":
            devices = app.account.get_devices()
            cameras = [{
                "id": d["mac_id"],
                "name": d["name"],
                "model": d["model"],
                "online": d.get("cloud_status") == 1,
                "support_ptz": bool(d.get("support_ptz")),
                "ptz_mode": "v2" if d.get("is_v2", True) else "wsrelay",
            } for d in devices]
            cameras.sort(key=lambda c: (not c["online"], c["name"]))
            self._send_json(200, {"cameras": cameras})
            return
        parts = [p for p in path.split("/") if p]
        # /api/cameras/<id>/<action>
        if len(parts) == 4 and parts[:2] == ["api", "cameras"]:
            device_id, action = parts[2], parts[3]
            if not device_id or len(device_id) > 160:
                raise ValueError("设备编号无效")
            if action == "live" and method == "POST":
                body = self._body_json()
                mode = "fmp4" if str(body.get("mode") or "") == "fmp4" else "hls"
                dev, data = app.account.get_live_data(device_id)
                url = _extract_live_url(data)
                if not url:
                    raise AijiaError("接口未返回可播放的直播地址", code="no_stream_url")
                is_v2 = dev.get("is_v2", True)
                referer = (
                    "https://video.komect.com/ydkj/live?deviceId=%s&isV2Device=1" % urllib.parse.quote(device_id, safe="")
                    if is_v2
                    else "https://video.komect.com/ydkj/live?deviceId=%s" % urllib.parse.quote(device_id, safe="")
                )
                source_format = str(data.get("stream_format") or "auto")
                stream = app.streams.start(device_id, url, "live", referer, dev, source_format=source_format, mode=mode)
                self._send_json(200, app.streams.public_status(stream))
                return
            if action == "playback" and method == "GET":
                start = int(query.get("start", ["0"])[0])
                end = int(query.get("end", ["0"])[0])
                source = str(query.get("source", ["auto"])[0] or "auto")
                if source not in ("auto", "cloud", "sd"):
                    source = "auto"
                if start <= 0 or end <= start or end - start > 31 * 86400:
                    raise ValueError("回放时间范围无效")
                segments, actual_source = app.account.playback_channels(device_id, start, end, source=source)
                self._send_json(200, {"segments": segments, "source": actual_source, "timezone": "Asia/Shanghai"})
                return
            if action == "playback" and method == "POST":
                body = self._body_json()
                try:
                    seg_start, seg_end = int(body.get("start")), int(body.get("end"))
                except (TypeError, ValueError):
                    raise ValueError("回放时间段无效")
                if seg_start <= 0 or seg_end <= seg_start or seg_end - seg_start > 6 * 3600:
                    raise ValueError("回放时间段无效")
                source = str(body.get("source") or "cloud")
                if source not in ("cloud", "sd"):
                    source = "cloud"
                pb = app.account.create_playback(device_id, max(0, seg_start - 2) * 1000, (seg_end + 2) * 1000, source=source)
                if isinstance(pb, dict):
                    url, source_format = str(pb.get("url") or ""), str(pb.get("stream_format") or "auto")
                else:
                    url, source_format = str(pb), "auto"
                stream = app.streams.start(device_id, url, "playback", "https://video.komect.com/ydkj/backPlay", source_format=source_format)
                self._send_json(200, app.streams.public_status(stream))
                return
            if action == "ptz-relay" and method == "GET":
                self._send_json(200, app.account.ptz_relay_config(device_id))
                return
            if action == "ptz" and method == "POST":
                body = self._body_json()
                try:
                    direction = int(body.get("direction"))
                except (TypeError, ValueError):
                    raise ValueError("云台方向无效")
                action_name = str(body.get("action") or "start")
                if direction not in (1, 2, 3, 4) or action_name not in ("start", "stop"):
                    raise ValueError("云台方向无效")
                try:
                    app.account.ptz(device_id, direction, action_name)
                except AijiaError as exc:
                    if exc.code == "wsrelay_unreachable":
                        self._send_json(200, {"ok": False, "fallback": "wsrelay"})
                        return
                    raise
                self._send_json(200, {"ok": True})
                return
            if action == "stop" and method == "POST":
                app.stop_device_streams(device_id)
                self._send_json(200, {"ok": True})
                return
        if method == "POST" and len(parts) == 4 and parts[:2] == ["api", "streams"] and parts[3] == "stop":
            stream_id = parts[2]
            if not STREAM_ID_RE.match(stream_id):
                raise ValueError("流编号无效")
            app.streams.stop(stream_id)
            self._send_json(200, {"ok": True})
            return
        if len(parts) == 3 and parts[:2] == ["api", "streams"]:
            stream_id = parts[2]
            if not STREAM_ID_RE.match(stream_id):
                raise ValueError("流编号无效")
            if method == "GET":
                stream = app.streams.get(stream_id)
                if not stream:
                    self._error(404, "视频流已结束，请重新打开", "stream_missing")
                    return
                app.streams.touch(stream)
                self._send_json(200, app.streams.public_status(stream))
                return
            if method == "POST":
                app.streams.stop(stream_id)
                self._send_json(200, {"ok": True})
                return
        self._error(404, "接口不存在")

    # --------------------------------------------------------------- streams
    def _serve_stream(self, path: str):
        parts = [p for p in path.split("/") if p]
        if len(parts) != 3 or parts[0] != "streams":
            self._error(404, "Not found")
            return
        stream_id, filename = parts[1], parts[2]
        if not STREAM_ID_RE.match(stream_id) or not (filename in ("index.m3u8", "live.mp4") or SEGMENT_RE.match(filename)):
            self._error(404, "Not found")
            return
        stream = self.app.streams.get(stream_id)
        if not stream:
            self._error(404, "视频流已结束")
            return
        if filename == "live.mp4":
            self._serve_fmp4(stream)
            return
        file_path = os.path.join(stream.directory, filename)
        try:
            with open(file_path, "rb") as handle:
                data = handle.read()
        except OSError:
            if filename == "index.m3u8":
                code = stream.proc.poll() if stream.proc is not None else None
                if getattr(stream, "failed", False) or code is not None:
                    self._error(502, "视频流启动失败，请检查摄像头是否在线或稍后重试", "ffmpeg_failed")
                else:
                    self._error(404, "视频流正在启动", "starting")
            else:
                self._error(404, "分片不存在")
            return
        self.app.streams.touch(stream)
        self.send_response(200)
        ctype = "application/vnd.apple.mpegurl" if filename == "index.m3u8" else "video/mp2t"
        self._common_headers(ctype, len(data))
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _serve_fmp4(self, stream) -> None:
        if getattr(stream, "mode", "hls") != "fmp4":
            self._error(404, "Not found")
            return
        if not stream.fmp4_ready.wait(timeout=12.0) or not stream.fmp4_init:
            self._error(502, "视频流启动失败，请重试", "ffmpeg_failed")
            return
        q = stream.subscribe()
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command == "HEAD":
                return

            def write_chunk(data: bytes) -> None:
                self.wfile.write(("%x\r\n" % len(data)).encode("ascii") + data + b"\r\n")
                self.wfile.flush()

            write_chunk(stream.fmp4_init)
            self.app.streams.touch(stream)
            while not stream.stop_event.is_set() and not self.app.streams.closed.is_set():
                try:
                    chunk = q.get(timeout=5.0)
                except queue.Empty:
                    if stream.proc is not None and stream.proc.poll() is not None:
                        break
                    self.app.streams.touch(stream)
                    continue
                if chunk is None:
                    break
                write_chunk(chunk)
                self.app.streams.touch(stream)
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass
        finally:
            stream.unsubscribe(q)


class AijiaHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


def main() -> None:
    host = os.environ.get("AIJIA_HOST", "127.0.0.1")
    port = int(os.environ.get("AIJIA_PORT", "8787"))
    data_dir = os.environ.get("AIJIA_DATA_DIR", os.path.join(ROOT, "data"))
    state = AppState(data_dir)
    server = AijiaHTTPServer((host, port), Handler)
    server.app = state  # type: ignore[attr-defined]
    print("Aijia Web %s  →  http://%s:%d" % (__version__, "127.0.0.1" if host in ("0.0.0.0", "::") else host, port), flush=True)
    if state.generated_password:
        print("首次启动，网页访问密码（只显示这一次）：%s" % state.generated_password, flush=True)
    if not state.streams.available():
        print("提示：未找到 ffmpeg，实时/回放转码不可用。请安装 ffmpeg 或设置 FFMPEG_BIN。", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        state.streams.closed.set()
        state.streams.stop_all()
        server.server_close()


if __name__ == "__main__":
    main()
