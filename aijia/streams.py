"""FFmpeg-backed HLS stream manager.

AiJia live addresses are continuous MPEG-TS (often HEVC) which browsers cannot
play directly. Each active view is transcoded to H.264/AAC HLS and served from
an unguessable, authenticated, same-origin URL.
"""

from __future__ import annotations

import json
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import threading
import time
import urllib.parse
import urllib.request

from .sign import UA

STREAM_ID_RE = re.compile(r"^[a-f0-9]{24}$")
SEGMENT_RE = re.compile(r"^seg_\d{6}\.ts$")


class StreamError(Exception):
    pass


def find_ffmpeg() -> str | None:
    configured = os.environ.get("FFMPEG_BIN")
    if configured:
        return configured if os.path.isfile(configured) and os.access(configured, os.X_OK) else None
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # optional local development convenience
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


class Stream:
    def __init__(self, stream_id, device_id, kind, directory, proc, log_handle, log_path, referer, mode="hls"):
        self.id = stream_id
        self.device_id = device_id
        self.kind = kind
        self.mode = mode
        self.directory = directory
        self.proc = proc
        self.log_handle = log_handle
        self.log_path = log_path
        self.referer = referer
        self.created = time.time()
        self.last_access = self.created
        self.stop_event = threading.Event()
        self.failed = False
        self.fmp4_init: bytes = b""
        self.fmp4_ready = threading.Event()
        self._sub_lock = threading.Lock()
        self._subscribers: set[queue.Queue] = set()

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=48)
        with self._sub_lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._sub_lock:
            self._subscribers.discard(q)

    def broadcast(self, chunk: bytes) -> None:
        with self._sub_lock:
            subs = list(self._subscribers)
        for q in subs:
            if q.full():
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
            try:
                q.put_nowait(chunk)
            except queue.Full:
                pass

    def close_subscribers(self) -> None:
        with self._sub_lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(None)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(None)
                except Exception:
                    pass


