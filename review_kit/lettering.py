"""Draw lines of text into grey pictures. Standard library, plus FFmpeg's drawtext when it has it.

A font file is read for three things: which characters it can draw, how wide they are and, for
TrueType outlines, their shapes. A character the font cannot draw is an error, never a blank or a
box. The built-in renderer draws one glyph per character, so it refuses text that needs shaping.
"""
from bisect import bisect_right
import math
import os
from pathlib import Path
import struct
import unicodedata
import uuid

MAX_COMPOSITE_DEPTH = 8
SUB_ROWS = 4
CURVE_STEPS = 6


class LetteringError(ValueError):
    pass


def clean(text):
    """Composed form, single spaces, without characters that have no picture of their own."""
    text = unicodedata.normalize("NFC", str(text))
    kept = []
    for char in text:
        if char.isspace():
            kept.append(" ")
        elif unicodedata.category(char) in ("Cc", "Cf") or "\ufe00" <= char <= "\ufe0f":
            continue
        else:
            kept.append(char)
    return " ".join("".join(kept).split())


def system_fonts():
    """Font files that are usually present, the ones with Korean first."""
    windows = Path(os.environ.get("WINDIR") or "C:\\Windows") / "Fonts"
    home = Path.home()
    candidates = [
        Path("/System/Library/Fonts/Supplemental/AppleGothic.ttf"),
        Path("/Library/Fonts/NanumGothic.ttf"),
        home / "Library/Fonts/NanumGothic.ttf",
        Path("/usr/share/fonts/truetype/nanum/NanumGothic.ttf"),
        Path("/usr/share/fonts/nanum/NanumGothic.ttf"),
        Path("/usr/share/fonts/TTF/NanumGothic.ttf"),
        windows / "malgun.ttf",
        Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
        Path("/Library/Fonts/Arial Unicode.ttf"),
        Path("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/TTF/DejaVuSans.ttf"),
        Path("/usr/share/fonts/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf"),
        windows / "arial.ttf",
    ]
    return [path for path in candidates if path.is_file()]


# -- Reading a font file -----------------------------------------------------

