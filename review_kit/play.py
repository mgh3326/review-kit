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
        request = (f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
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
                    raise RuntimeError(f"Chrome rejected {method}")
                return packet["result"]


@contextlib.contextmanager
def browser(executable):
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
                raise RuntimeError("Chrome did not start. Check --chrome and headless support.")
            port = int(lines[0])
            with socket.create_connection(("127.0.0.1", port), timeout=15) as sock:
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


def number(value):
    return type(value) in (float, int) and 0 <= value < math.inf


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
        elif action == "tap":
            fields.update(("x", "y"))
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
            if not isinstance(name, str) or not name.strip():
                raise error
            if action == "still":
                if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", name) or name.lower() in stills:
                    raise error
                stills.add(name.lower())
        else:
            raise error
        if step.keys() - fields:
            raise error
    return data
