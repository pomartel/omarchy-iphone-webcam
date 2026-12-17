#!/usr/bin/env python3
"""Streams DroidCam (iOS) over USB into a v4l2loopback camera, with optional microphone audio.

Talks to usbmuxd directly, so neither iproxy nor the DroidCam client is needed.
stdout: one JSON object per line, {"state": ..., "error": ...}, {"frame": path} or
{"used": whether an app reads the camera}, {"height": 720 or 1080}, {"mirrored": bool} or
{"zoom": level, "zoomMin": ..., "zoomMax": ..., "light": bool or null without a light,
"camera": index, "cameras": [names]}, as the phone reports them.
stdin: on, off, preview on, preview off, height 720, height 1080, zoom in, zoom out, zoom reset,
focus, light, camera INDEX, mirror on, mirror off, mic on, mic off. Exits when stdin closes.
States: absent, waiting (DroidCam is not open on the phone), starting (turned back on),
live, off, error.
"""

from microphone import Microphone

import fcntl
import glob
from http.client import HTTPException, HTTPResponse
import json
import math
import os
import plistlib
from pathlib import Path
import queue
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

PORT = 4747
# The default is what video calls use; 1080p takes about half as much CPU again.
SIZES = {720: (1280, 720), 1080: (1920, 1080)}
DEFAULT_HEIGHT = 720
# DroidCam's codes, from settings.h in its Linux client.
CONTROLS = {"zoom in": 6, "zoom out": 7, "focus": 8, "light": 9}
POLL = 2
# How often an open preview asks the phone for its zoom and light, which the app can change too.
INFO_INTERVAL = 1
INFO_DELAY = 0.25  # the phone needs a moment to apply a control
# DroidCam briefly refuses connections after a stream ends; until then it counts as starting.
START_GRACE = 8
START_RETRY = 0.3
UNPLUG_GRACE = 0.5
MAX_FRAME = 16 * 1024 * 1024
# Decoded size, which the compressed size says nothing about; 1080p takes half of it.
MAX_PIXELS = 4 * 1024 * 1024
MAX_SCANS = 16  # a progressive JPEG normally has 10
# Markers that start a segment: tables, frame and scan headers, metadata.
JPEG_SEGMENTS = {0xC0, 0xC1, 0xC2, 0xC4, 0xDA, 0xDB, 0xDD, *range(0xE0, 0xF0), 0xFE}
# In compressed data, 0xFF is followed by 0x00, a restart marker or more 0xFF.
JPEG_MARKER = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]")
PREVIEW_INTERVAL = 1 / 15
# Decoding is most of the work; while no app uses the camera this is enough to keep it listed.
IDLE_INTERVAL = 1
# From v4l2loopback.h and videodev2.h (64-bit): an event carrying the number of apps reading.
EVENT_CLIENT_USAGE = 0x08000000 + 0x08E00000 + 1
EVENT_SEND_INITIAL = 1
VIDIOC_SUBSCRIBE_EVENT = 0x4020565A
VIDIOC_DQEVENT = 0x80885659
# The shell decodes a file while the next ones are written.
PREVIEW_FILES = 4
USBMUXD = "/var/run/usbmuxd"
RUNTIME = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "phone-webcam")


STATE = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
HEIGHT_FILE = os.path.join(STATE, "phone-webcam-height")
ENABLED_FILE = os.path.join(STATE, "phone-webcam-enabled")
CAMERA_FILE = os.path.join(STATE, "phone-webcam-camera")
MIRROR_FILE = os.path.join(STATE, "phone-webcam-mirror")


class AppClosed(ConnectionRefusedError):
    pass


class OutputError(Exception):
    pass


def recv_exact(sock, size):
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise ConnectionError("closed")
        data += chunk
    return bytes(data)


def mux_request(sock, message):
    body = plistlib.dumps({"ClientVersionString": "phonecam", "ProgName": "phonecam", **message})
    sock.sendall(struct.pack("<IIII", 16 + len(body), 1, 8, 1) + body)
    size = struct.unpack("<IIII", recv_exact(sock, 16))[0]
    if not 16 < size <= 1024 * 1024:
        raise ConnectionError("invalid usbmuxd reply size")
    reply = plistlib.loads(recv_exact(sock, size - 16))
    if not isinstance(reply, dict):
        raise ConnectionError("invalid usbmuxd reply")
    return reply


def mux_socket():
    sock = socket.socket(socket.AF_UNIX)
    sock.settimeout(5)
    try:
        sock.connect(USBMUXD)
    except OSError:
        sock.close()
        raise
    return sock