class Font:
    """One face of a .ttf, .otf or .ttc file (the first face of a collection)."""

    def __init__(self, path):
        self.path = Path(path)
        try:
            self.data = self.path.read_bytes()
        except OSError as exc:
            raise LetteringError("Cannot read the font %s: %s" % (self.path.name, exc))
        try:
            self._parse()
        except (struct.error, IndexError, KeyError, ZeroDivisionError):
            raise LetteringError("Not a usable .ttf, .otf or .ttc font: %s" % self.path.name)
        self._glyphs = {}

    def _parse(self):
        data = self.data
        start = struct.unpack_from(">I", data, 12)[0] if data[:4] == b"ttcf" else 0
        count = struct.unpack_from(">H", data, start + 4)[0]
        tables = {}
        for index in range(count):
            tag, _, offset, length = struct.unpack_from(">4sIII", data, start + 12 + index * 16)
            tables[tag] = (offset, length)
        head, hhea, maxp = tables[b"head"][0], tables[b"hhea"][0], tables[b"maxp"][0]
        self.units = struct.unpack_from(">H", data, head + 18)[0]
        long_loca = struct.unpack_from(">h", data, head + 50)[0]
        self.ascent, self.descent = struct.unpack_from(">hh", data, hhea + 4)
        metrics = struct.unpack_from(">H", data, hhea + 34)[0]
        self.glyph_count = struct.unpack_from(">H", data, maxp + 4)[0]
        if not self.units or not metrics or self.ascent <= self.descent:
            raise IndexError
        hmtx = tables[b"hmtx"][0]
        self.advances = [struct.unpack_from(">H", data, hmtx + 4 * i)[0] for i in range(metrics)]
        self.outlines = b"glyf" in tables and b"loca" in tables
        if self.outlines:
            loca = tables[b"loca"][0]
            form, scale = (">%dI", 1) if long_loca else (">%dH", 2)
            self.loca = [value * scale for value in
                         struct.unpack_from(form % (self.glyph_count + 1), data, loca)]
            self.glyf = tables[b"glyf"][0]
        self._parse_cmap(tables[b"cmap"][0])

    def _parse_cmap(self, table):
        data = self.data
        found = {}
        for index in range(struct.unpack_from(">H", data, table + 2)[0]):
            platform, encoding, offset = struct.unpack_from(">HHI", data, table + 4 + index * 8)
            if platform == 0 or (platform == 3 and encoding in (1, 10)):
                kind = struct.unpack_from(">H", data, table + offset)[0]
                if kind in (4, 12):
                    found.setdefault(kind, table + offset)
        segments = []
        if 12 in found:
            start = found[12]
            for index in range(struct.unpack_from(">I", data, start + 12)[0]):
                first, last, glyph = struct.unpack_from(">III", data, start + 16 + index * 12)
                segments.append((first, last, glyph - first, None))
        elif 4 in found:
            start = found[4]
            size = struct.unpack_from(">H", data, start + 6)[0] // 2
            ends = struct.unpack_from(">%dH" % size, data, start + 14)
            starts = struct.unpack_from(">%dH" % size, data, start + 16 + 2 * size)
            deltas = struct.unpack_from(">%dH" % size, data, start + 16 + 4 * size)
            offsets_at = start + 16 + 6 * size
            offsets = struct.unpack_from(">%dH" % size, data, offsets_at)
            for index in range(size):
                base = offsets_at + 2 * index + offsets[index] if offsets[index] else None
                segments.append((starts[index], ends[index], deltas[index], base))
        else:
            raise KeyError("no Unicode character map")
        segments.sort(key=lambda s: s[0])
        self._segments, self._firsts = segments, [s[0] for s in segments]

    def glyph(self, char):
        """Glyph number of a character, 0 when the font has none."""
        code = ord(char)
        at = bisect_right(self._firsts, code) - 1
        if at < 0:
            return 0
        first, last, delta, base = self._segments[at]
        if code > last:
            return 0
        if base is None:
            number = code + delta
        else:
            address = base + 2 * (code - first)
            if address + 2 > len(self.data):
                return 0
            number = struct.unpack_from(">H", self.data, address)[0]
            number = number + delta if number else 0
        number &= 0xFFFF if code <= 0xFFFF else 0xFFFFFF
        return number if number < self.glyph_count else 0

    def _empty(self, number):
        return self.outlines and self.loca[number + 1] <= self.loca[number]

    def missing(self, text):
        """The first character of cleaned text this font has no picture for, else None."""
        for char in text:
            if char == " ":
                continue
            number = self.glyph(char)
            if not number or self._empty(number):
                return char
        return None

    def advance(self, char, px):
        number = self.glyph(char)
        return self.advances[min(number, len(self.advances) - 1)] * px / self.units

    def width(self, text, px):
        return sum(self.advance(char, px) for char in text)

    def baseline(self, px, line_height):
        """Pixels from the top of a line to the base line, the font's height centred in it."""
        scale = px / self.units
        ascent, descent = self.ascent * scale, -self.descent * scale
        return int(round((line_height - ascent - descent) / 2 + ascent))

    # -- Outlines ------------------------------------------------------------

    def contours(self, number, depth=0):
        """Closed contours of a glyph in font units: lists of (x, y, on_curve)."""
        if depth > MAX_COMPOSITE_DEPTH or self._empty(number):
            return []
        data = self.data
        at = self.glyf + self.loca[number]
        count = struct.unpack_from(">h", data, at)[0]
        at += 10
        if count < 0:
            return self._composite(at, depth)
        ends = struct.unpack_from(">%dH" % count, data, at)
        at += 2 * count
        at += 2 + struct.unpack_from(">H", data, at)[0]
        points = ends[-1] + 1 if ends else 0
        flags = []
        while len(flags) < points:
            flag = data[at]
            at += 1
            flags.append(flag)
            if flag & 8:
                flags.extend([flag] * data[at])
                at += 1
        axes = []
        for short, same in ((2, 16), (4, 32)):
            value, values = 0, []
            for flag in flags[:points]:
                if flag & short:
                    value += data[at] if flag & same else -data[at]
                    at += 1
                elif not flag & same:
                    value += struct.unpack_from(">h", data, at)[0]
                    at += 2
                values.append(value)
            axes.append(values)
        result, first = [], 0
        for end in ends:
            result.append([(axes[0][i], axes[1][i], bool(flags[i] & 1))
                           for i in range(first, end + 1)])
            first = end + 1
        return result

    def _composite(self, at, depth):
        data, result = self.data, []
        while True:
            flags, number = struct.unpack_from(">HH", data, at)
            at += 4
            form = (">hh" if flags & 2 else ">HH") if flags & 1 else (">bb" if flags & 2 else ">BB")
            dx, dy = struct.unpack_from(form, data, at)
            at += struct.calcsize(form)
            if not flags & 2:
                dx = dy = 0  # Point matching, which Korean and Latin fonts do not use.
            a, b, c, d = 1.0, 0.0, 0.0, 1.0
            if flags & 8:
                a = d = struct.unpack_from(">h", data, at)[0] / 16384
                at += 2
            elif flags & 64:
                a, d = (v / 16384 for v in struct.unpack_from(">hh", data, at))
                at += 4
            elif flags & 128:
                a, b, c, d = (v / 16384 for v in struct.unpack_from(">hhhh", data, at))
                at += 8
            if number < self.glyph_count:
                for contour in self.contours(number, depth + 1):
                    result.append([(a * x + c * y + dx, b * x + d * y + dy, on)
                                   for x, y, on in contour])
            if not flags & 32:
                return result

    # -- Rasterising ---------------------------------------------------------

    def bitmap(self, char, px):
        """(left, top, width, height, alpha) of a character; top is relative to the base line."""
        key = (self.glyph(char), px)
        if key not in self._glyphs:
            try:
                self._glyphs[key] = _fill(_edges(self.contours(key[0]), px / self.units))
            except (struct.error, IndexError, ValueError):
                raise LetteringError("The font %s is damaged at %r" % (self.path.name, char))
        return self._glyphs[key]


