"""Play a timed touch script in a disposable headless browser."""
import base64
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import re
import select
import shutil
import socket
import struct
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

import prep_video
from . import __version__, series


LOOPBACK = socket.inet_ntoa(struct.pack("!I", socket.INADDR_LOOPBACK))


def find_chrome(explicit=None):
    selected = explicit or os.environ.get("CHROME")
    candidates = [selected] if selected else [
        "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        *(str(Path(os.environ[root]) / "Google/Chrome/Application/chrome.exe")
          for root in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if root in os.environ)]
    for name in candidates:
        path = shutil.which(str(name))
        if path:
            return path
    raise ValueError("Chrome or Chromium not found. Set --chrome PATH or CHROME.")


class WebSocket:
    """One local, uncompressed DevTools connection."""

    def __init__(self, sock):
        self.sock = sock

    def read(self, size):
        data = bytearray()
        while len(data) < size:
            part = self.sock.recv(size - len(data))
            if not part:
                raise RuntimeError("Chrome closed the DevTools connection")
            data.extend(part)
        return data

    def upgrade(self, port, path):
        key = base64.b64encode(os.urandom(16)).decode()
        request = (f"GET {path} HTTP/1.1\r\nHost: {LOOPBACK}:{port}\r\n"
                   f"Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                   "Sec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(request.encode())
        header = bytearray()
        while not header.endswith(b"\r\n\r\n"):
            if len(header) >= 16384:
                raise RuntimeError("Oversized WebSocket handshake")
            header.extend(self.read(1))
        magic = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        accept = base64.b64encode(hashlib.sha1((key + magic).encode()).digest())
        lines = header.split(b"\r\n")
        if lines[0].split()[1:2] != [b"101"] or not any(
                line.lower().startswith(b"sec-websocket-accept:") and
                line.split(b":", 1)[1].strip() == accept for line in lines):
            raise RuntimeError("Chrome refused the WebSocket handshake")

    def send(self, data, opcode=1):
        size = len(data)
        if size < 126:
            length = bytes([128 | size])
        elif size <= 65535:
            length = struct.pack("!BH", 254, size)
        else:
            length = struct.pack("!BQ", 255, size)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(bytes([128 | opcode]) + length + mask + masked)

    def receive(self):
        message = bytearray()
        while True:
            flags, size = self.read(2)
            opcode = flags & 15
            if flags & 112 or size & 128 or opcode == 8:
                raise RuntimeError("Invalid or closed DevTools WebSocket")
            if size == 126:
                size = struct.unpack("!H", self.read(2))[0]
            elif size == 127:
                size = struct.unpack("!Q", self.read(8))[0]
            if size + len(message) > 64 * 1024 * 1024:
                raise RuntimeError("DevTools message too large")
            data = self.read(size)
            if opcode == 9:
                self.send(data, 10)
            elif opcode != 10:
                if opcode != (0 if message else 1):
                    raise RuntimeError("Unexpected DevTools frame")
                message.extend(data)
                if flags & 128:
                    return json.loads(message)


class ContextChanged(RuntimeError):
    """A navigation removed the JavaScript context being queried."""


class DevTools:
    def __init__(self, ws):
        self.ws = ws
        self.sequence = 0
        self.session = None
        self.event = lambda method, params: None

    def send(self, method, **params):
        self.sequence += 1
        command = dict(id=self.sequence, method=method, params=params)
        if self.session:
            command["sessionId"] = self.session
        self.ws.send(json.dumps(command).encode())
        return self.sequence

    def pump(self, deadline):
        delay = deadline - time.monotonic()
        if delay <= 0 or not select.select([self.ws.sock], [], [], delay)[0]:
            return None
        packet = self.ws.receive()
        if "method" in packet:
            self.event(packet["method"], packet.get("params", {}))
        return packet

    def call(self, method, **params):
        number = self.send(method, **params)
        deadline = time.monotonic() + 15
        while True:
            packet = self.pump(deadline)
            if packet is None:
                raise RuntimeError(f"Chrome timed out during {method}")
            if packet.get("id") == number:
                if "error" in packet:
                    message = packet["error"].get("message", "").lower()
                    if method == "Runtime.evaluate" and any(part in message for part in (
                            "execution context was destroyed", "cannot find context",
                            "cannot find default execution context", "inspected target navigated")):
                        raise ContextChanged("Page changed during evaluation")
                    raise RuntimeError(f"Chrome rejected {method}")
                return packet["result"]


@contextlib.contextmanager
def browser(executable):
    # Retry only before yielding a page. A script must never run twice.
    for _ in range(2):
        with tempfile.TemporaryDirectory() as profile:
            command = [executable, "--headless", "--no-first-run", "--no-default-browser-check",
                       "--disable-background-networking", "--disable-extensions", "--mute-audio",
                       "--remote-debugging-port=0", "--user-data-dir=" + profile, "about:blank"]
            process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                active = Path(profile) / "DevToolsActivePort"
                deadline = time.monotonic() + 15
                while process.poll() is None and time.monotonic() < deadline:
                    if active.exists() and len(lines := active.read_text().splitlines()) >= 2:
                        break
                    time.sleep(.05)
                else:
                    continue
                port = int(lines[0])
                with socket.create_connection((LOOPBACK, port), timeout=15) as sock:
                    ws = WebSocket(sock)
                    ws.upgrade(port, lines[1])
                    client = DevTools(ws)
                    try:
                        pages = client.call("Target.getTargets")["targetInfos"]
                        target = next((p for p in pages if p["type"] == "page"), None)
                        if not target:
                            raise RuntimeError("Chrome did not open a page")
                        client.session = client.call("Target.attachToTarget",
                                                     targetId=target["targetId"], flatten=True)["sessionId"]
                        yield client
                        return
                    finally:
                        client.session = None
                        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                            client.send("Browser.close")
                            process.wait(timeout=3)
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
    raise RuntimeError("Chrome did not start. Check --chrome and headless support.")


def number(value):
    return type(value) in (float, int) and 0 <= value < math.inf


# DOM key, physical code, virtual key number. Printable keys use a US layout.
KEYS = {name: (name, value) for name, value in (
    ("Backspace", 8), ("Tab", 9), ("Enter", 13), ("Escape", 27),
    ("PageUp", 33), ("PageDown", 34), ("End", 35), ("Home", 36),
    ("ArrowLeft", 37), ("ArrowUp", 38), ("ArrowRight", 39), ("ArrowDown", 40),
    ("Insert", 45), ("Delete", 46))}
KEYS[" "] = ("Space", 32)
for char in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    KEYS[char] = KEYS[char.lower()] = ("Key" + char, ord(char))
for digit, shifted in zip("0123456789", ")!@#$%^&*("):
    KEYS[digit] = KEYS[shifted] = ("Digit" + digit, ord(digit))
for pair, code, number_id in ((";:", "Semicolon", 186), ("=+", "Equal", 187),
                              (",<", "Comma", 188), ("-_", "Minus", 189),
                              (".>", "Period", 190), ("/?", "Slash", 191),
                              (chr(96) + "~", "Backquote", 192), ("[{", "BracketLeft", 219),
                              ("\\|", "Backslash", 220), ("]}", "BracketRight", 221),
                              ("'\"", "Quote", 222)):
    for char in pair:
        KEYS[char] = (code, number_id)


def parse_steps(data):
    if not isinstance(data, list):
        raise ValueError("Steps must be a JSON array")
    stills = set()
    for index, step in enumerate(data, 1):
        error = ValueError(f"Invalid play step {index}")
        if not isinstance(step, dict):
            raise error
        action = step.get("action")
        fields = {"action"}
        if action == "wait" and "until" in step:
            fields.update(("until", "timeout"))
            if not isinstance(step["until"], str) or not step["until"].strip():
                raise error
            if not number(step.get("timeout", 5000)):
                raise error
        elif action == "wait":
            fields.add("ms")
            if not number(step.get("ms")):
                raise error
        elif action in ("tap", "hold"):
            fields.update(("x", "y"))
            if action == "hold":
                fields.add("ms")
                if not number(step.get("ms")):
                    raise error
            if not all(number(step.get(k)) for k in ("x", "y")):
                raise error
        elif action == "drag":
            fields.add("points")
            points = step.get("points")
            if not isinstance(points, list) or len(points) < 2:
                raise error
            previous = -1
            for point in points:
                if not isinstance(point, list) or len(point) != 3 or not all(map(number, point)):
                    raise error
                if point[2] <= previous or (previous < 0 and point[2] != 0):
                    raise error
                previous = point[2]
        elif action in ("still", "mark", "key"):
            fields.add("key" if action == "key" else "name")
            name = step.get("key" if action == "key" else "name")
            if action == "key":
                if not isinstance(name, str) or name not in KEYS:
                    raise error
            elif not isinstance(name, str) or not name.strip():
                raise error
            if action == "still":
                if re.fullmatch(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])", name):
                    raise error
                if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", name) or name.lower() in stills:
                    raise error
                stills.add(name.lower())
        else:
            raise error
        if step.keys() - fields:
            raise error
    return data