def usb_device():
    """Id of the first iPhone on USB, or None. usbmuxd only runs while one is plugged in."""
    try:
        with mux_socket() as sock:
            devices = mux_request(sock, {"MessageType": "ListDevices"})["DeviceList"]
    except FileNotFoundError:
        return None
    for device in devices:
        if device["Properties"]["ConnectionType"] == "USB":
            return device["DeviceID"]
    return None


def iphone_present():
    # A missing mux socket or empty device list alone does not prove unplugging.
    for entry in Path("/sys/bus/usb/devices").iterdir():
        try:
            if (entry / "product").read_text().strip() == "iPhone":
                return True
        except OSError:  # includes a device that is just being unplugged
            continue
    return False


def unplugged():
    """Whether a failure comes from unplugging, which the system may notice a little later."""
    deadline = time.monotonic() + UNPLUG_GRACE
    while iphone_present():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def connect(device):
    """Socket to DroidCam; raises OSError when the app is not open."""
    sock = mux_socket()
    try:
        reply = mux_request(
            sock, {"MessageType": "Connect", "DeviceID": device, "PortNumber": socket.htons(PORT)}
        )
        if reply.get("Number") == 3:  # usbmuxd RESULT_CONNREFUSED
            raise AppClosed("DroidCam is not listening")
        if reply.get("Number") != 0:
            raise ConnectionError("usbmuxd connect failed")
        return sock
    except BaseException:
        sock.close()
        raise


def http(device, request):
    """Body of the reply from the HTTP API that shares the video port."""
    with connect(device) as sock, HTTPResponse(sock) as reply:
        sock.sendall(request + b" HTTP/1.1\r\nHost: localhost\r\nContent-Length: 0\r\n\r\n")
        reply.begin()
        if not 200 <= reply.status < 300:
            raise ValueError(f"DroidCam HTTP {reply.status}")
        if request.startswith(b"PUT "):
            return
        limit = 65536
        length = reply.length
        if length is not None and length > limit:
            raise ValueError("oversized camera info")
        body = reply.read(limit + 1)
        if len(body) > limit or (length is not None and len(body) != length):
            raise ValueError("invalid camera info length")
        return body


def camera_info(device):
    info = json.loads(http(device, b"GET /v1/camera/info"))
    low, zoom, high = (info[key] for key in ("zmMin", "zmValue", "zmMax"))
    if not all(type(n) in (int, float) and math.isfinite(n) for n in (low, zoom, high)):
        raise ValueError("invalid zoom")
    if not 0 < low <= zoom <= high or info["led_on"] not in (-1, 0, 1) or type(info["active"]) is not int:
        raise ValueError("invalid camera controls")
    light = None if info["led_on"] == -1 else bool(info["led_on"])  # the front camera has none
    return {"zoom": zoom, "zoomMin": low, "zoomMax": high, "light": light, "camera": info["active"]}


def camera_list(device):
    """Names in the order of DroidCam's camera numbers, such as Front, Back, Telephoto, Ultrawide."""
    try:
        return http(device, b"GET /v1/camera/camera_list").decode().split()
    except ValueError:  # not offered by this version of the app
        return []


def open_stream(device, size):
    """Socket on which DroidCam is sending video."""
    sock = connect(device)
    try:
        sock.sendall(b"CMD /v3/video/jpg/%dx%d" % size)
        recv_exact(sock, 9)  # width and height (big endian), then 5 bytes of no use here
        return sock
    except BaseException:
        sock.close()
        raise


def read_frame(sock):
    size = struct.unpack("<I", recv_exact(sock, 4))[0]
    if not 0 < size <= MAX_FRAME:
        raise ConnectionError(f"invalid frame size {size}")
    return checked_jpeg(recv_exact(sock, size))


def checked_jpeg(data):
    """The one image in data, without what follows it. Raises unless it is complete and small
    enough once decoded: both ffmpeg and the shell decode it."""
    if data[:2] != b"\xff\xd8":
        raise ConnectionError("not a JPEG frame")
    at, sized, scans = 2, False, 0
    while True:
        if data[at:at + 1] != b"\xff":
            raise ConnectionError("malformed JPEG frame")
        while data[at + 1:at + 2] == b"\xff":  # padding
            at += 1
        marker = data[at + 1:at + 2]
        if marker == b"\xd9" and scans:
            return data[:at + 2]
        length = int.from_bytes(data[at + 2:at + 4])
        segment = data[at + 4:at + 2 + length]
        if not marker or marker[0] not in JPEG_SEGMENTS or length < 2 or len(segment) != length - 2:
            raise ConnectionError("malformed JPEG frame")
        at += 2 + length
        if marker[0] in (0xC0, 0xC1, 0xC2):
            if sized or len(segment) < 6:
                raise ConnectionError("unsupported JPEG frame")
            height, width = struct.unpack_from(">HH", segment, 1)
            if not 0 < width * height <= MAX_PIXELS:
                raise ConnectionError(f"invalid picture size {width}x{height}")
            sized = True
        elif marker[0] == 0xDA:
            scans += 1
            end = JPEG_MARKER.search(data, at)
            if not sized or scans > MAX_SCANS or not end:
                raise ConnectionError("malformed JPEG frame")
            at = end.start()