def _edges(contours, scale):
    """Straight edges (x0, y0, x1, y1), y downwards, of quadratic contours."""
    edges = []
    for contour in contours:
        points = [(x * scale, -y * scale, on) for x, y, on in contour]
        if len(points) < 2:
            continue
        # Start on the curve: on a point that is on it, or between two control points.
        for index, point in enumerate(points):
            if point[2]:
                points = points[index:] + points[:index]
                break
        else:
            first, last = points[0], points[-1]
            points = [((first[0] + last[0]) / 2, (first[1] + last[1]) / 2, True)] + points
        here, control = points[0][:2], None
        for x, y, on in points[1:] + points[:1]:
            if on and control is None:
                edges.append(here + (x, y))
                here = (x, y)
            elif control is None:
                control = (x, y)
            else:
                end = (x, y) if on else ((control[0] + x) / 2, (control[1] + y) / 2)
                previous = here
                for step in range(1, CURVE_STEPS + 1):
                    t = step / CURVE_STEPS
                    u = 1 - t
                    point = tuple(u * u * here[i] + 2 * u * t * control[i] + t * t * end[i]
                                  for i in (0, 1))
                    edges.append(previous + point)
                    previous = point
                here, control = end, None if on else (x, y)
    return edges


def _fill(edges):
    """Anti-aliased non-zero fill: SUB_ROWS scan lines per pixel row, exact across."""
    if not edges:
        return 0, 0, 0, 0, b""
    left = math.floor(min(min(e[0], e[2]) for e in edges))
    right = math.ceil(max(max(e[0], e[2]) for e in edges))
    top = math.floor(min(min(e[1], e[3]) for e in edges))
    bottom = math.ceil(max(max(e[1], e[3]) for e in edges))
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0 or width > 4096 or height > 4096:
        return 0, 0, 0, 0, b""
    alpha = bytearray(width * height)
    for row in range(height):
        cover = [0.0] * (width + 1)
        for sub in range(SUB_ROWS):
            y = top + row + (sub + 0.5) / SUB_ROWS
            crossings = sorted((x0 + (y - y0) * (x1 - x0) / (y1 - y0) - left, 1 if y1 > y0 else -1)
                               for x0, y0, x1, y1 in edges if (y0 <= y < y1) or (y1 <= y < y0))
            winding, opened = 0, 0.0
            for x, direction in crossings:
                if not winding:
                    opened = x
                winding += direction
                if not winding:
                    first, last = int(opened), int(x)
                    if first == last:
                        cover[first] += x - opened
                    else:
                        cover[first] += first + 1 - opened
                        for column in range(first + 1, last):
                            cover[column] += 1.0
                        cover[last] += x - last
        base = row * width
        for column in range(width):
            if cover[column] > 0:
                alpha[base + column] = min(255, int(cover[column] * 255 / SUB_ROWS + 0.5))
    return left, top, width, height, bytes(alpha)


# -- Drawing -----------------------------------------------------------------

def filter_value(text):
    """A value inside an FFmpeg filter graph: escaped for the option, then for the graph."""
    text = text.replace("\\", "\\\\").replace("'", "\\'").replace(":", "\\:")
    return "".join("\\" + char if char in "\\'[],;" else char for char in text)