def origin(url):
    parts = urlsplit(url)
    scheme = {"ws": "http", "wss": "https"}.get(parts.scheme, parts.scheme)
    return scheme, parts.hostname, parts.port or (443 if scheme == "https" else 80)


class Recording:
    def __init__(self, client, work, page, private):
        self.client = client
        self.work = work
        self.site = origin(page)
        self.private = private
        self.frames = []
        self.touches = []
        self.requests = {}
        self.request_count = 0
        self.capturing = False
        self.loaded = False
        self.resized = False
        self.log = dict(console=[], errors=[], failed=[], outside=[], bytes_loaded=0,
                        marks=[], stills=[], touches=[], first_picture=None)
        self.start = time.monotonic()
        self.wall = time.time()
        client.event = self.event

    def seconds(self):
        return round(time.monotonic() - self.start, 6)

    def clean(self, value):
        if self.private(value) or re.search(r"[/\\]|\b[\w.-]+://|(?:^|\s)\w+@\S+", value):
            return "[redacted]"
        return value

    def event(self, method, params):
        log = self.log
        if method == "Page.screencastFrame":
            self.client.send("Page.screencastFrameAck", sessionId=params["sessionId"])
            meta = params["metadata"]
            stamp = meta.get("timestamp", time.time()) - self.wall
            if not self.capturing or stamp < 0:
                return
            if (meta["deviceWidth"], meta["deviceHeight"]) != self.viewport:
                if not self.resized:
                    self.resized = True
                    self.client.send("Emulation.setVisibleSize", width=self.viewport[0], height=self.viewport[1])
                return
            frame = self.work / f"source{len(self.frames)}.jpg"
            frame.write_bytes(base64.b64decode(params["data"]))
            self.frames.append((max(0, min(self.seconds(), stamp)), frame))
            if log["first_picture"] is None:
                log["first_picture"] = self.seconds()
        elif method == "Page.loadEventFired":
            self.loaded = True
        elif method == "Runtime.consoleAPICalled":
            values = [str(arg.get("value", arg.get("description", arg["type"])))
                      for arg in params["args"]]
            entry = dict(time=self.seconds(), level=params["type"], message=self.clean(" ".join(values)))
            log["console"].append(entry)
            if entry["level"] == "error":
                log["errors"].append(entry)
        elif method == "Runtime.exceptionThrown":
            details = params["exceptionDetails"]
            message = details.get("exception", {}).get("description", details["text"])
            log["errors"].append(dict(time=self.seconds(), message=self.clean(message.split("\n")[0])))
        elif method in ("Network.requestWillBeSent", "Network.webSocketCreated"):
            is_socket = method == "Network.webSocketCreated"
            url = params["url"] if is_socket else params["request"]["url"]
            self.request_count += 1
            kind = "WebSocket" if is_socket else params.get("type", "Other")
            req = dict(time=self.seconds(), id=self.request_count, type=kind)
            self.requests[params["requestId"]] = req
            if urlsplit(url).scheme in ("http", "https", "ws", "wss") and origin(url) != self.site:
                log["outside"].append(req)
        elif method == "Network.loadingFinished":
            log["bytes_loaded"] += int(params["encodedDataLength"])
        elif method in ("Network.loadingFailed", "Network.responseReceived", "Network.webSocketFrameError"):
            status = params.get("response", {}).get("status")
            if status is None or status >= 400:
                req = self.requests.get(params["requestId"], {})
                reason = status or self.clean(params.get("errorMessage") or params.get("errorText", "Failed"))
                log["failed"].append(dict(req, reason=reason))
        elif method == "Page.javascriptDialogOpening":
            self.client.send("Page.handleJavaScriptDialog", accept=False)

    def wait(self, deadline):
        while self.client.pump(deadline) is not None:
            pass

    def navigate(self, page, size, scale, slow):
        width, height = size
        # DevTools reports and resizes the visible surface in device-independent
        # units. Only the screencast limits and encoder use physical pixels.
        self.viewport = size
        self.pixels = width * scale, height * scale
        c = self.client
        for domain in ("Page", "Network", "Runtime"):
            c.call(domain + ".enable")
        c.call("Emulation.setDeviceMetricsOverride", width=width, height=height,
               deviceScaleFactor=scale, mobile=True)
        c.call("Emulation.setTouchEmulationEnabled", enabled=True)
        c.call("Emulation.setCPUThrottlingRate", rate=slow)
        c.call("Page.startScreencast", format="jpeg", quality=88,
               maxWidth=self.pixels[0], maxHeight=self.pixels[1])
        # Ignore the initial blank target and measure from the navigation.
        self.loaded = False
        self.start = time.monotonic()
        self.wall = time.time()
        self.capturing = True
        result = c.call("Page.navigate", url=page)
        if "errorText" in result:
            self.fail("Navigation failed")
        else:
            deadline = self.start + 30
            while not self.loaded:
                if self.client.pump(deadline) is None:
                    self.fail("Page load timed out")
                    break
        if not self.frames:
            self.picture()

    def fail(self, message):
        self.log["failure"] = message
        self.log["errors"].append(dict(time=self.seconds(), message=message))

    def picture(self):
        stamp = self.seconds()
        shot = self.client.call("Page.captureScreenshot", format="jpeg", quality=88)
        frame = self.work / f"picture{len(self.frames)}.jpg"
        frame.write_bytes(base64.b64decode(shot["data"]))
        self.frames.append((stamp, frame))
        if self.log["first_picture"] is None:
            self.log["first_picture"] = self.seconds()

    def touch(self, points, hold=80):
        start = time.monotonic()
        for index, (x, y, ms) in enumerate(points):
            self.wait(start + ms / 1000)
            self.touches.append((self.seconds(), x, y))
            self.client.call("Input.dispatchTouchEvent", type="touchMove" if index else "touchStart",
                             touchPoints=[dict(x=x, y=y, id=1, radiusX=3, radiusY=3, force=1)])
        if len(points) == 1:
            self.wait(start + hold / 1000)
        self.client.call("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
        self.touches.append((self.seconds(), None, None))

    def step(self, step):
        action = step["action"]
        if action in ("tap", "hold"):
            self.touch([(step["x"], step["y"], 0)], step.get("ms", 80))
        elif action == "drag":
            self.touch(step["points"])
        elif action == "wait" and "until" in step:
            deadline = time.monotonic() + step.get("timeout", 5000) / 1000
            while time.monotonic() < deadline:
                remaining = max(1, int((deadline - time.monotonic()) * 1000))
                try:
                    value = self.client.call("Runtime.evaluate", expression="Boolean(\n" +
                                             step["until"] + "\n)", timeout=remaining)
                except ContextChanged:
                    self.wait(min(deadline, time.monotonic() + .05))
                    continue
                except RuntimeError:
                    if time.monotonic() >= deadline:
                        break
                    raise
                if "exceptionDetails" in value:
                    return "Wait expression threw an error"
                if value["result"].get("value") is True:
                    return
                self.wait(min(deadline, time.monotonic() + .05))
            return "Wait timed out"
        elif action == "wait":
            self.wait(time.monotonic() + step["ms"] / 1000)
        elif action == "key":
            key = step["key"]
            text = key if len(key) == 1 else ("\r" if key == "Enter" else "")
            code, vk = KEYS[key]
            for kind in ("keyDown" if text else "rawKeyDown", "keyUp"):
                self.client.call("Input.dispatchKeyEvent", type=kind, key=key, code=code,
                                 windowsVirtualKeyCode=vk, nativeVirtualKeyCode=vk,
                                 text=text if kind == "keyDown" else "")
        elif action == "still":
            name = self.clean(step["name"])
            if name == "[redacted]":
                name = "still-" + str(len(self.log["stills"]) + 1)
            path = self.work.parent / "stills" / (name + ".png")
            if path.exists():
                raise ValueError("Duplicate still name after redaction")
            shot = self.client.call("Page.captureScreenshot", format="png")
            path.write_bytes(base64.b64decode(shot["data"]))
            self.log["stills"].append(dict(time=self.seconds(), name=path.name))
        elif action == "mark":
            self.log["marks"].append(dict(time=self.seconds(), name=self.clean(step["name"])))
            self.picture()

    def run(self, steps):
        reason = None
        for index, step in enumerate(steps, 1):
            reason = self.step(step)
            if reason:
                self.fail(f"Step {index}: {reason}")
                break
        # A final mark is the cut point. Its screenshot can arrive several
        # ticks later, but the mark and the image refer to the request time.
        if steps and steps[-1]["action"] == "mark" and not reason:
            end = self.log["marks"][-1]["time"] + 1 / 30
        else:
            self.wait(time.monotonic() + .1)
            end = self.seconds()
        self.log["touches"] = self.touches
        self.log["duration"] = math.ceil(end * 30) / 30
        self.client.call("Page.stopScreencast")


def touch_filter(work, touches, scale, viewport):
    # Composite a single transparent disc on the encoder side. sendcmd changes
    # the overlay position in film time, independent of page repaints.
    radius = scale * 13
    disc = bytearray()
    for y in range(-radius, radius):
        for x in range(-radius, radius):
            distance = math.hypot(x, y)
            if distance >= radius:
                disc.extend((0, 0, 0, 0))
            elif distance >= radius - scale * 2:
                disc.extend((255, 255, 255, 245))
            else:
                disc.extend((0, 95, 230, 40))
    (work / "disc.rgba").write_bytes(disc)
    commands = []
    for t, x, y in touches:
        left, top = (-10000, -10000) if x is None else (round(x * scale), round(y * scale))
        commands.append(f"{t:.6f} overlay x {left - radius}, overlay y {top - radius};")
    (work / "touch.txt").write_text("\n".join(commands), encoding="ascii")
    return ["-f", "rawvideo", "-pixel_format", "rgba", "-video_size", f"{2*radius}x{2*radius}",
            "-i", "disc.rgba", "-filter_complex",
            f"[0:v]{viewport},sendcmd=f=touch.txt[screen];[screen][1:v]overlay=x=-10000:y=-10000"]


def encode(recording, scale, max_mb, show):
    work = recording.work
    film = work.parent / "film.mp4"
    frames = sorted(recording.frames)
    duration = recording.log["duration"]
    # Chrome sends changes only. Sample the last visible picture on each tick.
    index = 0
    for tick in range(round(duration * 30)):
        while index + 1 < len(frames) and frames[index + 1][0] <= tick / 30:
            index += 1
        dest = work / f"tick{tick:08d}.jpg"
        try:
            os.link(frames[index][1], dest)
        except OSError:
            shutil.copyfile(frames[index][1], dest)
    command = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    inputs = ["-framerate", "30", "-i", "tick%08d.jpg"]
    # Chrome can send an old compositor surface during navigation even
    # with the new viewport metadata. Normalize it before placing touch rings.
    width, height = recording.pixels
    viewport = (f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1")
    if show and recording.touches:
        inputs += touch_filter(work, recording.touches, scale, viewport)
    else:
        inputs += ["-vf", viewport]
    limit = int(max_mb * 1_000_000)
    bitrate = int(limit * 7.2 / duration)
    for attempt in range(5):
        if bitrate < 1000:
            break
        options = ["-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                   "-crf", "20", "-maxrate", str(bitrate), "-bufsize", str(bitrate // 2),
                   "-movflags", "+faststart"]
        try:
            subprocess.run(command + inputs + options + [film], cwd=work, check=True, timeout=600)
            if film.stat().st_size < limit:
                subprocess.run(command + ["-i", film, "-t", "10", "-c", "copy", "-movflags",
                                          "+faststart", work.parent / "first-10s.mp4"],
                               check=True, timeout=60)
                return
        except subprocess.SubprocessError:
            raise RuntimeError("Could not encode play video with FFmpeg") from None
        bitrate = int(bitrate * limit / film.stat().st_size * .85)
    raise ValueError("Film cannot fit under --max-mb. Increase the limit or shorten the play.")


def publish(folder, log, settings, steps_digest):
    series.write_json(folder / "log.json", log)
    lines = []
    if log["errors"]:
        lines.extend(["Failed: " + log.get("failure", log["errors"][0]["message"]), ""])
    lines.extend(["# Page review", "", "Watch [film.mp4](film.mp4) or [the first ten seconds](first-10s.mp4).",
                  "See [log.json](log.json) for page diagnostics and times in seconds.", ""])
    for mark in log["marks"]:
        lines.append("- %.3f s — %s" % (mark["time"], mark["name"]))
    for still in log["stills"]:
        lines.append("- %.3f s — [picture](stills/%s)" % (still["time"], still["name"]))
    series.write_text(folder / "README.md", "\n".join(lines) + "\n")
    files = [dict(relative_path=p.relative_to(folder).as_posix(), bytes=p.stat().st_size,
                  sha256=prep_video.sha256(p)) for p in sorted(folder.rglob("*")) if p.is_file()]
    version = subprocess.check_output(["ffmpeg", "-version"], timeout=10).split()[2]
    tool = dict(name="review-kit", version=__version__, ffmpeg=version.decode("ascii", "replace"))
    series.write_json(folder / "MANIFEST.json", {
        "schema": "review-kit-play/1", "tool": tool, "settings": settings,
        "sources": [{"id": "steps", "name": "steps.json", "sha256": steps_digest}],
        "films": ["film.mp4", "first-10s.mp4"], "stills": log["stills"], "files": files})


def add_arguments(parser):
    parser.add_argument("page", help="local HTML file or HTTP(S) URL")
    parser.add_argument("-o", "--output", required=True, type=Path, help="new folder")
    parser.add_argument("--steps", type=Path, required=True, help="JSON array of actions")
    parser.add_argument("--size", default="390x844", help="viewport in CSS pixels (390x844)")
    parser.add_argument("--scale", type=int, default=3, help="device pixel ratio (3)")
    parser.add_argument("--slow", type=float, default=4, help="CPU slowdown factor (4)")
    parser.add_argument("--max-mb", type=float, default=45, help="decimal film size limit (45)")
    parser.add_argument("--chrome", help="Chrome or Chromium executable (or set CHROME)")
    parser.add_argument("--no-touch-marks", action="store_true", help="hide the touch ring")


def main_from_args(args):
    executable = find_chrome(args.chrome)
    if not shutil.which("ffmpeg"):
        raise ValueError("play requires FFmpeg on PATH")
    if not re.fullmatch(r"[1-9][0-9]{0,4}x[1-9][0-9]{0,4}", args.size):
        raise ValueError("--size must be WIDTHxHEIGHT")
    size = tuple(map(int, args.size.split("x")))
    if not 1 <= args.scale <= 8 or any(n * args.scale > 8192 or n * args.scale % 2 for n in size):
        raise ValueError("Use --scale 1 to 8 and even scaled dimensions up to 8192")
    if not 1 <= args.slow < math.inf or not 0 < args.max_mb < math.inf:
        raise ValueError("Use finite --slow >= 1 and --max-mb > 0")
    page = args.page
    if not page.lower().startswith(("http://", "https://")):
        path = Path(page).expanduser().resolve()
        if not path.is_file():
            raise ValueError("Expected an existing HTML file or HTTP(S) URL")
        page = path.as_uri()
    raw = args.steps.read_bytes()
    steps = parse_steps(json.loads(raw))
    out = args.output.expanduser().absolute()
    if out.exists() or out.is_symlink() or not out.parent.is_dir():
        raise ValueError("Choose a new folder under an existing directory")
    private = series.private_matcher()
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".play-") as temp:
        folder = Path(temp)
        work = folder / ".work"
        work.mkdir()
        (folder / "stills").mkdir()
        with browser(executable) as client:
            recording = Recording(client, work, page, private)
            recording.navigate(page, size, args.scale, args.slow)
            recording.run([] if recording.log.get("failure") else steps)
        encode(recording, args.scale, args.max_mb, not args.no_touch_marks)
        shutil.rmtree(work)
        settings = dict(size=args.size, scale=args.scale, slow=args.slow, fps=30,
                        max_mb=args.max_mb, touch_marks=not args.no_touch_marks)
        publish(folder, recording.log, settings, hashlib.sha256(raw).hexdigest())
        if out.exists() or out.is_symlink():
            raise ValueError("Output folder appeared during play")
        folder.rename(out)
    if recording.log["errors"]:
        print("Play failed. See README.md for the reason.")
        return 1
    print("Play complete.")
    return 0
