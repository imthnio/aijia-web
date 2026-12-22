"""Persistent AiJia account session with self-healing tokens."""

from __future__ import annotations

import json
import os
import threading
import time

from .client import AijiaError, YdkjClient, _normalize_ms


def _hours_left(expire_ms: int) -> float:
    if not expire_ms:
        return -1.0
    return (expire_ms - time.time() * 1000) / 3_600_000.0


class AccountManager:
    def __init__(self, data_dir: str, device_id: str):
        self.path = os.path.join(data_dir, "session.json")
        self.client = YdkjClient(device_id)
        self.lock = threading.RLock()
        self.creds: dict | None = None
        self.devices: list[dict] = []
        self._load()

    def _load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict) and data.get("phone") and data.get("vss_token"):
                self.creds = data
        except (OSError, ValueError):
            self.creds = None

    def _save(self) -> None:
        if self.creds is None:
            try:
                os.unlink(self.path)
            except OSError:
                pass
            return
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(self.creds, handle, ensure_ascii=False)
        os.replace(tmp, self.path)

    def is_logged_in(self) -> bool:
        with self.lock:
            return bool(self.creds and self.creds.get("vss_token") and self.creds.get("phone"))

    def public_status(self) -> dict:
        with self.lock:
            if not self.is_logged_in():
                return {"logged_in": False}
            phone = str(self.creds["phone"])
            masked = phone[:3] + "****" + phone[-4:] if len(phone) >= 7 else phone
            return {
                "logged_in": True,
                "phone": masked,
                "sd_token_valid": bool(self.creds.get("sd_token")),
            }

    def finish_login(self, phone: str, vss_token: str, vss_expire: int) -> None:
        now = int(time.time() * 1000)
        with self.lock:
            self.creds = {
                "device_id": self.client.device_id,
                "phone": phone,
                "vss_token": vss_token,
                "vss_expire": vss_expire or now + 3 * 86400_000,
                "sd_token": "",
                "refresh_token": "",
                "token_expire": 0,
                "saved_at": now,
            }
            self._save()
        try:
            self._refresh_sd(force=True)
        except AijiaError:
            # The base VSS login is still usable; sdToken is retried lazily.
            pass
        self.devices = []

    def logout(self) -> None:
        from . import wsrelay
        wsrelay.reset_sessions()
        with self.lock:
            self.creds = None
            self.devices = []
            self._save()

    def _refresh_vss(self, force: bool = False) -> None:
        with self.lock:
            if not self.creds or not self.creds.get("refresh_token"):
                return
            if not force and _hours_left(int(self.creds.get("vss_expire") or 0)) > 6:
                return
            phone = self.creds["phone"]
            refresh = self.creds["refresh_token"]
            current = self.creds["vss_token"]
        payload = self.client.refresh_vss_token(phone, refresh, current)
        with self.lock:
            if not self.creds:
                return
            self.creds["vss_token"] = str(payload["token"])
            if payload.get("refreshToken"):
                self.creds["refresh_token"] = str(payload["refreshToken"])
            expire = _normalize_ms(payload.get("expired") or payload.get("expireDate"))
            self.creds["vss_expire"] = expire or int(time.time() * 1000) + 3 * 86400_000
            self._save()

    def _refresh_sd(self, force: bool = False) -> None:
        with self.lock:
            if not self.creds or not self.creds.get("vss_token") or not self.creds.get("phone"):
                return
            if not force and self.creds.get("sd_token") and _hours_left(int(self.creds.get("token_expire") or 0)) > 48:
                return
            phone = self.creds["phone"]
            vss = self.creds["vss_token"]
        payload = self.client.third_login(phone, vss)
        token = str(payload.get("token") or "")
        if not token:
            raise AijiaError("播放令牌续期响应缺少 token")
        with self.lock:
            if not self.creds:
                return
            self.creds["sd_token"] = token
            if payload.get("refreshToken"):
                self.creds["refresh_token"] = str(payload["refreshToken"])
            expire = _normalize_ms(payload.get("expireDate") or payload.get("expired"))
            self.creds["token_expire"] = expire or int(time.time() * 1000) + 7 * 86400_000
            self._save()

    def _ensure_valid(self) -> None:
        with self.lock:
            if not self.creds:
                raise AijiaError("请先扫码登录爱家账号", code="not_logged_in")
            if not self.creds.get("sd_token"):
                try:
                    self._refresh_sd(force=True)
                except AijiaError:
                    pass
        try:
            self._refresh_vss()
        except AijiaError:
            pass
        try:
            self._refresh_sd()
        except AijiaError:
            pass

    @staticmethod
    def _looks_like_auth_error(exc: Exception) -> bool:
        message = (str(exc) + " " + str(getattr(exc, "code", ""))).lower()
        return any(word in message for word in ("token", "1011", "1008", "1014", "401", "5200004", "登录", "过期", "expired"))

    def _force_refresh(self) -> None:
        errors = []
        for action in (lambda: self._refresh_vss(force=True), lambda: self._refresh_sd(force=True)):
            try:
                action()
            except AijiaError as exc:
                errors.append(exc)
        if errors and not self.is_logged_in():
            raise errors[0]

    def get_devices(self) -> list[dict]:
        self._ensure_valid()
        with self.lock:
            if not self.creds:
                raise AijiaError("请先扫码登录爱家账号", code="not_logged_in")
            phone, vss, sd = self.creds["phone"], self.creds["vss_token"], self.creds.get("sd_token", "")
        v2_devices: list[dict] = []
        v1_devices: list[dict] = []
        v2_err: AijiaError | None = None
        v1_err: AijiaError | None = None
        try:
            v2_devices = self.client.get_devices(phone, vss)
        except AijiaError as exc:
            if self._looks_like_auth_error(exc):
                try:
                    self._force_refresh()
                    with self.lock:
                        phone, vss, sd = self.creds["phone"], self.creds["vss_token"], self.creds.get("sd_token", "")
                    v2_devices = self.client.get_devices(phone, vss)
                except AijiaError as retry_exc:
                    v2_err = retry_exc
            else:
                v2_err = exc
        if sd:
            try:
                v1_devices = self.client.get_v1_devices(sd)
            except AijiaError as exc:
                if self._looks_like_auth_error(exc):
                    try:
                        self._refresh_sd(force=True)
                        with self.lock:
                            sd = self.creds.get("sd_token", "") if self.creds else ""
                        v1_devices = self.client.get_v1_devices(sd)
                    except AijiaError as retry_exc:
                        v1_err = retry_exc
                else:
                    v1_err = exc
        if v2_err and (v1_err or not sd):
            raise v2_err
        seen = {item["mac_id"] for item in v2_devices}
        devices = list(v2_devices)
        for item in v1_devices:
            if item["mac_id"] not in seen:
                devices.append(item)
                seen.add(item["mac_id"])
        with self.lock:
            self.devices = devices
        return devices

    def _device(self, device_id: str) -> dict:
        with self.lock:
            for item in self.devices:
                if item.get("mac_id") == device_id:
                    return dict(item)
        devices = self.get_devices()
        for item in devices:
            if item.get("mac_id") == device_id:
                return dict(item)
        raise AijiaError("找不到该摄像头，请刷新设备列表", code="device_not_found")

    def get_live_data(self, device_id: str) -> tuple[dict, dict]:
        dev = self._device(device_id)
        if not dev.get("is_v2", True):
            self._ensure_valid()
            with self.lock:
                if not self.creds:
                    raise AijiaError("请先扫码登录爱家账号", code="not_logged_in")
                sd = self.creds.get("sd_token", "")
            try:
                return dev, self.client.get_v1_live_data(dev, sd)
            except AijiaError as exc:
                if not self._looks_like_auth_error(exc):
                    raise
                self._force_refresh()
                with self.lock:
                    sd = self.creds.get("sd_token", "") if self.creds else ""
                return dev, self.client.get_v1_live_data(dev, sd)
        try:
            return dev, self.client.get_live_data(dev)
        except AijiaError as exc:
            if exc.code == "no_device_session" or not self._looks_like_auth_error(exc):
                raise
            self._force_refresh()
            # getLiveAddress authenticates with the per-device jwtoken, which is
            # issued by queryList, so refetch the list before retrying.
            self.get_devices()
            dev = self._device(device_id)
            return dev, self.client.get_live_data(dev)

    def keep_alive(self, dev: dict) -> dict:
        if not dev.get("is_v2", True):
            return {}
        return self.client.keep_alive(dev)

    def playback_channels(self, device_id: str, start_sec: int, end_sec: int, source: str = "auto") -> tuple[list[dict], str]:
        self._ensure_valid()
        dev = self._device(device_id)
        with self.lock:
            if not self.creds:
                raise AijiaError("请先扫码登录爱家账号", code="not_logged_in")
            vss, sd = self.creds["vss_token"], self.creds.get("sd_token", "")
        if not dev.get("is_v2", True):
            if source == "sd":
                try:
                    return self.client.get_v1_sd_playback_channels(dev, start_sec, end_sec, sd), "sd"
                except AijiaError as exc:
                    if not self._looks_like_auth_error(exc):
                        raise
                    self._force_refresh()
                    with self.lock:
                        sd = self.creds.get("sd_token", "") if self.creds else ""
                    return self.client.get_v1_sd_playback_channels(dev, start_sec, end_sec, sd), "sd"
            cloud_segs: list[dict] = []
            try:
                cloud_segs = self.client.get_v1_playback_channels(dev, start_sec, end_sec, sd)
            except AijiaError as exc:
                if self._looks_like_auth_error(exc):
                    self._force_refresh()
                    with self.lock:
                        sd = self.creds.get("sd_token", "") if self.creds else ""
                    cloud_segs = self.client.get_v1_playback_channels(dev, start_sec, end_sec, sd)
                elif source == "cloud":
                    raise
            if source == "cloud" or cloud_segs:
                return cloud_segs, "cloud"
            # Auto fallback to SD card when no cloud recordings exist
            return self.client.get_v1_sd_playback_channels(dev, start_sec, end_sec, sd), "sd"
        try:
            return self.client.get_playback_channels(device_id, start_sec, end_sec, vss), "cloud"
        except AijiaError as exc:
            if not self._looks_like_auth_error(exc):
                raise
            self._force_refresh()
            with self.lock:
                vss = self.creds["vss_token"]
            return self.client.get_playback_channels(device_id, start_sec, end_sec, vss), "cloud"

    def create_playback(self, device_id: str, start_ms: int, end_ms: int, source: str = "cloud") -> dict:
        self._ensure_valid()
        dev = self._device(device_id)
        with self.lock:
            if not self.creds:
                raise AijiaError("请先扫码登录爱家账号", code="not_logged_in")
            vss, sd = self.creds["vss_token"], self.creds.get("sd_token", "")
        if not dev.get("is_v2", True):
            fn = self.client.create_v1_sd_playback if source == "sd" else self.client.create_v1_playback
            try:
                return fn(dev, start_ms, end_ms, sd)
            except AijiaError as exc:
                if not self._looks_like_auth_error(exc):
                    raise
                self._force_refresh()
                with self.lock:
                    sd = self.creds.get("sd_token", "") if self.creds else ""
                return fn(dev, start_ms, end_ms, sd)
        try:
            return {"url": self.client.create_playback(device_id, start_ms, end_ms, vss), "stream_format": "auto"}
        except AijiaError as exc:
            if not self._looks_like_auth_error(exc):
                raise
            self._force_refresh()
            with self.lock:
                vss = self.creds["vss_token"]
            return {"url": self.client.create_playback(device_id, start_ms, end_ms, vss), "stream_format": "auto"}

    def ptz(self, device_id: str, direction: int, action: str) -> dict:
        dev = self._device(device_id)
        with self.lock:
            if not self.creds:
                raise AijiaError("请先扫码登录爱家账号", code="not_logged_in")
            sd, phone = self.creds.get("sd_token", ""), self.creds["phone"]
        if not dev.get("is_v2", True):
            try:
                return self.client.ptz_v1_control(dev, direction, action, sd)
            except AijiaError as exc:
                if exc.code not in ("wsrelay_auth", "wsrelay_closed"):
                    raise
                # The relay rejected the playback token (or the socket died
                # between commands): renew it once and retry the same step.
                self._refresh_sd(force=True)
                with self.lock:
                    sd = self.creds.get("sd_token", "") if self.creds else ""
                return self.client.ptz_v1_control(dev, direction, action, sd)
        return self.client.ptz_control(dev, direction, action, sd, phone)

    def ptz_relay_config(self, device_id: str) -> dict:
        self._ensure_valid()
        dev = self._device(device_id)
        if dev.get("is_v2", True):
            raise AijiaError("该设备使用服务端直连云台", code="not_v1")
        with self.lock:
            if not self.creds:
                raise AijiaError("请先扫码登录爱家账号", code="not_logged_in")
            sd = self.creds.get("sd_token", "")
        if not sd:
            raise AijiaError("播放令牌未就绪，请重新登录爱家账号", code="token_missing")
        token = self.client._v1_resolve_token(dev, sd)
        from . import sign, wsrelay
        return {
            "ws_url": wsrelay.public_relay_url(),
            "token": token,
            "product_key": sign.PRODUCT_KEY,
            "camera_id": dev["mac_id"],
            "channel_no": str(dev.get("channel_no") or ""),
        }
