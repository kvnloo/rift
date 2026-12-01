#!/usr/bin/env python3
"""camhub: one reader per DroidCam phone feed, fanned out to many local clients.

DroidCam serves a single client at a time (a second reader gets a "busy" HTML page).
camhub is that single reader; the floating camera panels, the gesture tracker and the
bending game all read from here instead of from the phone.

    camhub.py [--port 18790] [--alias 14747:s22] [--rotate s25:180]
    GET /s22           multipart MJPEG
    GET /s22.jpg       latest frame
    GET /status        JSON: per-camera fps, age of last frame, clients, upstream state

Upstreams, tried in order: s22 -> adb forward 127.0.0.1:14757 (phone :4747); s25 -> adb forward
127.0.0.1:14748, then the S25's tailnet address. --alias PORT:CAM also serves CAM as MJPEG on
127.0.0.1:PORT (any path), so the bending game's existing BODY_MJPEG_URL (127.0.0.1:14747/video)
reads through the hub instead of holding the phone's only DroidCam slot.
ROTATE / --rotate CAM:180 turns a phone mounted upside down upright as its frames enter the hub, so
every reader (panels, tracker, game) gets the same upright picture and it survives reconnects.
DroidCam's caption strip stays at the top and readable.
Binds 127.0.0.1 only. Upstream loss: retry every second; clients stay connected and resume.
"""
from __future__ import annotations

import argparse
import http.client
import json
import select
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CAMS = {"s22": [("127.0.0.1", 14757, "/video")],
        "s25": [("127.0.0.1", 14748, "/video"), ("100.117.226.39", 4747, "/video")]}
# Per-phone turn applied where frames enter. Set {"s25": 180} (or run --rotate s25:180) when the S25
# sits upside down; 12-01 13:50 it was remounted and arrives upright, so nothing turns by default.
ROTATE: dict[str, int] = {}
BOUNDARY = b"camhubframe"
TURBOJPEG = ["/opt/homebrew/lib/libturbojpeg.dylib", "/usr/local/lib/libturbojpeg.dylib", "libturbojpeg.dylib"]


class Rotate180:
    """Upright a frame from a phone mounted upside down: decode, turn 180°, re-encode (libturbojpeg,
    a few ms at 640x480). DroidCam burns its caption into the top rows; those rows stay where they
    are, so the caption is still readable, and the picture below it turns."""

    def __init__(self, caption: float = 0.03, quality: int = 88):
        import ctypes
        for path in TURBOJPEG:
            try:
                self.tj = ctypes.CDLL(path); break
            except OSError:
                continue
        else:
            raise OSError("libturbojpeg not found (brew install jpeg-turbo)")
        self.c, self.caption, self.quality = ctypes, caption, quality
        tj, P = self.tj, ctypes.POINTER
        tj.tjInitDecompress.restype = tj.tjInitCompress.restype = ctypes.c_void_p
        tj.tjDecompressHeader3.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_ulong] + [P(ctypes.c_int)] * 4
        tj.tjDecompress2.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_void_p] + [ctypes.c_int] * 5
        tj.tjCompress2.argtypes = [ctypes.c_void_p, ctypes.c_void_p] + [ctypes.c_int] * 4 + [
            P(ctypes.c_void_p), P(ctypes.c_ulong)] + [ctypes.c_int] * 3
        tj.tjFree.argtypes = [ctypes.c_void_p]
        self.dec, self.enc = tj.tjInitDecompress(), tj.tjInitCompress()

    def __call__(self, jpg: bytes) -> bytes:
        c, tj = self.c, self.tj
        w, h, sub, cs = c.c_int(), c.c_int(), c.c_int(), c.c_int()
        if tj.tjDecompressHeader3(self.dec, jpg, len(jpg), c.byref(w), c.byref(h), c.byref(sub), c.byref(cs)):
            return jpg
        w, h = w.value, h.value
        rgb = c.create_string_buffer(w * h * 3)
        if tj.tjDecompress2(self.dec, jpg, len(jpg), rgb, w, 0, h, 0, 2048):  # TJPF_RGB, TJFLAG_FASTDCT
            return jpg
        raw, cut = rgb.raw, round(h * self.caption) * w * 3
        # Reversing the RGB bytes below the caption turns that picture 180° and leaves its pixels in BGR
        # order; the caption rows get the same RGB->BGR swap unturned, and the whole frame encodes as BGR.
        out = bytearray(len(raw))
        out[2:cut:3], out[1:cut:3], out[0:cut:3] = raw[0:cut:3], raw[1:cut:3], raw[2:cut:3]
        out[cut:] = raw[cut:][::-1]
        src = (c.c_char * len(out)).from_buffer(out)
        buf, size = c.c_void_p(), c.c_ulong()
        if tj.tjCompress2(self.enc, src, w, 0, h, 1, c.byref(buf), c.byref(size), 2, self.quality, 2048):  # TJPF_BGR, 4:2:0
            return jpg
        try:
            return c.string_at(buf, size.value)
        finally:
            tj.tjFree(buf)