def loopback_device():
    legacy = None
    for path in Path("/sys/devices/virtual/video4linux").glob("video*"):
        try:
            name = (path / "name").read_text().strip()
            if name == "iPhone":
                legacy = f"/dev/{path.name}"
            if name == "iPhone Camera":
                return f"/dev/{path.name}"
        except FileNotFoundError:
            continue
    return legacy


def is_capturing(device):
    try:
        with open(f"/sys/class/video4linux/{os.path.basename(device)}/state") as file:
            return file.read().strip() == "capture"
    except OSError:
        return False


def announce(device):
    """Has running browsers list their cameras again: v4l2loopback itself sends no event when
    the camera becomes usable. A udev rule (Install, phone-webcam.sh) makes this writable."""
    try:
        with open(f"/sys/class/video4linux/{os.path.basename(device)}/uevent", "w") as file:
            file.write("add")
    except OSError as error:
        print(f"phonecam: cannot announce the camera: {error}", file=sys.stderr)


class Usage:
    """Tells whether an app is reading the camera."""

    def __init__(self, device):
        self.active = True  # also the answer when the driver cannot tell
        self.fd = os.open(device, os.O_RDWR | os.O_NONBLOCK)
        self.poll = select.poll()
        self.poll.register(self.fd, select.POLLPRI)
        request = struct.pack("<8I", EVENT_CLIENT_USAGE, 0, EVENT_SEND_INITIAL, *[0] * 5)
        try:
            fcntl.ioctl(self.fd, VIDIOC_SUBSCRIBE_EVENT, request)
        except OSError as error:
            print(f"phonecam: cannot follow camera usage: {error}", file=sys.stderr)

    def check(self):
        while any(events & select.POLLPRI for _, events in self.poll.poll(0)):
            event = bytearray(136)
            fcntl.ioctl(self.fd, VIDIOC_DQEVENT, event)
            self.active = struct.unpack_from("<I", event, 8)[0] > 0
        return self.active

    def close(self):
        os.close(self.fd)


class Camera:
    """Feeds ffmpeg from its own thread and drops late frames, so delay never builds up."""

    def __init__(self, device, size):
        size = f"{size[0]}:{size[1]}"
        self.process = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-fflags", "nobuffer", "-threads", "1",
             "-use_wallclock_as_timestamps", "1", "-max_pixels", str(MAX_PIXELS), "-f", "mjpeg", "-i", "pipe:0",
             "-vf", f"scale={size}:force_original_aspect_ratio=decrease:out_range=tv,"
                    f"pad={size}:-1:-1,format=yuv420p",
             "-fps_mode", "passthrough", "-f", "v4l2", device],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
        )
        try:
            self.usage = Usage(device)
        except OSError:
            self.process.kill()
            self.process.wait()
            raise
        self.written_at = 0
        self.deadline = time.monotonic() + START_GRACE
        self.started = False  # ffmpeg reads several frames before it opens the camera
        self.frame = None
        self.closed = False
        self.ready = threading.Condition()
        self.thread = threading.Thread(target=self.feed, daemon=True)
        self.thread.start()

    def write(self, frame):
        if self.process.poll() is not None:
            raise OutputError
        now = time.monotonic()
        if self.started and not self.usage.check() and now - self.written_at < IDLE_INTERVAL:
            return
        self.written_at = now
        with self.ready:
            self.frame = frame
            self.ready.notify()

    def feed(self):
        while True:
            with self.ready:
                self.ready.wait_for(lambda: self.frame or self.closed)
                if self.closed:
                    return
                frame, self.frame = self.frame, None
            try:
                self.process.stdin.write(frame)
                self.process.stdin.flush()
            except OSError:
                return

    def close(self):
        with self.ready:
            self.closed = True
            self.ready.notify()
        # Blocked reading its input, ffmpeg would ignore SIGTERM; it has nothing to save.
        self.process.kill()
        self.process.wait()
        self.usage.close()
        self.thread.join(1)
        self.process.stdin.close()


