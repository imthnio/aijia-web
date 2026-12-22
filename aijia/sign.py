"""Request signing used by the YDKJ web endpoints of 移动爱家.

The constants and algorithms mirror the official clients and were verified
against the live ``queryLgToken`` endpoint (see tests/test_sign.py).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import random
import re
import secrets
import string
import time
import urllib.parse

VSS_BASE = "https://video.komect.com"
VSS_TENANT = "95667344"
VSS_APPKEY = "VBM25nuRMSJj"
VSS_SECRET = "gXdmxU485rTJaHw7"

H5_BASE = "https://h5player-lf.camera.komect.com"
H5_SECRET = "html5_open_api_check_secret"
PRODUCT_KEY = "148cd55a-2eb"

BIZ_SECRET = "r8rw4d1kjwqgqqto9dwsq3ew0ip2np1b"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36"
)

_ALNUM = string.ascii_lowercase + string.digits


def md5_hex(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def nonce6() -> str:
    return "".join(secrets.choice(_ALNUM) for _ in range(6))


def js_uri(value: str) -> str:
    """encodeURIComponent equivalent (minus the extra '*' escaping quirk)."""
    return urllib.parse.quote(str(value), safe="!'()*~-._").replace("*", "%2A")


_JS_ESCAPE_SAFE = frozenset(string.ascii_letters + string.digits + "@*_+-./")
_JS_UNESCAPE_RE = re.compile(r"%u([0-9a-fA-F]{4})|%([0-9a-fA-F]{2})")


def js_escape(value: str) -> str:
    """JavaScript escape() equivalent (%XX for <=0xFF, %uXXXX for >0xFF)."""
    out = []
    for ch in value:
        if ch in _JS_ESCAPE_SAFE:
            out.append(ch)
        else:
            code = ord(ch)
            if code <= 0xFF:
                out.append("%%%02X" % code)
            else:
                out.append("%%u%04X" % code)
    return "".join(out)


def js_unescape(value: str) -> str:
    """JavaScript unescape() equivalent, handling both %XX and %uXXXX."""
    return _JS_UNESCAPE_RE.sub(
        lambda m: chr(int(m.group(1) or m.group(2), 16)),
        value,
    )


def vss_sign(method: str, params: dict) -> str:
    """HMAC-SHA256 canonical request signature used by the VSS gateway."""
    parts = []
    for key in sorted(params):
        parts.append(js_uri(key) + "=" + js_uri(str(params[key])))
    canonical = method.upper() + "&" + js_uri("/") + "&" + js_uri("&".join(parts))
    digest = hmac.new(
        (VSS_SECRET + "&").encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def _stringify_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def h5_sign(params: dict) -> str:
    buf = [H5_SECRET]
    for key in sorted(params):
        if key == "signature" or params[key] is None:
            continue
        buf.append(key + "=" + _stringify_value(params[key]))
    return md5_hex("".join(buf))


def h5_encode(obj_json: str) -> str:
    half = len(obj_json) // 2
    rotated = obj_json[half:] + obj_json[:half]
    escaped = js_escape(rotated)
    b64 = base64.b64encode(escaped.encode("ascii")).decode("ascii")
    prefix = base64.b64encode(str(secrets.randbelow(10**10) + 10**10).encode()).decode()
    return prefix[:10] + b64


def h5_decode(text: str) -> str:
    if len(text) < 10:
        return text
    raw = base64.b64decode(text[10:]).decode("latin-1")
    try:
        escaped = js_unescape(raw)
    except Exception:
        escaped = raw
    total = len(escaped)
    right = total // 2
    return escaped[total - right:] + escaped[:total - right]


def biz_query(params: dict, path: str) -> str:
    """Signed query string used by queryList (sign/time/nonce placed first)."""
    values = {k: str(v) for k, v in params.items()}
    values["nonce"] = str(random.randint(100000, 999999))
    values["time"] = str(int(time.time() * 1000))
    joined = "".join(k + values[k] for k in sorted(values)) + path + BIZ_SECRET
    original = "&".join(
        urllib.parse.quote_plus(str(k)) + "=" + urllib.parse.quote_plus(str(v))
        for k, v in params.items()
    )
    return (
        "sign=" + md5_hex(joined) + "&time=" + values["time"]
        + "&nonce=" + values["nonce"] + "&" + original
    )


def pc_signed_url(base_url: str, path: str, params: dict) -> str:
    """Signed URL used by live-address and keep-alive calls."""
    values = {k: str(v) for k, v in params.items()}
    values["nonce"] = str(random.randint(10000, 99999))
    values["time"] = str(int(time.time() * 1000))
    joined = "".join(k + values[k] for k in sorted(values)) + path + BIZ_SECRET
    values["sign"] = md5_hex(joined)
    query = "&".join(
        urllib.parse.quote_plus(k) + "=" + urllib.parse.quote_plus(v)
        for k, v in values.items()
    )
    return base_url.rstrip("/") + path + "?" + query


def web_sign_q(data: dict, path: str) -> str:
    """Returns sign/time/nonce for an official-web form POST."""
    values = dict(data)
    values["nonce"] = random.randint(100000, 999999)
    values["time"] = int(time.time() * 1000)
    joined = "".join(str(k) + str(values[k]) for k in sorted(values)) + path + BIZ_SECRET
    return "sign=" + md5_hex(joined) + "&time=" + str(values["time"]) + "&nonce=" + str(values["nonce"])


def web_signed_query(data: dict, path: str) -> str:
    """Signed query including business parameters (PTZ, capabilities)."""
    values = {k: str(v) for k, v in data.items()}
    values["nonce"] = str(random.randint(100000, 999999))
    values["time"] = str(int(time.time() * 1000))
    joined = "".join(k + values[k] for k in sorted(values)) + path + BIZ_SECRET
    values["sign"] = md5_hex(joined)
    return "&".join(
        urllib.parse.quote_plus(k) + "=" + urllib.parse.quote_plus(v)
        for k, v in values.items()
    )