class StreamManager:
    def __init__(self, data_dir: str, account):
        self.account = account
        self.root = os.path.join(data_dir, "streams")
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        self.lock = threading.RLock()
        self.streams: dict[str, Stream] = {}
        self.live: dict[str, str] = {}
        self.ffmpeg = find_ffmpeg()
        self.live_idle = float(os.environ.get("AIJIA_LIVE_IDLE", "90"))
        self.playback_idle = float(os.environ.get("AIJIA_PLAYBACK_IDLE", "900"))
        self.closed = threading.Event()
        self._cleanup_stale()
        threading.Thread(target=self._reaper, name="stream-reaper", daemon=True).start()

    def _cleanup_stale(self) -> None:
        try:
            for name in os.listdir(self.root):
                path = os.path.join(self.root, name)
                if os.path.isdir(path) and STREAM_ID_RE.match(name):
                    shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass

    def available(self) -> bool:
        return bool(self.ffmpeg)

    def _build_command(self, st_dir: str, source_url: str, kind: str, referer: str, mode: str = "hls") -> list[str]:
        playlist = os.path.join(st_dir, "index.m3u8")
        segments = os.path.join(st_dir, "seg_%06d.ts")
        is_http = source_url.startswith("http://") or source_url.startswith("https://")
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin", "-y"]
        if is_http:
            cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "2"]
        cmd += ["-rw_timeout", "15000000", "-thread_queue_size", "512"]
        if is_http:
            cmd += [
                "-user_agent", UA,
                "-referer", referer,
                "-headers", "Origin: https://video.komect.com\r\nAccept: */*\r\nAccept-Language: zh-CN,zh;q=0.9\r\n",
            ]
        cmd += ["-analyzeduration", "500000", "-probesize", "65536", "-fflags", "+genpts+nobuffer+discardcorrupt", "-flags", "low_delay", "-i", source_url]
        width = os.environ.get("AIJIA_MAX_WIDTH", "1280")
        fps = os.environ.get("AIJIA_FPS", "15")
        bitrate = os.environ.get("AIJIA_VIDEO_BITRATE", "1600k")
        preset = os.environ.get("AIJIA_X264_PRESET", "ultrafast")
        if mode == "fmp4":
            gop = str(max(1, int(round(float(fps)))))
            cmd += [
                "-map", "0:v:0", "-an", "-sn", "-dn",
                "-vf", "scale=%s:-2" % width,
                "-c:v", "libx264", "-preset", preset, "-tune", "zerolatency",
                "-profile:v", "main", "-level", "3.1", "-pix_fmt", "yuv420p",
                "-r", fps, "-g", gop, "-keyint_min", gop, "-sc_threshold", "0",
                "-b:v", bitrate, "-maxrate", bitrate, "-bufsize", bitrate,
                "-max_muxing_queue_size", "1024", "-max_delay", "0",
                "-avoid_negative_ts", "make_zero",
                "-movflags", "frag_keyframe+empty_moov+default_base_moof+omit_tfhd_offset",
                "-frag_duration", "200000",
                "-f", "mp4", "pipe:1",
            ]
            return cmd
        cmd += ["-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]
        hls_time = os.environ.get("AIJIA_HLS_TIME", "1")
        gop = str(max(1, int(round(float(fps) * float(hls_time)))))
        cmd += [
            "-vf", "scale=%s:-2" % width,
            "-c:v", "libx264", "-preset", preset, "-tune", "zerolatency",
            "-profile:v", "main", "-pix_fmt", "yuv420p",
            "-r", fps, "-g", gop, "-keyint_min", gop, "-sc_threshold", "0",
            "-b:v", bitrate, "-maxrate", bitrate, "-bufsize", bitrate,
            "-c:a", "aac", "-b:a", "64k", "-ar", "44100", "-ac", "1",
            "-max_muxing_queue_size", "1024", "-max_delay", "0",
            "-avoid_negative_ts", "make_zero",
            "-f", "hls", "-hls_time", hls_time, "-hls_segment_filename", segments,
        ]
        if kind == "live":
            cmd += [
                "-hls_list_size", "5", "-hls_flags",
                "delete_segments+independent_segments+temp_file+omit_endlist", playlist,
            ]
        else:
            cmd += ["-hls_list_size", "0", "-hls_playlist_type", "event", "-hls_flags", "delete_segments+independent_segments+temp_file", playlist]
        return cmd

    def _build_pipe_command(self, st_dir: str, input_fmt: str, kind: str, mode: str = "hls") -> list[str]:
        playlist = os.path.join(st_dir, "index.m3u8")
        segments = os.path.join(st_dir, "seg_%06d.ts")
        width = os.environ.get("AIJIA_MAX_WIDTH", "1280")
        fps = os.environ.get("AIJIA_FPS", "15")
        bitrate = os.environ.get("AIJIA_VIDEO_BITRATE", "1600k")
        preset = os.environ.get("AIJIA_X264_PRESET", "ultrafast")
        if mode == "fmp4":
            gop = str(max(1, int(round(float(fps)))))
            return [
                self.ffmpeg, "-hide_banner", "-loglevel", "warning", "-y",
                "-probesize", "32768", "-analyzeduration", "200000",
                "-fflags", "+nobuffer+discardcorrupt", "-flags", "low_delay",
                "-use_wallclock_as_timestamps", "1",
                "-f", input_fmt, "-i", "pipe:0",
                "-map", "0:v:0", "-an", "-sn", "-dn",
                "-vf", "scale=%s:-2" % width,
                "-c:v", "libx264", "-preset", preset, "-tune", "zerolatency",
                "-profile:v", "main", "-level", "3.1", "-pix_fmt", "yuv420p",
                "-r", fps, "-g", gop, "-keyint_min", gop, "-sc_threshold", "0",
                "-b:v", bitrate, "-maxrate", bitrate, "-bufsize", bitrate,
                "-max_muxing_queue_size", "1024", "-max_delay", "0",
                "-avoid_negative_ts", "make_zero",
                "-movflags", "frag_keyframe+empty_moov+default_base_moof+omit_tfhd_offset",
                "-frag_duration", "200000",
                "-f", "mp4", "pipe:1",
            ]
        hls_time = os.environ.get("AIJIA_HLS_TIME", "1")
        gop = str(max(1, int(round(float(fps) * float(hls_time)))))
        cmd = [
            self.ffmpeg, "-hide_banner", "-loglevel", "warning", "-y",
            "-probesize", "32768", "-analyzeduration", "200000",
            "-fflags", "+nobuffer+discardcorrupt", "-flags", "low_delay",
            "-use_wallclock_as_timestamps", "1",
            "-f", input_fmt, "-i", "pipe:0",
            "-map", "0:v:0", "-sn", "-dn",
            "-vf", "scale=%s:-2" % width,
            "-c:v", "libx264", "-preset", preset, "-tune", "zerolatency",
            "-profile:v", "main", "-pix_fmt", "yuv420p",
            "-r", fps, "-g", gop, "-keyint_min", gop, "-sc_threshold", "0",
            "-b:v", bitrate, "-maxrate", bitrate, "-bufsize", bitrate,
            "-max_muxing_queue_size", "1024", "-max_delay", "0",
            "-avoid_negative_ts", "make_zero",
            "-f", "hls", "-hls_time", hls_time, "-hls_segment_filename", segments,
        ]
        if kind == "live":
            cmd += [
                "-hls_list_size", "5", "-hls_flags",
                "delete_segments+independent_segments+temp_file+omit_endlist", playlist,
            ]
        else:
            cmd += ["-hls_list_size", "0", "-hls_playlist_type", "event", "-hls_flags", "delete_segments+independent_segments+temp_file", playlist]
        return cmd

    @staticmethod
    def _fmp4_reader(stream: Stream, proc: subprocess.Popen) -> None:
        """Read fragmented MP4 boxes from FFmpeg stdout and broadcast to HTTP clients."""
        out = proc.stdout
        if out is None:
            stream.failed = True
            stream.fmp4_ready.set()
            stream.close_subscribers()
            return

        def read_exact(count: int) -> bytes:
            buf = bytearray()
            while len(buf) < count and not stream.stop_event.is_set():
                chunk = out.read(count - len(buf))
                if not chunk:
                    break
                buf.extend(chunk)
            return bytes(buf)

        init_buf = bytearray()
        pending_moof = b""
        try:
            while not stream.stop_event.is_set():
                hdr = read_exact(8)
                if len(hdr) < 8:
                    break
                box_size = int.from_bytes(hdr[:4], "big")
                box_type = hdr[4:8]
                if box_size == 1:
                    ext = read_exact(8)
                    if len(ext) < 8:
                        break
                    box_size = int.from_bytes(ext, "big")
                    body = read_exact(box_size - 16)
                    box = hdr + ext + body
                elif box_size >= 8:
                    body = read_exact(box_size - 8)
                    if len(body) < box_size - 8:
                        break
                    box = hdr + body
                else:
                    break
                if not stream.fmp4_ready.is_set():
                    init_buf.extend(box)
                    if box_type == b"moov":
                        stream.fmp4_init = bytes(init_buf)
                        stream.fmp4_ready.set()
                else:
                    if box_type == b"moof":
                        pending_moof = box
                    elif box_type == b"mdat" and pending_moof:
                        stream.broadcast(pending_moof + box)
                        pending_moof = b""
                    else:
                        stream.broadcast(box)
        except Exception:
            pass
        finally:
            if not stream.fmp4_ready.is_set():
                stream.failed = True
                stream.fmp4_ready.set()
            stream.close_subscribers()

    def _h5wasm_bridge(self, stream: Stream, source_url: str, referer: str) -> None:
        """Read V1 h5player WASM-FLV stream (tag 97 codec + tag 99 Annex-B) into FFmpeg."""
        headers = {
            "User-Agent": UA,
            "Referer": referer,
            "Origin": "https://video.komect.com",
            "Accept": "*/*",
        }
        input_fmt = "hevc"

        def read_exact(resp, count: int) -> bytes:
            buf = bytearray()
            while len(buf) < count and not stream.stop_event.is_set():
                chunk = resp.read(count - len(buf))
                if not chunk:
                    break
                buf.extend(chunk)
            return bytes(buf)

        def ensure_ffmpeg(fmt: str):
            with self.lock:
                if stream.stop_event.is_set() or stream.id not in self.streams:
                    return None
                if stream.proc is not None:
                    return stream.proc
                cmd = self._build_pipe_command(stream.directory, fmt, stream.kind, mode=stream.mode)
                stdout_target = subprocess.PIPE if stream.mode == "fmp4" else subprocess.DEVNULL
                proc = subprocess.Popen(
                    cmd, stdin=subprocess.PIPE, stdout=stdout_target, stderr=stream.log_handle,
                    cwd=stream.directory, start_new_session=True, close_fds=True,
                )
                stream.proc = proc
            if stream.mode == "fmp4":
                threading.Thread(
                    target=self._fmp4_reader, args=(stream, proc),
                    name="fmp4-" + stream.id[:6], daemon=True,
                ).start()
            return proc

        try:
            req = urllib.request.Request(source_url, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as resp:
                hdr = read_exact(resp, 13)
                if len(hdr) < 13 or not hdr.startswith(b"FLV"):
                    stream.failed = True
                    return
                while not stream.stop_event.is_set():
                    th = read_exact(resp, 11)
                    if len(th) < 11:
                        break
                    ttype = th[0]
                    dsize = int.from_bytes(th[1:4], "big")
                    payload = read_exact(resp, dsize)
                    if len(payload) < dsize:
                        break
                    read_exact(resp, 4)
                    if ttype == 97 and payload:
                        try:
                            meta = json.loads(urllib.parse.unquote(payload.decode("latin-1")))
                            if isinstance(meta, dict) and meta.get("videoEncodeType") == 0:
                                input_fmt = "h264"
                            elif isinstance(meta, dict) and meta.get("videoEncodeType") == 1:
                                input_fmt = "hevc"
                        except Exception:
                            pass
                    elif ttype == 99 and len(payload) > 8:
                        mlen = int.from_bytes(payload[:4], "big")
                        off = 4 + mlen + 4
                        if off < len(payload):
                            proc = ensure_ffmpeg(input_fmt)
                            if proc is None or proc.stdin is None:
                                break
                            try:
                                proc.stdin.write(payload[off:])
                                proc.stdin.flush()
                            except (BrokenPipeError, ValueError, OSError):
                                break
        except Exception:
            if stream.proc is None:
                stream.failed = True
        finally:
            proc = stream.proc
            if proc is not None and proc.stdin is not None:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
            elif not stream.stop_event.is_set():
                stream.failed = True

    def start(self, device_id: str, source_url: str, kind: str, referer: str, dev: dict | None = None, source_format: str = "auto", mode: str = "hls") -> Stream:
        if not self.available():
            raise StreamError("服务器未安装 FFmpeg，无法转码视频流")
        if not (source_url.startswith("http://") or source_url.startswith("https://")):
            raise StreamError("上游返回了不受支持的视频地址")
        mode = "fmp4" if mode == "fmp4" and kind == "live" else "hls"
        with self.lock:
            if kind == "live":
                old_id = self.live.get(device_id)
                if old_id and old_id in self.streams:
                    existing = self.streams[old_id]
                    alive = not existing.failed and existing.mode == mode and (existing.proc is None or existing.proc.poll() is None)
                    if alive:
                        existing.last_access = time.time()
                        return existing
                    self._stop_locked(old_id)
            stream_id = secrets.token_hex(12)
            directory = os.path.join(self.root, stream_id)
            os.makedirs(directory, mode=0o700, exist_ok=False)
            log_path = os.path.join(directory, "ffmpeg.log")
            log_handle = open(log_path, "wb")
            proc = None
            if source_format != "h5wasm":
                cmd = self._build_command(directory, source_url, kind, referer, mode=mode)
                stdout_target = subprocess.PIPE if mode == "fmp4" else subprocess.DEVNULL
                try:
                    proc = subprocess.Popen(
                        cmd, stdin=subprocess.DEVNULL, stdout=stdout_target, stderr=log_handle,
                        cwd=directory, start_new_session=True, close_fds=True,
                    )
                except OSError as exc:
                    log_handle.close()
                    shutil.rmtree(directory, ignore_errors=True)
                    raise StreamError("无法启动 FFmpeg：%s" % exc)
            stream = Stream(stream_id, device_id, kind, directory, proc, log_handle, log_path, referer, mode=mode)
            self.streams[stream_id] = stream
            if kind == "live":
                self.live[device_id] = stream_id
        if source_format == "h5wasm":
            threading.Thread(
                target=self._h5wasm_bridge, args=(stream, source_url, referer),
                name="h5wasm-" + stream_id[:6], daemon=True,
            ).start()
        elif mode == "fmp4" and proc is not None:
            threading.Thread(
                target=self._fmp4_reader, args=(stream, proc),
                name="fmp4-" + stream_id[:6], daemon=True,
            ).start()
        if kind == "live" and dev is not None and dev.get("is_v2", True):
            threading.Thread(target=self._keepalive_loop, args=(stream, dev), name="keepalive-" + stream_id[:6], daemon=True).start()
        return stream

    def _keepalive_loop(self, stream: Stream, dev: dict) -> None:
        try:
            self.account.keep_alive(dev)
        except Exception:
            pass
        while not self.closed.wait(25):
            if stream.stop_event.is_set() or (stream.proc is not None and stream.proc.poll() is not None) or stream.id not in self.streams:
                return
            try:
                self.account.keep_alive(dev)
            except Exception:
                pass

    def get(self, stream_id: str) -> Stream | None:
        with self.lock:
            return self.streams.get(stream_id)

    def touch(self, stream: Stream) -> None:
        stream.last_access = time.time()

    def public_status(self, stream: Stream) -> dict:
        code = stream.proc.poll() if stream.proc is not None else None
        if getattr(stream, "mode", "hls") == "fmp4":
            ready = bool(stream.fmp4_init)
        else:
            ready = os.path.exists(os.path.join(stream.directory, "index.m3u8"))
        if getattr(stream, "failed", False):
            state = "error"
        elif code is None:
            state = "running" if ready else "starting"
        elif code == 0 and ready:
            state = "ended" if stream.kind == "playback" else "error"
        else:
            state = "error"
        out = {
            "id": stream.id,
            "state": state,
            "kind": stream.kind,
            "mode": getattr(stream, "mode", "hls"),
            "device_id": stream.device_id,
            "hls": "/streams/%s/index.m3u8" % stream.id,
        }
        if out["mode"] == "fmp4":
            out["fmp4"] = "/streams/%s/live.mp4" % stream.id
        return out

    def stop(self, stream_id: str) -> bool:
        with self.lock:
            return self._stop_locked(stream_id)

    def _stop_locked(self, stream_id: str) -> bool:
        stream = self.streams.pop(stream_id, None)
        if stream is None:
            return False
        if self.live.get(stream.device_id) == stream_id:
            self.live.pop(stream.device_id, None)
        if hasattr(stream, "stop_event"):
            stream.stop_event.set()
        if hasattr(stream, "fmp4_ready"):
            stream.fmp4_ready.set()
        if hasattr(stream, "close_subscribers"):
            stream.close_subscribers()
        try:
            if stream.proc is not None and stream.proc.poll() is None:
                try:
                    os.killpg(stream.proc.pid, signal.SIGTERM)
                except OSError:
                    stream.proc.terminate()
                try:
                    stream.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(stream.proc.pid, signal.SIGKILL)
                    except OSError:
                        stream.proc.kill()
                    stream.proc.wait(timeout=2)
        except Exception:
            pass
        try:
            stream.log_handle.close()
        except Exception:
            pass
        shutil.rmtree(stream.directory, ignore_errors=True)
        return True

    def stop_all(self) -> None:
        with self.lock:
            for stream_id in list(self.streams):
                self._stop_locked(stream_id)

    def _reaper(self) -> None:
        while not self.closed.wait(10):
            now = time.time()
            with self.lock:
                for stream_id, stream in list(self.streams.items()):
                    idle = self.live_idle if stream.kind == "live" else self.playback_idle
                    if now - stream.last_access > idle:
                        self._stop_locked(stream_id)