class App:
    def __init__(self):
        self.enabled = self.load_enabled()
        self.preview = False
        self.state = None
        self.used = False
        self.starting_at = 0
        self.height = self.load_height()
        self.controls = queue.SimpleQueue()
        self.phone = None  # while it is streaming
        self.session = 0
        self.output_lock = threading.Lock()
        self.mic = Microphone(connect, recv_exact, self.emit)
        self.info_wanted = threading.Event()
        self.zoom_reset = False
        self.camera = self.load_camera()  # chosen in the panel; DroidCam returns to Back with every stream
        self.camera_wanted = None
        self.wake = threading.Event()
        self.preview_index = 0
        self.preview_at = 0

    def emit(self, **message):
        with self.output_lock:
            print(json.dumps(message), flush=True)

    def set_state(self, state, error=""):
        if self.state != (state, error):
            self.state = (state, error)
            if state == "starting":
                self.starting_at = time.monotonic()
            if state != "live":
                self.used = False  # implied: the shell resets it too
            self.emit(state=state, error=error)

    def set_used(self, used):
        if self.used != used:
            self.used = used
            self.emit(used=used)

    def load_enabled(self):
        """Filming starts by itself only once the user has turned the camera on."""
        return self.load(ENABLED_FILE) == "on"

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.save(ENABLED_FILE, "on" if enabled else "off")

    def load(self, path):
        try:
            with open(path) as file:
                return file.read().strip()
        except (OSError, ValueError):
            return ""

    def save(self, path, value):
        try:
            os.makedirs(STATE, exist_ok=True)
            with open(path, "w") as file:
                file.write(f"{value}\n")
        except OSError as error:
            print(f"phonecam: cannot save {path}: {error}", file=sys.stderr)

    def load_height(self):
        height = self.load(HEIGHT_FILE)
        return next((size for size in SIZES if str(size) == height), DEFAULT_HEIGHT)

    def load_camera(self):
        camera = self.load(CAMERA_FILE)
        return int(camera) if re.fullmatch("[0-9]{1,2}", camera) else None

    def set_height(self, height):
        self.height = height
        self.emit(height=height)
        self.save(HEIGHT_FILE, height)

    def read_commands(self):
        for line in sys.stdin:
            command = line.strip()
            if command in ("on", "off"):
                self.set_enabled(command == "on")
                if not self.enabled:
                    self.mic.stop()
            elif command == "mic on":
                self.mic.start(lambda: self.phone if self.enabled else None)
            elif command == "mic off":
                self.mic.stop()
            elif command in ("preview on", "preview off"):
                self.preview = command == "preview on"
                self.info_wanted.set()
            elif command in ("height 720", "height 1080"):
                self.set_height(int(command.split()[1]))
            elif command == "zoom reset":
                self.zoom_reset = True
                self.info_wanted.set()
            elif command.startswith("camera ") and command[7:].isdecimal():
                self.camera = self.camera_wanted = int(command[7:])
                self.save(CAMERA_FILE, self.camera)
                self.info_wanted.set()
            elif command in ("mirror on", "mirror off"):
                self.save(MIRROR_FILE, command[7:])
            elif command in CONTROLS:
                self.controls.put(CONTROLS[command])
            self.wake.set()
        self.mic.stop()
        shutil.rmtree(RUNTIME, ignore_errors=True)
        # ffmpeg ends by itself: its input closes with this process.
        os._exit(0)

    def clear_preview(self):
        """Leaves no picture behind once nobody is looking."""
        for path in glob.glob(os.path.join(RUNTIME, "*.jpg")):
            try:
                os.unlink(path)
            except OSError as error:
                print(f"phonecam: cannot remove preview: {error}", file=sys.stderr)
        self.preview_at = 0

    def show_preview(self, frame):
        if not self.preview:
            if self.preview_at:
                self.clear_preview()
            return
        now = time.monotonic()
        if now - self.preview_at < PREVIEW_INTERVAL:
            return
        self.preview_at = now
        self.preview_index = (self.preview_index + 1) % PREVIEW_FILES
        path = os.path.join(RUNTIME, f"{self.preview_index}.jpg")
        with open(path, "wb") as file:
            file.write(frame)
        self.emit(frame=path)

    def stream(self, phone, output):
        """Returns when turned off or when the resolution changes."""
        camera = None
        height = self.height
        with open_stream(phone, SIZES[height]) as sock:
            self.set_state("starting")
            while not self.controls.empty():
                self.controls.get()  # meant for an earlier stream
            try:
                while self.enabled and self.height == height:
                    while not self.controls.empty():
                        sock.sendall(b"CMD /v1/ctl?%d" % self.controls.get())
                        self.info_wanted.set()
                    frame = read_frame(sock)
                    try:
                        if camera is None:
                            camera = Camera(output, SIZES[height])
                        camera.write(frame)
                    except OSError as error:
                        raise OutputError from error
                    if not camera.started:
                        if not is_capturing(output):
                            if time.monotonic() >= camera.deadline:
                                raise OutputError("camera did not become ready")
                            continue
                        camera.usage.check()
                        camera.started = True
                        announce(output)
                        self.set_state("live")
                        self.phone = phone
                        self.camera_wanted = self.camera
                        self.info_wanted.set()
                    self.show_preview(frame)
                    self.set_used(camera.usage.active)
                sock.sendall(b"CMD /v1/stop")
            finally:
                self.phone = None
                self.mic.stop()
                self.session += 1
                try:
                    self.clear_preview()
                finally:
                    if camera:
                        camera.close()
                        announce(output)

    def reset_zoom(self):
        phone, wanted, self.zoom_reset = self.phone, self.zoom_reset, False
        if wanted and phone is not None:
            try:
                http(phone, b"PUT /v3/camera/zoom/1.0")
            except (OSError, ValueError, HTTPException, struct.error) as error:
                print(f"phonecam: cannot reset the zoom: {error}", file=sys.stderr)

    def switch_camera(self):
        phone, wanted, self.camera_wanted = self.phone, self.camera_wanted, None
        if wanted is not None and phone is not None:
            try:
                cameras = camera_list(phone)
                if cameras and wanted >= len(cameras):
                    return  # chosen on an iPhone with more cameras
                http(phone, b"PUT /v1/camera/active/%d" % wanted)
            except (OSError, ValueError, HTTPException, struct.error) as error:
                print(f"phonecam: cannot switch cameras: {error}", file=sys.stderr)

    def follow_info(self):
        """Own thread, so that asking never holds up the video."""
        last = listed = None
        cameras = []
        while True:
            if self.info_wanted.wait(INFO_INTERVAL if self.preview else None):
                self.info_wanted.clear()
                self.switch_camera()
                self.reset_zoom()
                time.sleep(INFO_DELAY)
            session, phone = self.session, self.phone
            if phone is None or not self.preview:
                continue
            try:
                if listed != session:
                    cameras = camera_list(phone)
                    listed = session
                info = camera_info(phone) | {"cameras": cameras}
            except (OSError, ValueError, KeyError, TypeError, OverflowError, HTTPException, struct.error):
                continue
            if session == self.session and self.phone == phone and (session, info) != last:
                last = (session, info)
                self.emit(**info)

    def is_starting(self):
        return self.state == ("starting", "") and time.monotonic() - self.starting_at < START_GRACE

    def step(self):
        try:
            phone = usb_device()
            if phone is None:
                if self.state != ("absent", "") and iphone_present():
                    raise ConnectionError("iPhone missing from usbmuxd")
                return self.set_state("absent")
        except (OSError, ValueError, KeyError, TypeError, struct.error):
            # usbmuxd stops with the last iPhone but can leave its socket behind.
            if not iphone_present():
                return self.set_state("absent")
            if not self.enabled:
                return self.set_state("off")
            return self.set_state("error", "usb")
        if not self.enabled:
            return self.set_state("off")
        try:
            output = loopback_device()
        except OSError:
            return self.set_state("error", "output")
        if output is None:
            return self.set_state("error", "no-loopback")
        if self.state in (None, ("absent", "")):
            self.set_state("waiting")  # shows the icon while the app answers
        elif self.state == ("off", ""):
            self.set_state("starting")  # the iPhone takes over a second to start its camera
        try:
            while self.enabled:
                self.stream(phone, output)
                if self.enabled:
                    self.set_state("starting")
        except OutputError:
            return self.set_state("error", "output")
        except AppClosed:
            if not self.is_starting():
                self.set_state("waiting")
        except (OSError, ValueError, struct.error):
            if unplugged():
                return self.set_state("absent")
            self.set_state("error", "stream")
        if not self.enabled:
            self.set_state("off")

    def run(self):
        os.makedirs(RUNTIME, mode=0o700, exist_ok=True)
        self.emit(height=self.height)
        self.emit(mirrored=self.load(MIRROR_FILE) != "off")
        threading.Thread(target=self.read_commands, daemon=True).start()
        threading.Thread(target=self.follow_info, daemon=True).start()
        while True:
            self.wake.clear()
            self.step()
            self.wake.wait(START_RETRY if self.is_starting() else POLL)


if __name__ == "__main__":
    App().run()