class Cam:
    def __init__(self, name: str, upstreams: list[tuple[str, int, str]], rotate: int = 0):
        self.name, self.upstreams, self.rotate = name, upstreams, rotate
        self._turn = Rotate180() if rotate == 180 else None
        self.up_i = 0
        self.cond = threading.Condition()
        self.frame: bytes = b""
        self.seq = 0
        self.at = 0.0
        self.state = "starting"
        self.clients = 0
        self.fps = 0.0
        self._win: list[float] = []
        threading.Thread(target=self._loop, daemon=True, name=f"cam-{name}").start()

    def _publish(self, jpg: bytes) -> None:
        now = time.time()
        self._win = [t for t in self._win if now - t < 2.0] + [now]
        with self.cond:
            self.frame, self.at, self.seq = jpg, now, self.seq + 1
            self.fps = len(self._win) / 2.0
            self.cond.notify_all()

    def _loop(self) -> None:
        while True:
            host, port, path = self.upstreams[self.up_i % len(self.upstreams)]
            try:
                conn = http.client.HTTPConnection(host, port, timeout=3)
                conn.request("GET", path)
                resp = conn.getresponse()
                ctype = resp.getheader("content-type", "")
                if resp.status != 200 or "multipart" not in ctype:
                    body = resp.read(300)
                    self.state = f"{host}:{port} not streaming ({resp.status} {ctype}; busy={b'busy' in body.lower()})"
                    conn.close(); self.up_i += 1; time.sleep(1.0); continue
                self.state = f"streaming from {host}:{port}"
                buf = b""
                while True:
                    chunk = resp.read1(65536)
                    if not chunk:
                        raise ConnectionError("upstream closed")
                    buf += chunk
                    while True:
                        s = buf.find(b"\xff\xd8")
                        if s < 0:
                            buf = buf[-1:]; break
                        e = buf.find(b"\xff\xd9", s + 2)
                        if e < 0:
                            buf = buf[s:]; break
                        jpg = buf[s:e + 2]
                        self._publish(self._turn(jpg) if self._turn else jpg)
                        buf = buf[e + 2:]
                    if len(buf) > 8 << 20:
                        buf = b""
            except Exception as exc:  # noqa: BLE001 - keep retrying forever
                self.state = f"retrying {host}:{port}: {type(exc).__name__}: {str(exc)[:80]}"
                self.up_i += 1
                time.sleep(1.0)

    def wait(self, after: int, timeout: float = 5.0) -> tuple[int, bytes]:
        with self.cond:
            self.cond.wait_for(lambda: self.seq != after, timeout=timeout)
            return self.seq, self.frame


HUB: dict[str, Cam] = {}


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    alias: str | None = None

    def log_message(self, format, *args):  # noqa: A002
        pass

    def do_GET(self):  # noqa: N802
        path = self.alias or self.path.split("?")[0].strip("/")
        if path == "status":
            now = time.time()
            body = json.dumps({n: {"state": c.state, "fps": round(c.fps, 1), "clients": c.clients, "rotate": c.rotate,
                                   "last_frame_age_s": round(now - c.at, 2) if c.at else None, "seq": c.seq}
                               for n, c in HUB.items()}).encode()
            self.send_response(200); self.send_header("content-type", "application/json")
            self.send_header("access-control-allow-origin", "*"); self.end_headers(); self.wfile.write(body); return
        name, _, ext = path.partition(".")
        cam = HUB.get(name)
        if not cam:
            self.send_error(404); return
        if ext == "jpg":
            jpg = cam.frame or cam.wait(0, 3)[1]
            if not jpg:
                self.send_error(503, "no frame yet"); return
            self.send_response(200); self.send_header("content-type", "image/jpeg")
            self.send_header("content-length", str(len(jpg))); self.send_header("cache-control", "no-store")
            self.send_header("access-control-allow-origin", "*"); self.end_headers(); self.wfile.write(jpg); return
        self.send_response(200)
        self.send_header("content-type", f"multipart/x-mixed-replace;boundary={BOUNDARY.decode()}")
        self.send_header("cache-control", "no-store"); self.send_header("access-control-allow-origin", "*")
        self.end_headers()
        cam.clients += 1
        seq = -1
        try:
            while True:
                nseq, jpg = cam.wait(seq)
                if nseq == seq or not jpg:
                    # no frame for 5 s (phone offline): a closed client would never be noticed by a
                    # write, so check the socket directly or the thread leaks
                    r, _, _ = select.select([self.connection], [], [], 0)
                    if r and not self.connection.recv(1, socket.MSG_PEEK):
                        break
                    continue
                seq = nseq
                self.wfile.write(b"--" + BOUNDARY + b"\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                 + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            cam.clients -= 1


def serve_alias(port: int, cam: str) -> None:
    """Bind 127.0.0.1:port (retrying while an old adb forward still holds it) and serve one camera."""
    handler = type(f"Alias{port}", (H,), {"alias": cam})
    while True:
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), handler)
        except OSError:
            time.sleep(2.0); continue
        srv.daemon_threads = True
        srv.serve_forever()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18790)
    ap.add_argument("--alias", action="append", default=[], metavar="PORT:CAM")
    ap.add_argument("--rotate", action="append", default=[], metavar="CAM:DEG",
                    help="override ROTATE for CAM: 180 turns it upright, 0 leaves it as sent")
    a = ap.parse_args()
    rotate = {**ROTATE, **{cam: int(deg) for cam, deg in (spec.split(":") for spec in a.rotate)}}
    if any(deg not in (0, 180) for deg in rotate.values()):
        ap.error("--rotate supports 0 or 180")
    for n, ups in CAMS.items():
        HUB[n] = Cam(n, ups, rotate.get(n, 0))
    for spec in a.alias:
        port, cam = spec.split(":")
        threading.Thread(target=serve_alias, args=(int(port), cam), daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)
    srv.daemon_threads = True
    srv.serve_forever()


if __name__ == "__main__":
    main()
