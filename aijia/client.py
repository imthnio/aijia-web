"""HTTP client for the YDKJ (云看家) service behind 移动爱家."""

from __future__ import annotations

import base64
import gzip
import http.client
import json
import os
import re
import secrets
import socket
import ssl
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import sign


class AijiaError(Exception):
    def __init__(self, message: str, code: str = "", http_status: int = 0):
        super().__init__(message)
        self.message = message
        self.code = str(code)
        self.http_status = http_status


def _compact(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _form(data: dict) -> bytes:
    return "&".join(
        urllib.parse.quote_plus(str(k)) + "=" + urllib.parse.quote_plus(str(v))
        for k, v in data.items()
    ).encode("utf-8")


def _normalize_ms(value) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return 0
    if number <= 0:
        return 0
    return number * 1000 if number < 99_999_999_999 else number


def _create_connection_ipv4_first(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    host, port = address
    err = None
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    infos.sort(key=lambda item: 0 if item[0] == socket.AF_INET else 1)
    for af, socktype, proto, _, sa in infos:
        sock = None
        try:
            sock = socket.socket(af, socktype, proto)
            if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sa)
            return sock
        except OSError as exc:
            err = exc
            if sock is not None:
                sock.close()
    if err is not None:
        raise err
    raise OSError("getaddrinfo returns an empty list")


class _IPv4FirstHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        self.sock = _create_connection_ipv4_first(
            (self.host, self.port), self.timeout, self.source_address
        )
        if self._tunnel_host:
            self._tunnel()
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host)


class _IPv4FirstHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_IPv4FirstHTTPSConnection, req, context=self._context)


_URL_OPENER = urllib.request.build_opener(
    _IPv4FirstHTTPSHandler(context=ssl.create_default_context())
)


def _ws_connect(host: str, port: int, path: str = "/", timeout: float = 8.0) -> ssl.SSLSocket:
    raw = _create_connection_ipv4_first((host, port), timeout=timeout)
    sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
    sock.settimeout(timeout)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    req = (
        "GET %s HTTP/1.1\r\n"
        "Host: %s:%d\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Key: %s\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        "Origin: https://video.komect.com\r\n\r\n"
    ) % (path, host, port, key)
    sock.sendall(req.encode("ascii"))
    hdr = b""
    while b"\r\n\r\n" not in hdr:
        chunk = sock.recv(4096)
        if not chunk:
            sock.close()
            raise OSError("WebSocket 握手失败")
        hdr += chunk
    if b"101" not in hdr.split(b"\r\n", 1)[0]:
        sock.close()
        raise OSError("WebSocket 握手被拒绝")
    return sock


def _ws_send(sock: ssl.SSLSocket, data: bytes | str, opcode: int = 1) -> None:
    if isinstance(data, str):
        data = data.encode("utf-8")
    mask = os.urandom(4)
    header = bytearray([0x80 | opcode])
    n = len(data)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", n))
    header.extend(mask)
    masked = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
    sock.sendall(bytes(header) + masked)


def _ws_recv(sock: ssl.SSLSocket, timeout: float = 8.0) -> tuple[int, bytes]:
    sock.settimeout(timeout)

    def rx(count: int) -> bytes:
        buf = bytearray()
        while len(buf) < count:
            chunk = sock.recv(count - len(buf))
            if not chunk:
                raise EOFError("WebSocket 连接已关闭")
            buf.extend(chunk)
        return bytes(buf)

    b1, b2 = rx(2)
    n = b2 & 0x7F
    if n == 126:
        n = struct.unpack("!H", rx(2))[0]
    elif n == 127:
        n = struct.unpack("!Q", rx(8))[0]
    mask_key = rx(4) if (b2 & 0x80) else None
    payload = rx(n)
    if mask_key:
        payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    return b1 & 0x0F, payload


