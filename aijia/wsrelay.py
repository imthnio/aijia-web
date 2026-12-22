"""Browser-relay protocol (blurams WebSocket relay) for V1 camera PTZ.

The official V1 WebPlayer keeps one authenticated WebSocket to
``wss://wsrelay.blurams.cn:50843`` and sends step-PTZ commands over it.  This
module speaks that protocol directly and keeps the session warm, so the web
app can drive V1 gimbals from the server without asking the browser to open a
socket to a different origin.

Wire protocol (taken from the production ``webPlayer.min.js``):

* connect ``wss://wsrelay.blurams.cn:50843/``
* send ``{"type":1,"token":<sdToken>,"deviceId":"WEBCLIENT_H5_<ms>",
  "channelName":"websocket","userName":"","productKey":<productKey>}``
* server answers ``{"type":100,"result":0,...}`` when the session is usable
* keep-alive: ``{"type":7,"cmdId":<n>}`` every 10 s
* command: ``type=3, cmdId=1, cameraId=<deviceId>, channelNo=<int>,
  msg={msgSession:<random>, msgSequence:0, msgTimeStamp:<ms>,
  msgCategory:"camera", msgContent:{request:1793,
  requestParams:{value:<step>}, subRequest:5}}``

Step values: 0 reset, 1 left, 2 right, 3 up, 4 down.

Direct access to the relay is refused from some hosting ranges.  Extra egress
routes (SOCKS5 / HTTP CONNECT proxies) can be supplied with the
``AIJIA_V1_RELAY_ROUTES`` environment variable, e.g.
``socks5://user:pass@host:1080,http://host:3128``.  Every byte to the relay is
still TLS-verified against the relay hostname, so a proxy only carries
encrypted traffic and cannot read the camera token.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import select
import socket
import ssl
import struct
import threading
import time
import urllib.parse

DEFAULT_RELAY_URL = "wss://wsrelay.blurams.cn:50843/"
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class RelayError(Exception):
    def __init__(self, message: str, code: str = "wsrelay_error"):
        super().__init__(message)
        self.message = message
        self.code = code


class _Route:
    """One way to obtain a byte stream to the relay: direct or via proxy."""

    def __init__(self, spec: str):
        self.spec = spec
        self.error = ""
        parsed = urllib.parse.urlsplit(spec if "://" in spec else "direct://")
        self.scheme = parsed.scheme
        self.host = parsed.hostname or ""
        self.port = parsed.port or 0
        self.username = urllib.parse.unquote(parsed.username or "")
        self.password = urllib.parse.unquote(parsed.password or "")
        if self.scheme not in ("direct", "socks5", "http"):
            self.error = "unsupported route"

    def label(self) -> str:
        if self.scheme == "direct":
            return "直连"
        if self.error:
            return "%s（%s）" % (self.scheme, self.error)
        return "%s %s:%d" % (self.scheme, self.host, self.port)

    def open(self, host: str, port: int, timeout: float) -> socket.socket:
        if self.error:
            raise RelayError("不支持的通道线路：" + self.spec, "wsrelay_route")
        if self.scheme == "direct":
            last = None
            infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
            infos.sort(key=lambda item: 0 if item[0] == socket.AF_INET else 1)
            # The relay's IPv6 listener is not reachable from every host that
            # can reach its IPv4 address; do not burn a second timeout on it.
            ipv4 = [item for item in infos if item[0] == socket.AF_INET]
            if ipv4:
                infos = ipv4
            for family, socktype, proto, _, address in infos:
                sock = socket.socket(family, socktype, proto)
                sock.settimeout(timeout)
                try:
                    sock.connect(address)
                    return sock
                except OSError as exc:
                    last = exc
                    sock.close()
            raise last or OSError("无法解析中继地址")
        if self.scheme == "socks5":
            sock = socket.create_connection((self.host, self.port), timeout=timeout)
            try:
                sock.settimeout(timeout)
                self._socks5(sock, host, port)
                return sock
            except Exception:
                sock.close()
                raise
        if self.scheme == "http":
            sock = socket.create_connection((self.host, self.port), timeout=timeout)
            try:
                sock.settimeout(timeout)
                self._http_connect(sock, host, port)
                return sock
            except Exception:
                sock.close()
                raise
        raise RelayError("不支持的通道线路：" + self.spec, "wsrelay_route")

    def _recv_exact(self, sock: socket.socket, count: int) -> bytes:
        data = bytearray()
        while len(data) < count:
            chunk = sock.recv(count - len(data))
            if not chunk:
                raise EOFError("代理提前关闭了连接")
            data.extend(chunk)
        return bytes(data)

    def _socks5(self, sock: socket.socket, host: str, port: int) -> None:
        methods = b"\x00" if not self.username else b"\x00\x02"
        sock.sendall(b"\x05" + bytes([len(methods)]) + methods)
        reply = self._recv_exact(sock, 2)
        if reply[0] != 5 or reply[1] == 0xFF:
            raise RelayError("SOCKS5 代理不接受认证方式", "wsrelay_route")
        if reply[1] == 0x02:
            user, password = self.username.encode("utf-8"), self.password.encode("utf-8")
            sock.sendall(b"\x01" + bytes([len(user)]) + user + bytes([len(password)]) + password)
            if self._recv_exact(sock, 2)[1] != 0:
                raise RelayError("SOCKS5 代理认证失败", "wsrelay_route")
        name = host.encode("idna")
        sock.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + struct.pack("!H", port))
        head = self._recv_exact(sock, 4)
        if head[0] != 5 or head[1] != 0:
            raise RelayError("SOCKS5 代理无法连接中继（代码 %d）" % head[1], "wsrelay_route")
        if head[3] == 1:
            self._recv_exact(sock, 4 + 2)
        elif head[3] == 4:
            self._recv_exact(sock, 16 + 2)
        elif head[3] == 3:
            self._recv_exact(sock, self._recv_exact(sock, 1)[0] + 2)
        else:
            raise RelayError("SOCKS5 代理返回了未知地址类型", "wsrelay_route")

    def _http_connect(self, sock: socket.socket, host: str, port: int) -> None:
        authority = "%s:%d" % (host, port)
        headers = [
            "CONNECT %s HTTP/1.1" % authority,
            "Host: %s" % authority,
            "Proxy-Connection: Keep-Alive",
        ]
        if self.username:
            raw = ("%s:%s" % (self.username, self.password)).encode("utf-8")
            headers.append("Proxy-Authorization: Basic " + base64.b64encode(raw).decode("ascii"))
        sock.sendall(("\r\n".join(headers) + "\r\n\r\n").encode("ascii"))
        data = bytearray()
        while b"\r\n\r\n" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                raise EOFError("HTTP 代理提前关闭了连接")
            data.extend(chunk)
            if len(data) > 65536:
                raise RelayError("HTTP 代理响应异常", "wsrelay_route")
        status = data.split(b"\r\n", 1)[0].decode("latin-1", "replace")
        parts = status.split()
        if len(parts) < 2 or not parts[0].startswith("HTTP/") or parts[1] != "200":
            raise RelayError("HTTP 代理拒绝连接（%s）" % status[:60], "wsrelay_route")


def _relay_url() -> urllib.parse.SplitResult:
    raw = os.environ.get("AIJIA_V1_RELAY_URL", DEFAULT_RELAY_URL)
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in ("ws", "wss") or not parsed.hostname:
        raise RelayError("AIJIA_V1_RELAY_URL 配置无效", "wsrelay_config")
    return parsed


def public_relay_url() -> str:
    """URL handed to the browser for the direct fallback path."""
    return os.environ.get("AIJIA_V1_RELAY_PUBLIC_URL", DEFAULT_RELAY_URL)


def _routes() -> list[_Route]:
    specs = ["direct"]
    for item in os.environ.get("AIJIA_V1_RELAY_ROUTES", "").split(","):
        item = item.strip()
        if item:
            specs.append(item)
    return [_Route(spec) for spec in specs]


class _FrameBuffer:
    """Buffered RFC 6455 frame reader for a blocking socket with timeouts."""

    def __init__(self, sock: socket.socket, leftover: bytes = b""):
        self.sock = sock
        self.buf = bytearray(leftover)

    def _fill(self, deadline: float) -> None:
        remaining = deadline - time.time()
        if remaining <= 0:
            raise socket.timeout("timed out")
        self.sock.settimeout(max(0.01, remaining))
        chunk = self.sock.recv(65536)
        if not chunk:
            raise EOFError("WebSocket 连接已关闭")
        self.buf.extend(chunk)

    def read(self, timeout: float) -> tuple[bool, int, bytes]:
        deadline = time.time() + timeout

        def need(count: int) -> None:
            while len(self.buf) < count:
                self._fill(deadline)

        need(2)
        first, second = self.buf[0], self.buf[1]
        length = second & 0x7F
        offset = 2
        if length == 126:
            need(4)
            length = struct.unpack("!H", bytes(self.buf[2:4]))[0]
            offset = 4
        elif length == 127:
            need(10)
            length = struct.unpack("!Q", bytes(self.buf[2:10]))[0]
            offset = 10
        if second & 0x80:
            need(offset + 4)
            mask = bytes(self.buf[offset:offset + 4])
            offset += 4
        else:
            mask = None
        if length > 4 * 1024 * 1024:
            raise RelayError("中继消息过大", "wsrelay_protocol")
        need(offset + length)
        payload = bytes(self.buf[offset:offset + length])
        del self.buf[:offset + length]
        if mask:
            payload = bytes(byte ^ mask[index & 3] for index, byte in enumerate(payload))
        return bool(first & 0x80), first & 0x0F, payload


def _send_frame(sock: socket.socket, opcode: int, payload: bytes) -> None:
    mask = os.urandom(4)
    header = bytearray([0x80 | opcode])
    length = len(payload)
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    header.extend(mask)
    masked = bytes(byte ^ mask[index & 3] for index, byte in enumerate(payload))
    sock.sendall(bytes(header) + masked)


def _open_socket(timeout: float) -> tuple[socket.socket, _FrameBuffer]:
    parsed = _relay_url()
    host = parsed.hostname
    assert host is not None
    secure = parsed.scheme == "wss"
    port = parsed.port or (443 if secure else 80)
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    errors: list[str] = []
    for route in _routes():
        sock: socket.socket | None = None
        try:
            sock = route.open(host, port, timeout)
            if secure:
                sock.settimeout(timeout)
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            sock.settimeout(timeout)
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            request = (
                "GET %s HTTP/1.1\r\n"
                "Host: %s:%d\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Key: %s\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                "Origin: https://video.komect.com\r\n\r\n"
            ) % (path, host, port, key)
            sock.sendall(request.encode("ascii"))
            data = bytearray()
            while b"\r\n\r\n" not in data:
                chunk = sock.recv(4096)
                if not chunk:
                    raise EOFError("WebSocket 握手时连接关闭")
                data.extend(chunk)
                if len(data) > 65536:
                    raise RelayError("WebSocket 握手响应异常", "wsrelay_protocol")
            head, leftover = bytes(data).split(b"\r\n\r\n", 1)
            lines = head.decode("latin-1", "replace").split("\r\n")
            if len(lines[0].split()) < 2 or lines[0].split()[1] != "101":
                raise RelayError("WebSocket 握手被拒绝（%s）" % lines[0][:60], "wsrelay_protocol")
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    name, value = line.split(":", 1)
                    headers[name.strip().lower()] = value.strip()
            expected = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
            if headers.get("sec-websocket-accept") != expected:
                raise RelayError("WebSocket 握手校验失败", "wsrelay_protocol")
            return sock, _FrameBuffer(sock, leftover)
        except RelayError as exc:
            if sock is not None:
                sock.close()
            errors.append("%s：%s" % (route.label(), exc.message))
        except Exception as exc:  # network errors, TLS verification, timeouts
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            reason = getattr(exc, "strerror", None) or str(exc) or type(exc).__name__
            errors.append("%s：%s" % (route.label(), reason))
    raise RelayError("；".join(errors) or "没有可用的中继线路", "wsrelay_unreachable")


class _Session:
    """One authenticated, self-keep-alive relay socket for a single camera."""

    def __init__(self, camera_id: str, token: str, product_key: str):
        self.camera_id = camera_id
        self.token = token
        self.product_key = product_key
        self.sock: socket.socket | None = None
        self.reader: _FrameBuffer | None = None
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.last_tx = 0.0
        self.cmd_id = 0
        self.closed = True
        self.thread: threading.Thread | None = None

    # -- connection -----------------------------------------------------
    def connect(self) -> None:
        timeout = float(os.environ.get("AIJIA_V1_RELAY_TIMEOUT", "3.0"))
        self.sock, self.reader = _open_socket(max(1.0, timeout))
        self.cmd_id = 0
        self._send_json({
            "type": 1,
            "token": self.token,
            "deviceId": "WEBCLIENT_H5_%d" % int(time.time() * 1000),
            "channelName": "websocket",
            "userName": "",
            "productKey": self.product_key,
        })
        deadline = time.time() + max(3.0, timeout + 1.0)
        while True:
            finished, opcode, payload = self.reader.read(max(0.1, deadline - time.time()))
            if opcode == 9:
                _send_frame(self.sock, 10, payload)
                continue
            if opcode == 8:
                raise RelayError("中继在认证时关闭了连接", "wsrelay_closed")
            if opcode not in (1, 2):
                continue
            try:
                data = json.loads(payload.decode("utf-8"))
            except Exception:
                continue
            if not isinstance(data, dict) or data.get("type") != 100:
                continue
            if data.get("result") not in (0, "0", None):
                raise RelayError("云台中继认证失败（%s）" % data.get("result"), "wsrelay_auth")
            self.closed = False
            self.last_tx = time.time()
            return

    def _send_json(self, obj: dict) -> None:
        assert self.sock is not None
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        _send_frame(self.sock, 1, raw)
        self.last_tx = time.time()

    def _close_locked(self) -> None:
        self.closed = True
        self.stop.set()
        sock, self.sock = self.sock, None
        if sock is not None:
            try:
                _send_frame(sock, 8, b"")
            except Exception:
                pass
            try:
                sock.close()
            except OSError:
                pass

    # -- background traffic ---------------------------------------------
    def _drain_locked(self, budget: float = 0.08) -> None:
        """Consume asynchronous frames (pongs, command replies) and spot EOF."""
        assert self.reader is not None and self.sock is not None
        deadline = time.time() + budget
        while True:
            if self.reader.buf:
                timeout = 0.02
            else:
                timeout = max(0.0, min(0.02, deadline - time.time()))
                readable = False
                try:
                    pending = self.sock.pending() if hasattr(self.sock, "pending") else 0
                    readable = pending > 0 or bool(select.select([self.sock], [], [], timeout)[0])
                except (OSError, ValueError):
                    self.closed = True
                    return
                if not readable:
                    if time.time() >= deadline:
                        return
                    continue
            try:
                finished, opcode, payload = self.reader.read(0.05)
            except socket.timeout:
                if time.time() >= deadline:
                    return
                continue
            except (EOFError, OSError, ssl.SSLError, RelayError):
                self.closed = True
                return
            if opcode == 8:
                self.closed = True
                return
            if opcode == 9 and self.sock is not None:
                try:
                    _send_frame(self.sock, 10, payload)
                except Exception:
                    self.closed = True
                    return

    def _keepalive_loop(self) -> None:
        while not self.stop.wait(1.0):
            with self.lock:
                if self.closed:
                    return
                try:
                    self._drain_locked(0.02)
                    if self.closed:
                        return
                    if time.time() - self.last_tx >= 8.0:
                        self.cmd_id += 1
                        self._send_json({"type": 7, "cmdId": self.cmd_id})
                except Exception:
                    self.closed = True
                    return

    def start(self) -> None:
        self.stop.clear()
        self.thread = threading.Thread(target=self._keepalive_loop, name="wsrelay-keepalive", daemon=True)
        self.thread.start()

    # -- commands -------------------------------------------------------
    def send_step(self, value: int, channel_no: int) -> None:
        with self.lock:
            try:
                if self.closed or self.sock is None or self.reader is None:
                    raise EOFError("连接未建立")
                self._drain_locked(0.02)
                if self.closed:
                    raise EOFError("连接已断开")
                payload = {
                    "cmdId": 1,
                    "type": 3,
                    "cameraId": self.camera_id,
                    "channelNo": int(channel_no),
                    "msg": {
                        "msgSession": int.from_bytes(os.urandom(4), "big") % 1_000_000_000,
                        "msgSequence": 0,
                        "msgTimeStamp": int(time.time() * 1000),
                        "msgCategory": "camera",
                        "msgContent": {
                            "request": 1793,
                            "requestParams": {"value": value},
                            "subRequest": 5,
                        },
                    },
                }
                self._send_json(payload)
            except (OSError, EOFError, ssl.SSLError, RelayError) as exc:
                self._close_locked()
                raise RelayError(str(exc) or type(exc).__name__, "wsrelay_closed") from None


_SESSIONS: dict[str, _Session] = {}
_SESSIONS_LOCK = threading.RLock()


def _session(camera_id: str, token: str, product_key: str) -> _Session:
    with _SESSIONS_LOCK:
        current = _SESSIONS.get(camera_id)
        if current is not None and (current.token != token or current.product_key != product_key):
            with current.lock:
                current._close_locked()
            _SESSIONS.pop(camera_id, None)
            current = None
        if current is None:
            current = _Session(camera_id, token, product_key)
            _SESSIONS[camera_id] = current
        return current


def send_v1_ptz(camera_id: str, token: str, product_key: str, direction: int, channel_no: str = "") -> None:
    """Send one step-PTZ command (direction: 1 up, 2 down, 3 left, 4 right)."""
    value = {1: 3, 2: 4, 3: 1, 4: 2}.get(direction)
    if value is None:
        raise RelayError("无效的云台方向", "bad_direction")
    try:
        channel = int(channel_no) if str(channel_no).strip() else 0
    except ValueError:
        channel = 0
    last_error: RelayError | None = None
    for _ in (0, 1):
        with _SESSIONS_LOCK:
            session = _session(camera_id, token, product_key)
            with session.lock:
                is_new = session.closed or session.sock is None
            if is_new:
                try:
                    session.connect()
                    session.start()
                except RelayError as exc:
                    with session.lock:
                        session._close_locked()
                    _SESSIONS.pop(camera_id, None)
                    raise exc
                except Exception as exc:
                    with session.lock:
                        session._close_locked()
                    _SESSIONS.pop(camera_id, None)
                    reason = getattr(exc, "strerror", None) or str(exc) or type(exc).__name__
                    raise RelayError(reason, "wsrelay_unreachable") from None
            try:
                session.send_step(value, channel)
                return
            except RelayError as exc:
                last_error = exc
                with _SESSIONS_LOCK:
                    if _SESSIONS.get(camera_id) is session:
                        _SESSIONS.pop(camera_id, None)
    raise last_error or RelayError("中继连接已断开", "wsrelay_closed")


def reset_sessions() -> None:
    """Drop every cached relay socket (used on account logout/shutdown/tests)."""
    with _SESSIONS_LOCK:
        for session in _SESSIONS.values():
            with session.lock:
                session._close_locked()
        _SESSIONS.clear()