class Painter:
    """Lines of black text on white, with FFmpeg's drawtext or with the built-in renderer.

    run(arguments) runs FFmpeg and returns its output; work is a folder for drawtext's input.
    """

    def __init__(self, font, run=None, work=None):
        self.font, self.run, self.work = font, run, work
        if run is None and not font.outlines:
            raise LetteringError("%s has no TrueType outlines and this FFmpeg has no drawtext "
                                 "filter; give a .ttf font" % font.path.name)

    def require(self, text):
        """Raise for the first thing in cleaned text that would not be drawn as written."""
        char = self.font.missing(text)
        if char is None and self.run is None:
            for each in text:
                if (unicodedata.category(each).startswith("M")
                        or unicodedata.bidirectional(each) in ("R", "AL")):
                    raise LetteringError("Cannot draw %r (U+%04X): it needs text shaping, which only "
                                         "FFmpeg's drawtext filter does" % (each, ord(each)))
            return
        if char is not None:
            raise LetteringError("Cannot draw %r (U+%04X): the font %s has no such character; give "
                                 "--font with a font that has it" %
                                 (char, ord(char), self.font.path.name))

    def fit(self, text, px, room, lines):
        """Break cleaned text into at most lines lines of room pixels; "..." marks a cut."""
        self.require(text)
        rest, result = text, []
        while rest and len(result) < lines:
            end, used = 0, 0.0
            while end < len(rest):
                used += self.font.advance(rest[end], px)
                if used > room and end:
                    break
                end += 1
            if end < len(rest):
                space = rest.rfind(" ", 0, end + 1)
                if space > end // 2:
                    end = space
            result.append(rest[:end].rstrip())
            rest = rest[end:].lstrip()
        if rest:
            self.require("...")
            last = result[-1]
            while last and self.font.width(last + "...", px) > room:
                last = last[:-1]
            result[-1] = last.rstrip() + "..."
        return result

    def block(self, lines, px, width, line_height):
        """Grey bytes, width x line_height * len(lines): black text on white."""
        height = line_height * len(lines)
        if self.run is None:
            alpha = self._builtin(lines, px, width, line_height)
        else:
            alpha = self._drawtext(lines, px, width, line_height)
        return alpha.translate(_INVERT), width, height

    def _builtin(self, lines, px, width, line_height):
        alpha = bytearray(width * line_height * len(lines))
        baseline = self.font.baseline(px, line_height)
        for number, line in enumerate(lines):
            pen = 0.0
            for char in line:
                if char != " ":
                    left, top, glyph_width, glyph_height, glyph = self.font.bitmap(char, px)
                    x, y = int(round(pen)) + left, number * line_height + baseline + top
                    for row in range(glyph_height):
                        if not 0 <= y + row < line_height * len(lines):
                            continue
                        for column in range(max(0, -x), min(glyph_width, width - x)):
                            at = (y + row) * width + x + column
                            alpha[at] = max(alpha[at], glyph[row * glyph_width + column])
                pen += self.font.advance(char, px)
        return bytes(alpha)

    def _drawtext(self, lines, px, width, line_height):
        even_width, even_height = width + width % 2, line_height * len(lines)
        even_height += even_height % 2
        baseline = self.font.baseline(px, line_height)
        font = filter_value(self.font.path.resolve().as_posix())
        filters, written = ["format=rgb24"], []
        try:
            for number, line in enumerate(lines):
                if not line:
                    continue
                source = Path(self.work) / ("text-%s.txt" % uuid.uuid4().hex)
                source.write_bytes(line.encode("utf-8"))
                written.append(source)
                filters.append("drawtext=fontfile=%s:textfile=%s:expansion=none:fontsize=%d:"
                               "fontcolor=white:x=0:y=%d-max_glyph_a" %
                               (font, filter_value(source.resolve().as_posix()), px,
                                number * line_height + baseline))
            data = self.run(["-f", "lavfi", "-i", "color=c=black:s=%dx%d:r=1:d=1" %
                             (even_width, even_height), "-vf", ",".join(filters), "-frames:v", "1",
                             "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"])
        finally:
            for source in written:
                source.unlink(missing_ok=True)
        if len(data) != even_width * even_height * 3:
            raise LetteringError("FFmpeg drawtext returned no picture")
        red = data[::3]
        return b"".join(red[row * even_width:row * even_width + width]
                        for row in range(line_height * len(lines)))


_INVERT = bytes(range(255, -1, -1))