class YdkjClient:
    def __init__(self, device_id: str | None = None):
        self.device_id = device_id or uuid.uuid4().hex

    # ------------------------------------------------------------------ HTTP
    def _http(
        self,
        method: str,
        url: str,
        headers: dict | None = None,
        body: bytes | None = None,
        timeout: float = 25,
        parse: bool = True,
    ) -> dict:
        request = urllib.request.Request(url, data=body, method=method)
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with _URL_OPENER.open(request, timeout=timeout) as response:
                raw = response.read()
                if response.headers.get("Content-Encoding", "").lower().find("gzip") >= 0:
                    raw = gzip.decompress(raw)
                text = raw.decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            try:
                text = exc.read().decode("utf-8", "replace")
            except Exception:
                text = ""
            raise AijiaError("上游服务返回 HTTP %s" % exc.code, http_status=exc.code) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise AijiaError("连接爱家服务失败：%s" % reason) from None
        if not parse:
            return text
        try:
            data = json.loads(text)
        except ValueError:
            raise AijiaError("上游返回了非 JSON 响应", code="bad_response") from None
        if not isinstance(data, dict):
            raise AijiaError("上游响应格式异常", code="bad_response")
        return data

    def _base_headers(self) -> dict:
        return {
            "Accept": "application/json, text/plain, */*",
            "appname": "ydkj",
            "AppName": "ydkj",
            "version": "1.8.0",
            "Version": "1.8.0",
            "appversion": "8.0.0",
            "AppVersion": "8.0.0",
            "devicetype": "WEB",
            "DeviceType": "WEB",
            "deviceid": self.device_id,
            "User-Agent": sign.UA,
            "Origin": sign.VSS_BASE,
            "Referer": sign.VSS_BASE + "/ydkj/",
        }

    # ------------------------------------------------------------- VSS gateway
    def _vss_post(self, path: str, body: dict, auth_token: str | None = None) -> dict:
        timestamp = str(int(time.time() * 1000))
        nonce = sign.nonce6()
        content = _compact(body)
        signed = {
            "timestamp": timestamp,
            "nonce": nonce,
            "tenantCode": sign.VSS_TENANT,
            "appKey": sign.VSS_APPKEY,
            "deviceId": self.device_id,
            "deviceType": "WEB",
        }
        if auth_token is not None:
            signed["authorizationToken"] = auth_token
        signed["content"] = content
        vss_signature = sign.vss_sign("POST", signed)
        headers = self._base_headers()
        headers.update(
            {
                "Content-Type": "application/json",
                "vss-app-key": sign.VSS_APPKEY,
                "vss-device-id": self.device_id,
                "vss-device-type": "WEB",
                "vss-tenant-code": sign.VSS_TENANT,
                "vss-timestamp": timestamp,
                "vss-nonce": nonce,
                "vss-sign": vss_signature,
            }
        )
        if auth_token is not None:
            headers["AuthorizationToken"] = auth_token
            headers["authorizationtoken"] = auth_token
            headers["vss-authorization-token"] = auth_token
        return self._http(
            "POST", sign.VSS_BASE + path, headers, content.encode("utf-8")
        )

    # -------------------------------------------------------------- h5player
    def _h5_post(self, path: str, params: dict) -> dict:
        values = {k: v for k, v in params.items() if v is not None}
        values["_timestamp"] = int(time.time() * 1000)
        values["signature"] = sign.h5_sign(values)
        encoded = sign.h5_encode(_compact(values))
        body = ("_paramStr_=" + urllib.parse.quote_plus(encoded, safe="")).encode("ascii")
        headers = {
            "User-Agent": sign.UA,
            "Origin": sign.VSS_BASE,
            "Referer": sign.VSS_BASE + "/",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        raw = self._http("POST", sign.H5_BASE + path, headers, body, parse=False).strip()
        # The gateway returns a rotated/encoded JSON string, occasionally plain JSON.
        data = None
        try:
            data = json.loads(sign.h5_decode(raw))
        except Exception:
            try:
                data = json.loads(raw)
            except Exception:
                data = None
        if not isinstance(data, dict):
            raise AijiaError("h5player 响应格式异常", code="bad_response")
        return data

    # -------------------------------------------------------------- web POST
    def _web_post(self, path: str, data: dict, token: str) -> dict:
        query = sign.web_sign_q(data, path)
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "AppName": "ydkj",
            "DeviceId": str(uuid.uuid4()),
            "Version": "1.0.0",
            "DeviceType": "WEB",
            "AuthorizationToken": token,
            "Origin": sign.VSS_BASE,
            "Referer": sign.VSS_BASE + "/ydkj/",
        }
        return self._http("POST", sign.VSS_BASE + path + "?" + query, headers, _form(data))

    # ---------------------------------------------------------------- login
    def query_qrcode(self) -> dict:
        body = {
            "clientId": "YDKJ-WEB",
            "packageName": "com.cmcc.ydkj.web",
            "deviceUuid": self.device_id,
        }
        data = self._vss_post("/vss/biz/gateway/auth/login/queryLgToken", body)
        if data.get("code") != 0 or not isinstance(data.get("data"), str):
            raise AijiaError("获取登录二维码失败：%s" % (data.get("msg") or "未知错误"), code=str(data.get("code", "")))
        qr_url = data["data"]
        if "token=" not in qr_url:
            raise AijiaError("登录二维码地址缺少 token")
        token = qr_url.split("token=", 1)[1].split("&", 1)[0]
        if not token:
            raise AijiaError("登录二维码地址缺少 token")
        return {"qr_url": qr_url, "qr_token": token}

    def poll_login(self, qr_token: str) -> dict:
        try:
            data = self._vss_post(
                "/vss/biz/gateway/auth/login/authByLgToken",
                {"token": qr_token, "deviceUuid": self.device_id},
            )
        except AijiaError as exc:
            return {"state": "waiting", "message": exc.message}
        if data.get("code") == 0 and isinstance(data.get("data"), dict):
            payload = data["data"]
            token = str(payload.get("token") or "")
            phone = str(payload.get("phone") or "")
            if token and phone:
                return {
                    "state": "success",
                    "phone": phone,
                    "vss_token": token,
                    "vss_expire": _normalize_ms(payload.get("expired") or payload.get("expireDate")),
                }
            return {"state": "waiting", "message": "已在手机确认，正在完成登录…"}
        message = str(data.get("msg") or data.get("message") or "等待扫码")
        if any(word in message for word in ("二维码", "失效", "过期")):
            return {"state": "expired", "message": message}
        if str(data.get("code")) == "202006":
            message = "等待手机扫码确认"
        return {"state": "waiting", "message": message}

    def third_login(self, phone: str, vss_token: str) -> dict:
        extra = _compact(
            {
                "token": vss_token,
                "phone": phone,
                "deviceType": "WEB",
                "deviceId": self.device_id,
                "appName": "ydkj",
                "version": "1.0.0",
            }
        )
        params = {
            "productKey": sign.PRODUCT_KEY,
            "account": phone,
            "loginType": "BiFang",
            "extra": extra,
        }
        data = self._h5_post("/h5player/api/open/cloud/thirdLogin", params)
        if str(data.get("code")) != "200" or not isinstance(data.get("data"), dict):
            raise AijiaError("换取播放令牌失败：%s" % (data.get("msg") or data.get("message") or data.get("code")))
        return data["data"]

    def refresh_vss_token(self, phone: str, refresh_token: str, vss_token: str) -> dict:
        data = self._web_post(
            "/user/login/refreshToken",
            {"phone": phone, "refreshToken": refresh_token},
            vss_token,
        )
        if str(data.get("code")) not in ("0", "1008"):
            raise AijiaError("续期登录令牌失败：%s" % (data.get("msg") or data.get("message") or data.get("code")))
        payload = data.get("data") if isinstance(data.get("data"), dict) else {}
        if not payload.get("token"):
            raise AijiaError("续期响应缺少 token")
        return payload

    # --------------------------------------------------------------- devices
    def get_devices(self, phone: str, vss_token: str) -> list[dict]:
        path = "/camera/core/api/bind/queryList"
        query = sign.biz_query({"user_id": phone, "page": 0, "number": 200}, path)
        headers = self._base_headers()
        headers.update(
            {
                "cache-control": "no-cache",
                "pragma": "no-cache",
                "expires": "-1",
                "authorizationtoken": vss_token,
                "AuthorizationToken": vss_token,
            }
        )
        data = self._http("GET", sign.VSS_BASE + path + "?" + query, headers)
        if data.get("code") != 0:
            raise AijiaError("获取设备列表失败：%s" % (data.get("msg") or data.get("message") or "未知错误"), code=str(data.get("code", "")))
        devices = []
        for raw in data.get("data") or []:
            if not isinstance(raw, dict) or not raw.get("mac_id"):
                continue
            ptz = False
            for item in raw.get("functionConfig") or []:
                if isinstance(item, dict) and str(item.get("functionId")) == "1" and str(item.get("switchKey", "")).lower() == "on":
                    ptz = True
                    break
            devices.append(
                {
                    "mac_id": str(raw["mac_id"]),
                    "name": str(raw.get("mac_name") or raw["mac_id"]),
                    "model": str(raw.get("mac_model") or raw.get("mac_type") or "智能摄像头"),
                    "cloud_status": raw.get("cloud_status", 0),
                    "jwtoken": str(raw.get("jwtoken") or ""),
                    "base_url": str(raw.get("baseUrl") or ""),
                    "support_ptz": ptz,
                    "is_v2": True,
                }
            )
        return devices

    @staticmethod
    def _parse_v1_ptz(raw: dict) -> bool:
        support = raw.get("supportValues")
        if isinstance(support, dict):
            if str(support.get("PtzHorizontal", "")) == "1" and str(support.get("PtzVertical", "")) == "1":
                return True
        comment = str(raw.get("comment") or "")
        if comment:
            match = re.search(r"['\"]?FEATURE['\"]?\s*:\s*(\d+)", comment)
            if match:
                try:
                    feature = int(match.group(1))
                    return (65519 | feature) == 65535
                except ValueError:
                    pass
        return False

    def get_v1_devices(self, sd_token: str) -> list[dict]:
        """Fetch V1 (h5player / WebPlayer) cameras using sdToken."""
        if not sd_token:
            return []
        data = self._h5_post(
            "/h5player/api/open/esd/deviceList",
            {
                "token": sd_token,
                "productKey": sign.PRODUCT_KEY,
                "settingCodes": _compact([501, 500, 2067, 1086, 2045]),
            },
        )
        if str(data.get("code", "")) != "0":
            raise AijiaError(
                "获取设备列表失败：%s" % (data.get("msg") or data.get("memo") or data.get("code") or "未知错误"),
                code=str(data.get("code", "")),
            )
        payload = data.get("data") if isinstance(data.get("data"), dict) else {}
        devices = []
        for raw in payload.get("devicelist") or []:
            if not isinstance(raw, dict) or not raw.get("deviceid"):
                continue
            settings = raw.get("settingValues") if isinstance(raw.get("settingValues"), dict) else {}
            model_kind = str(settings.get("model") or "")
            if model_kind and model_kind.upper() != "IPC":
                continue
            online = (
                str(raw.get("onlineStatus") or "").lower() == "available"
                and str(raw.get("deviceStatus") or "").lower() == "on"
            )
            name = str(raw.get("devicename") or raw.get("devicetitle") or raw["deviceid"])
            model = str(settings.get("deviceType") or raw.get("cameraModelId") or "智能摄像头")
            devices.append(
                {
                    "mac_id": str(raw["deviceid"]),
                    "name": name,
                    "model": model,
                    "cloud_status": 1 if online else 0,
                    "jwtoken": "",
                    "base_url": "",
                    "support_ptz": self._parse_v1_ptz(raw),
                    "is_v2": False,
                    "region": str(raw.get("region") or ""),
                    "channel_no": str(raw.get("channelNo") or ""),
                    "share_id": str(raw.get("shareid") or ""),
                    "unified_id": str(raw.get("unifiedId") or ""),
                    "iplist": raw.get("iplist") if isinstance(raw.get("iplist"), list) else [],
                }
            )
        return devices

    def _v1_resolve_token(self, dev: dict, sd_token: str) -> str:
        share_id = str(dev.get("share_id") or "")
        if not share_id:
            return sd_token
        try:
            data = self._h5_post(
                "/h5player/api/open/cloud/shareIdToToken",
                {
                    "productKey": sign.PRODUCT_KEY,
                    "token": sd_token,
                    "deviceId": dev["mac_id"],
                    "shareId": share_id,
                },
            )
            payload = data.get("data") if isinstance(data.get("data"), dict) else {}
            if payload.get("token"):
                return str(payload["token"])
        except AijiaError:
            pass
        return sd_token

    def _v1_player_config(self, dev: dict, token: str) -> tuple[str, str]:
        region = str(dev.get("region") or "")
        release_version = "dev_version"
        server_host = ""
        try:
            cfg = self._h5_post(
                "/h5player/api/open/config",
                {
                    "productKey": sign.PRODUCT_KEY,
                    "token": token,
                    "deviceId": dev["mac_id"],
                    "channelNo": str(dev.get("channel_no") or ""),
                },
            )
            payload = cfg.get("data") if isinstance(cfg.get("data"), dict) else {}
            region_map = payload.get("html5PlayerRegionServer")
            if isinstance(region_map, dict):
                server_host = str(region_map.get(region) or region_map.get("*") or "")
            if payload.get("releaseVersion"):
                release_version = str(payload["releaseVersion"])
        except AijiaError:
            pass
        if not server_host:
            if region:
                server_host = region.replace("/cds", "").strip("/")
            else:
                server_host = sign.H5_BASE.split("://", 1)[-1].strip("/")
        if server_host.startswith("http://") or server_host.startswith("https://"):
            server_host = server_host.split("://", 1)[1]
        return server_host.rstrip("/"), release_version

    @staticmethod
    def _v1_channel_name(dev: dict) -> str:
        for item in dev.get("iplist") or []:
            if isinstance(item, dict) and item.get("channelname"):
                return str(item["channelname"])
        return "720p"

    def get_v1_live_data(self, dev: dict, sd_token: str) -> dict:
        if not sd_token:
            raise AijiaError("播放令牌未就绪，请重新登录爱家账号", code="token_missing")
        token = self._v1_resolve_token(dev, sd_token)
        server_host, release_version = self._v1_player_config(dev, token)
        channel = self._v1_channel_name(dev)
        relay_data = self._h5_post(
            "/h5player/api/open/lookup/getRelayIp",
            {
                "productKey": sign.PRODUCT_KEY,
                "token": token,
                "deviceId": dev["mac_id"],
                "channelNo": str(dev.get("channel_no") or ""),
                "channel": channel,
            },
        )
        if str(relay_data.get("code", "")) != "0" or not isinstance(relay_data.get("data"), dict):
            raise AijiaError(
                "获取直播中继地址失败：%s" % (relay_data.get("msg") or relay_data.get("code") or "未知错误"),
                code=str(relay_data.get("code", "")),
            )
        relay = relay_data["data"]
        host = str(relay.get("privateip") or relay.get("relayhost") or "")
        port = str(relay.get("relayport") or "")
        relay_server = "%s:%s" % (host, port) if host and port else ""
        if not relay_server:
            raise AijiaError("摄像头当前未分配中继地址，请确认设备在线", code="no_relay")
        params = {
            "requestTime": str(int(time.time() * 1000)),
            "productKey": sign.PRODUCT_KEY,
            "deviceId": dev["mac_id"],
            "channelNo": str(dev.get("channel_no") or ""),
            "token": token,
            "hasAudio": "true",
            "region": str(dev.get("region") or ""),
            "isPermanentStorage": "false",
            "channel": str(relay.get("channelname") or channel),
            "deviceName": "",
            "clientId": "WEBCLIENT_H5_" + secrets.token_hex(6),
            "shareId": str(dev.get("share_id") or ""),
            "relayServer": relay_server,
            "isSDCardPlayback": "false",
            "preConnect": "false",
            "releaseVersion": release_version,
            "isSupportWASM": "1",
        }
        encoded = sign.h5_encode(_compact(params))
        url = "https://%s/h5player/live?_paramStr_=%s" % (server_host, urllib.parse.quote(encoded, safe=""))
        return {"url": url, "stream_format": "h5wasm"}

    def get_v1_playback_channels(self, dev: dict, start_sec: int, end_sec: int, sd_token: str) -> list[dict]:
        if not sd_token:
            raise AijiaError("播放令牌未就绪，请重新登录爱家账号", code="token_missing")
        token = self._v1_resolve_token(dev, sd_token)
        channel_map = {"1080p": "3", "720p": "2", "qvga": "1"}
        channel_id = channel_map.get(self._v1_channel_name(dev).lower(), "2")
        data = self._h5_post(
            "/h5player/api/open/cloud/sectionList",
            {
                "region": str(dev.get("region") or ""),
                "channelNo": str(dev.get("channel_no") or ""),
                "channelId": channel_id,
                "productKey": sign.PRODUCT_KEY,
                "deviceId": dev["mac_id"],
                "pageSize": 200,
                "token": token,
                "startTime": int(start_sec),
                "endTime": int(end_sec),
            },
        )
        if str(data.get("code", "")) != "0":
            raise AijiaError(
                "查询云回放失败：%s" % (data.get("msg") or data.get("code") or "未知错误"),
                code=str(data.get("code", "")),
            )
        payload = data.get("data") if isinstance(data.get("data"), dict) else {}
        out = []
        for item in payload.get("section_list") or []:
            if not isinstance(item, dict):
                continue
            try:
                start = int(item.get("start_time") or 0)
                end = int(item.get("end_time") or 0)
            except (TypeError, ValueError):
                continue
            if end > start:
                out.append({"start": start, "end": end})
        out.sort(key=lambda item: item["start"])
        return out

    def create_v1_playback(self, dev: dict, start_ms: int, end_ms: int, sd_token: str) -> dict:
        if not sd_token:
            raise AijiaError("播放令牌未就绪，请重新登录爱家账号", code="token_missing")
        token = self._v1_resolve_token(dev, sd_token)
        server_host, release_version = self._v1_player_config(dev, token)
        channel_map = {"1080p": "3", "720p": "2", "qvga": "1"}
        channel_id = channel_map.get(self._v1_channel_name(dev).lower(), "2")
        params = {
            "requestTime": str(int(time.time() * 1000)),
            "productKey": sign.PRODUCT_KEY,
            "deviceId": dev["mac_id"],
            "channelNo": str(dev.get("channel_no") or ""),
            "token": token,
            "hasAudio": "true",
            "region": str(dev.get("region") or ""),
            "isPermanentStorage": "false",
            "startTime": str(int(start_ms // 1000)),
            "endTime": str(int(end_ms // 1000)),
            "downloadServer": "",
            "channelId": channel_id,
            "isSDCardPlayback": "false",
            "preConnect": "false",
            "releaseVersion": release_version,
            "isSupportWASM": "1",
        }
        encoded = sign.h5_encode(_compact(params))
        url = "https://%s/h5player/playback?_paramStr_=%s" % (server_host, urllib.parse.quote(encoded, safe=""))
        return {"url": url, "stream_format": "h5wasm"}

    def get_v1_sd_playback_channels(self, dev: dict, start_sec: int, end_sec: int, sd_token: str) -> list[dict]:
        """Query SD card recording segments for a V1 camera over WSS /h5player/live."""
        if not sd_token:
            raise AijiaError("播放令牌未就绪，请重新登录爱家账号", code="token_missing")
        token = self._v1_resolve_token(dev, sd_token)
        server_host, release_version = self._v1_player_config(dev, token)
        channel = self._v1_channel_name(dev)
        relay_data = self._h5_post(
            "/h5player/api/open/lookup/getRelayIp",
            {
                "productKey": sign.PRODUCT_KEY,
                "token": token,
                "deviceId": dev["mac_id"],
                "channelNo": str(dev.get("channel_no") or ""),
                "channel": channel,
            },
        )
        if str(relay_data.get("code", "")) != "0" or not isinstance(relay_data.get("data"), dict):
            raise AijiaError("获取内存卡中继地址失败", code=str(relay_data.get("code", "")))
        relay = relay_data["data"]
        rhost = str(relay.get("privateip") or relay.get("relayhost") or "")
        rport = str(relay.get("relayport") or "")
        relay_server = "%s:%s" % (rhost, rport) if rhost and rport else ""
        if not relay_server:
            raise AijiaError("摄像头当前未分配中继地址，请确认设备在线", code="no_relay")
        params = {
            "requestTime": str(int(time.time() * 1000)),
            "productKey": sign.PRODUCT_KEY,
            "deviceId": dev["mac_id"],
            "channelNo": str(dev.get("channel_no") or ""),
            "token": token,
            "hasAudio": "true",
            "region": str(dev.get("region") or ""),
            "isPermanentStorage": "false",
            "channel": str(relay.get("channelname") or channel),
            "deviceName": "",
            "clientId": "WEBCLIENT_H5_PLAYBACK_" + secrets.token_hex(6),
            "shareId": str(dev.get("share_id") or ""),
            "relayServer": relay_server,
            "isSDCardPlayback": "true",
            "preConnect": "true",
            "releaseVersion": release_version,
            "isSupportWASM": "1",
        }
        query = "_paramStr_=" + urllib.parse.quote(sign.h5_encode(_compact(params)), safe="")
        host, port = (server_host.rsplit(":", 1)[0], int(server_host.rsplit(":", 1)[1])) if ":" in server_host else (server_host, 443)
        sock = None
        try:
            sock = _ws_connect(host, port, "/h5player/live", timeout=10.0)
            _ws_send(sock, query, opcode=1)
            sent_req = False
            deadline = time.time() + 12.0
            while time.time() < deadline:
                op, payload = _ws_recv(sock, timeout=max(1.0, deadline - time.time()))
                if op == 8 or not payload:
                    break
                if op == 9:
                    _ws_send(sock, payload, opcode=10)
                    continue
                msg_type = payload[0]
                if msg_type == 4 and not sent_req:
                    sent_req = True
                    req_json = _compact({
                        "startTime": int(start_sec) * 1000,
                        "endTime": int(end_sec) * 1000,
                        "pageSize": 200,
                    })
                    encoded = urllib.parse.quote(req_json, safe="!'()*~-._").encode("ascii")
                    _ws_send(sock, bytes([100]) + encoded, opcode=2)
                elif msg_type == 5:
                    body = urllib.parse.unquote(payload[1:].decode("latin-1"))
                    parsed = json.loads(body)
                    out = []
                    for item in parsed.get("list") or []:
                        if not isinstance(item, dict):
                            continue
                        try:
                            s_ms = int(item.get("start_time") or 0)
                            e_ms = int(item.get("end_time") or 0)
                        except (TypeError, ValueError):
                            continue
                        s_sec = s_ms // 1000 if s_ms > 99_999_999_999 else s_ms
                        e_sec = e_ms // 1000 if e_ms > 99_999_999_999 else e_ms
                        if e_sec > s_sec:
                            out.append({"start": s_sec, "end": e_sec})
                    out.sort(key=lambda item: item["start"])
                    return out
            return []
        except (OSError, EOFError, ValueError) as exc:
            raise AijiaError("查询内存卡录像失败：%s" % exc, code="sd_query_failed") from None
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass

    def create_v1_sd_playback(self, dev: dict, start_ms: int, end_ms: int, sd_token: str) -> dict:
        if not sd_token:
            raise AijiaError("播放令牌未就绪，请重新登录爱家账号", code="token_missing")
        token = self._v1_resolve_token(dev, sd_token)
        server_host, release_version = self._v1_player_config(dev, token)
        channel = self._v1_channel_name(dev)
        channel_map = {"1080p": "3", "720p": "2", "qvga": "1"}
        channel_id = channel_map.get(channel.lower(), "2")
        relay_data = self._h5_post(
            "/h5player/api/open/lookup/getRelayIp",
            {
                "productKey": sign.PRODUCT_KEY,
                "token": token,
                "deviceId": dev["mac_id"],
                "channelNo": str(dev.get("channel_no") or ""),
                "channel": channel,
            },
        )
        if str(relay_data.get("code", "")) != "0" or not isinstance(relay_data.get("data"), dict):
            raise AijiaError("获取内存卡回放中继地址失败", code=str(relay_data.get("code", "")))
        relay = relay_data["data"]
        rhost = str(relay.get("privateip") or relay.get("relayhost") or "")
        rport = str(relay.get("relayport") or "")
        relay_server = "%s:%s" % (rhost, rport) if rhost and rport else ""
        if not relay_server:
            raise AijiaError("摄像头当前未分配中继地址，请确认设备在线", code="no_relay")
        params = {
            "requestTime": str(int(time.time() * 1000)),
            "productKey": sign.PRODUCT_KEY,
            "deviceId": dev["mac_id"],
            "channelNo": str(dev.get("channel_no") or ""),
            "token": token,
            "hasAudio": "true",
            "region": str(dev.get("region") or ""),
            "isPermanentStorage": "false",
            "startTime": str(int(start_ms)),
            "endTime": str(int(end_ms)),
            "downloadServer": "",
            "channelId": channel_id,
            "channel": str(relay.get("channelname") or channel),
            "deviceName": "",
            "clientId": "WEBCLIENT_H5_PLAYBACK_" + secrets.token_hex(6),
            "shareId": str(dev.get("share_id") or ""),
            "relayServer": relay_server,
            "playbackRate": "1",
            "isSDCardPlayback": "true",
            "preConnect": "false",
            "releaseVersion": release_version,
            "isSupportWASM": "1",
        }
        encoded = sign.h5_encode(_compact(params))
        url = "https://%s/h5player/live?_paramStr_=%s" % (server_host, urllib.parse.quote(encoded, safe=""))
        return {"url": url, "stream_format": "h5wasm"}

    def ptz_v1_control(self, dev: dict, direction: int, action: str, sd_token: str = "") -> dict:
        # V1 PTZ uses step control (subRequest=5) over wss://wsrelay.blurams.cn:50843.
        if action == "stop":
            return {"code": "0"}
        # Aijia Web directions: 1=up, 2=down, 3=left, 4=right
        # WebPlayer PTZ_STEP_DIRECTION: 0=reset, 1=left, 2=right, 3=up, 4=down
        dir_map = {1: 3, 2: 4, 3: 1, 4: 2}
        value = dir_map.get(direction)
        if value is None:
            raise AijiaError("无效的云台方向", code="bad_direction")
        if not sd_token:
            raise AijiaError("播放令牌未就绪，请重新登录爱家账号", code="token_missing")
        token = self._v1_resolve_token(dev, sd_token)
        sock = None
        try:
            sock = _ws_connect("wsrelay.blurams.cn", 50843, "/", timeout=3.0)
            _ws_send(sock, _compact({
                "type": 1,
                "token": token,
                "deviceId": "WEBCLIENT_H5_" + secrets.token_hex(6),
                "channelName": "websocket",
                "userName": "",
                "productKey": sign.PRODUCT_KEY,
            }), opcode=1)
            op, auth_raw = _ws_recv(sock, timeout=3.0)
            msg = {
                "cmdId": 1,
                "type": 3,
                "cameraId": dev["mac_id"],
                "msg": {
                    "msgSession": int(time.time() * 1000) % 1_000_000_000,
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
            if dev.get("channel_no"):
                msg["channelNo"] = int(dev["channel_no"])
            _ws_send(sock, _compact(msg), opcode=1)
            return {"code": "0", "ws": auth_raw.decode("utf-8", "replace")[:80]}
        except (OSError, EOFError) as exc:
            raise AijiaError(
                "当前服务器无法直连 V1 云台控制通道 wsrelay.blurams.cn:50843（海外服务器可能被上游屏蔽）",
                code="wsrelay_unreachable",
            ) from None
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass

    # ----------------------------------------------------------------- live
    @staticmethod
    def _device_headers(dev: dict) -> dict:
        return {
            "AuthorizationJwtoken": dev["jwtoken"],
            "authorizationjwtoken": dev["jwtoken"],
            "Accept": "application/json",
            "User-Agent": sign.UA,
            "Referer": "https://video.komect.com/",
        }

    def get_live_data(self, dev: dict) -> dict:
        if not dev.get("jwtoken") or not dev.get("base_url"):
            raise AijiaError("设备直播凭证尚未下发，请先在手机 App 中停止观看后重试", code="no_device_session")
        path = "/dcs/device/getLiveAddress"
        url = sign.pc_signed_url(dev["base_url"], path, {"macId": dev["mac_id"]})
        data = self._http("GET", url, self._device_headers(dev))
        if str(data.get("code", "0")) not in ("0", "200") or data.get("data") is None:
            raise AijiaError("获取直播地址失败：%s" % (data.get("msg") or data.get("message") or data.get("code")), code=str(data.get("code", "")))
        return data["data"] if isinstance(data["data"], dict) else data

    def keep_alive(self, dev: dict) -> dict:
        if not dev.get("jwtoken") or not dev.get("base_url"):
            raise AijiaError("设备凭证不可用", code="no_device_session")
        path = "/dcs/device/keepLiveAddress"
        url = sign.pc_signed_url(dev["base_url"], path, {"macId": dev["mac_id"]})
        headers = self._device_headers(dev)
        headers["Content-Type"] = "application/json"
        return self._http("POST", url, headers, b"", timeout=10)

    # ------------------------------------------------------------- playback
    def get_playback_channels(self, mac_id: str, start_sec: int, end_sec: int, vss_token: str) -> list[dict]:
        data = self._vss_post(
            "/vss/biz/gateway/camera_stream/appapi/playback/getLiveChannel",
            {"macId": mac_id, "startTime": int(start_sec), "endTime": int(end_sec)},
            vss_token,
        )
        if data.get("code") != 0:
            raise AijiaError("查询云回放失败：%s" % (data.get("msg") or data.get("message") or "未知错误"), code=str(data.get("code", "")))
        out = []
        for item in data.get("data") or []:
            if not isinstance(item, dict):
                continue
            try:
                start = int(item.get("start_time") or 0)
                end = int(item.get("end_time") or 0)
            except (TypeError, ValueError):
                continue
            if end > start:
                out.append({"start": start, "end": end})
        out.sort(key=lambda item: item["start"])
        return out

    def create_playback(self, mac_id: str, start_ms: int, end_ms: int, vss_token: str) -> str:
        data = self._vss_post(
            "/vss/biz/gateway/camera_stream/appapi/playback/createPlayback",
            {"macId": mac_id, "startTime": int(start_ms), "endTime": int(end_ms)},
            vss_token,
        )
        if data.get("code") != 0:
            raise AijiaError("创建云回放失败：%s" % (data.get("msg") or data.get("message") or "未知错误"), code=str(data.get("code", "")))
        payload = data.get("data")
        url = payload.get("url") if isinstance(payload, dict) else payload if isinstance(payload, str) else ""
        if not url:
            raise AijiaError("云回放未返回视频地址", code="bad_response")
        return str(url)

    # ------------------------------------------------------------------ PTZ
    def ptz_control(self, dev: dict, direction: int, action: str, sd_token: str, phone: str, ctrl_type: int = 0) -> dict:
        if not dev.get("base_url") or not dev.get("jwtoken"):
            raise AijiaError("云台控制凭证不可用，请重新进入监控页", code="no_device_session")
        path = "/dcs/device/ptzControl"
        query = sign.web_signed_query(
            {"action": action, "ctrlType": ctrl_type, "direction": direction, "macId": dev["mac_id"]},
            path,
        )
        headers = {
            "AuthorizationJwtoken": dev["jwtoken"],
            "authorizationjwtoken": dev["jwtoken"],
            "macId": dev["mac_id"],
            "AppName": "hejiaqin",
            "DeviceId": self.device_id,
            "Version": "6.11.1",
            "DeviceType": "ANDROID",
            "appVersion": "10.13.0",
            "PhoneNum": phone,
            "OsType": "14",
            "Accept": "*/*",
            "Accept-Encoding": "gzip",
            "Connection": "Keep-Alive",
            "User-Agent": "okhttp/4.11.0",
        }
        if sd_token:
            headers["AuthorizationToken"] = sd_token
            headers["authorizationtoken"] = sd_token
        data = self._http("GET", dev["base_url"].rstrip("/") + path + "?" + query, headers, timeout=4)
        code = str(data.get("code", ""))
        if code not in ("0", "200"):
            raise AijiaError("云台指令被拒绝：%s" % (data.get("message") or data.get("msg") or code), code=code)
        return data
