"""Small picture PDFs that a person or a model reads instead of a film.

Standard library and FFmpeg only. ``build()`` is the importable form of ``review-kit sheet``.
"""
from bisect import bisect_left, bisect_right, insort
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import html
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import threading
import unicodedata
import uuid
import zlib

import prep_video as prep

from . import __version__, lettering, series


SCHEMA = "review-kit-sheet/1"
MEGABYTE = 1_000_000
# JPEG quantiser steps (FFmpeg -q:v) from best to the lowest that is still readable.
QUALITIES = (3, 5, 8, 12, 16)
# A cover box applies to the pictures this close to its time.
BOX_REACH = 0.5
# Seeking in these containers lands between key frames: start early and decode up to the moment.
COARSE_FORMATS = ("mpeg", "mpegts")
SEEK_MARGIN = 15.0
# Half a millisecond absorbs the rounding of frame times; frames are farther apart than that.
TIME_SLACK = 0.0005
README_FIRST_LINE = "# Picture sheets"

# Page measures in points (A4 upright); pictures and text are made at DOTS pixels per point.
PAGE_WIDTH, PAGE_HEIGHT, MARGIN, GAP, DOTS = 595, 842, 28, 10, 2.5
TITLE_SIZE, TEXT_SIZE, LEADING = 13, 9, 1.35
SUBTITLE_LINES = 3


class SheetError(ValueError):
    pass


def _say(text, error=False):
    """print() that a console without these letters cannot break."""
    stream = sys.stderr if error else sys.stdout
    try:
        print(text, file=stream, flush=True)
    except UnicodeEncodeError:
        encoding = stream.encoding or "ascii"
        print(text.encode(encoding, "backslashreplace").decode(encoding), file=stream, flush=True)


# -- Values and lists --------------------------------------------------------

def parse_time(text):
    """Seconds, mm:ss.s or h:mm:ss.s."""
    parts = str(text).strip().split(":")
    if len(parts) <= 3 and all(re.fullmatch(r"\d+(\.\d+)?", part) for part in parts):
        value = 0.0
        for part in parts:
            value = value * 60 + float(part)
        if math.isfinite(value):
            return value
    raise SheetError("Not a time (seconds, mm:ss or h:mm:ss): %s" % text)


def parse_times(text):
    times = [parse_time(part) for part in str(text).split(",") if part.strip()]
    if not times:
        raise SheetError("--at needs at least one time")
    return sorted(set(times))


def parse_grid(text):
    match = re.fullmatch(r"([1-6])x([1-6])", str(text).strip().lower())
    if not match:
        raise SheetError("--grid is COLUMNSxROWS, each 1 to 6 (for example 2x3), got: %s" % text)
    return int(match.group(1)), int(match.group(2))


def _read_lines(path, what):
    try:
        text = Path(path).expanduser().read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise SheetError("Cannot read %s %s: %s" % (what, Path(path).name, exc))
    for number, line in enumerate(text.splitlines(), 1):
        if line.strip() and not line.lstrip().startswith("#"):
            yield number, line.strip()


def read_boxes(path):
    """[(time, (x, y, w, h), line number)] from "time x y w h" lines, fractions of the picture."""
    boxes = []
    for number, line in _read_lines(path, "--crop-note"):
        parts = line.split()
        try:
            if len(parts) != 5:
                raise ValueError
            boxes.append((parse_time(parts[0]), series.parse_cover(",".join(parts[1:])), number))
        except ValueError:
            raise SheetError("--crop-note line %d needs: time x y w h, with x y w h as fractions of "
                             "the picture (0 to 1), got: %s" % (number, line))
    if not boxes:
        raise SheetError("--crop-note holds no box")
    return boxes


# -- Subtitles ---------------------------------------------------------------

_STAMP = r"(?:(\d+):)?(\d{1,2}):(\d\d)[,.](\d{1,3})"
_TIMING = re.compile(_STAMP + r"\s*-->\s*" + _STAMP)


def parse_subtitles(text):
    """[(start, end, line)] of SRT or WebVTT text."""
    cues = []
    for block in re.split(r"\n[ \t]*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        lines = block.strip().split("\n")
        for index, line in enumerate(lines):
            match = _TIMING.match(line.strip())
            if not match:
                continue
            start, end = (int(h or 0) * 3600 + int(m) * 60 + int(s) + int(f.ljust(3, "0")) / 1000
                          for h, m, s, f in (match.groups()[:4], match.groups()[4:]))
            value = " ".join(lines[index + 1:])
            value = re.sub(r"</?[a-zA-Z0-9][^<>]*>|\{\\[^}]*\}", "", value)
            value = lettering.clean(html.unescape(value))
            if value:
                cues.append((start, end, value))
            break
    return cues


def find_subtitle(film):
    """The .srt or .vtt beside a film with the same base name."""
    stem = unicodedata.normalize("NFC", film.stem)
    found = {}
    for path in sorted(film.parent.iterdir()):
        suffix = path.suffix.lower()
        if suffix in (".srt", ".vtt") and unicodedata.normalize("NFC", path.stem) == stem \
                and path.is_file():
            found.setdefault(suffix, path)
    return found.get(".srt") or found.get(".vtt")


def read_subtitle(path):
    """(cues, note): UTF-8 or UTF-16, else CP949, which many Korean subtitle files use."""
    data = path.read_bytes()
    encodings = ("utf-16",) if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp949")
    for encoding in encodings:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        note = "%s was read as CP949" % path.name if encoding == "cp949" else None
        return parse_subtitles(text), note
    raise SheetError("Cannot read the subtitle file %s; save it as UTF-8" % path.name)


def subtitle_at(cues, seconds):
    return " ".join(text for start, end, text in cues if start - 0.001 <= seconds < end - 0.001)


# -- Which films -------------------------------------------------------------

def collect_films(inputs):
    """Films and the films of folders, as named: a link keeps its name and its subtitle."""
    films, seen = [], set()
    for item in inputs:
        path = Path(item).expanduser().absolute()
        if path.is_dir():
            found = sorted(p for p in path.iterdir() if p.is_file() and not p.name.startswith("."))
            chosen = [p for p in found if p.suffix.lower() in series.VIDEO_SUFFIXES]
            if not chosen:
                raise SheetError("No video files in folder: %s" % item)
            others = [p for p in found if p not in chosen
                      and p.suffix.lower() not in (".srt", ".vtt")]
            if others:
                _say("note: %d non-video file(s) skipped in %s" % (len(others), item), error=True)
        elif path.is_file():
            chosen = [path]
        else:
            raise SheetError("Input does not exist: %s" % item)
        for film in chosen:
            target = film.resolve()
            if target not in seen:
                seen.add(target)
                films.append(film)
    return films


# -- Which moments -----------------------------------------------------------

def frame_at(starts, seconds):
    """The start of the frame on screen at this moment; starts are in order."""
    return starts[max(0, bisect_right(starts, seconds + TIME_SLACK) - 1)]


def choose_times(frames, duration, *, scene, min_gap, max_gap, max_pictures):
    """Moments from scene scores: [(frame seconds, scene score)] of every frame, in order.

    Cuts at least min_gap apart come first, strongest first; stretches longer than max_gap are
    filled evenly; a film gets at least three pictures. Over max_pictures, the moment whose loss
    leaves the smallest hole goes first, and a cut counts double. Returns (times, cuts, left out).
    """
    moments = [t for t, _ in frames]
    first = moments[0]
    points = []
    for seconds, _ in sorted((f for f in frames if f[1] >= scene and f[0] > first),
                             key=lambda f: (-f[1], f[0])):
        at = bisect_left(points, seconds)
        if all(abs(seconds - other) >= min_gap - 1e-6 for other in points[max(0, at - 1):at + 1]):
            insort(points, seconds)
    cuts = set(points)
    if not points or points[0] - first >= min_gap - 1e-6:
        points.insert(0, first)

    fill = []
    for low, high in zip([first] + points, points + [duration]):
        parts = int(math.ceil((high - low) / max_gap - 1e-9))
        fill += [low + (high - low) * i / parts for i in range(1, parts)]
    points = sorted(set(points) | set(fill))
    while len(points) < 3:
        spans = [(high - low, low, high) for low, high in zip(points, points[1:] + [duration])]
        if points[0] > first:
            spans.append((points[0] - first, first, points[0]))
        span, low, high = max(spans)
        middle = (low + high) / 2
        # A short stretch of one and the same frame has nothing more to show.
        if span < 1 and frame_at(moments, middle) in {frame_at(moments, t) for t in points}:
            break
        points = sorted(points + [middle])

    left_out = max(0, len(points) - max_pictures)
    for _ in range(left_out):
        def cost(index):
            before = points[index - 1] if index else first
            after = points[index + 1] if index + 1 < len(points) else duration
            return (after - before) * (2 if points[index] in cuts else 1)
        keep_first = 1 if len(points) > 1 else 0
        points.pop(min(range(keep_first, len(points)), key=cost))
    return points, len(cuts), left_out


def evenly(items, count):
    """count items spread over the list, its first and last among them."""
    if count >= len(items):
        return list(items)
    if count == 1:
        return [items[0]]
    return [items[int(round(i * (len(items) - 1) / (count - 1)))] for i in range(count)]


# -- FFmpeg ------------------------------------------------------------------

def probe_film(tools, path):
    """The film's times on its playback clock, which the container starts at zero.

    "end" is where the picture stops, "length" where the film does (sound may run longer).
    """
    try:
        metadata = prep.probe(path, tools.ffprobe, tools.timeout)
    except prep.PrepError as exc:
        raise SheetError("Cannot read the film: %s" % exc)
    videos = [s for s in metadata.get("streams", []) if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")]
    if not videos:
        raise SheetError("No video stream")
    video, whole = videos[0], metadata.get("format", {})
    frame = 0.04
    for key in ("avg_frame_rate", "r_frame_rate"):
        top, _, bottom = str(video.get(key, "")).partition("/")
        if top.isdigit() and bottom.isdigit() and int(top) and int(bottom):
            frame = int(bottom) / int(top)
            break
    starts = [prep.finite_number(s.get("start_time")) for s in (video, whole)]
    start = max(0.0, starts[0] - starts[1]) if None not in starts else 0.0
    picture = prep.positive_number(video.get("duration"))
    length = prep.positive_number(whole.get("duration"))
    end = start + picture if picture else length
    if not end:
        raise SheetError("The film has no length")
    names = str(whole.get("format_name", "")).split(",")
    return {"start": start, "end": end, "length": length or end, "frame": frame,
            "origin": prep.finite_number(whole.get("start_time")) or 0.0,
            "coarse": any(name in COARSE_FORMATS for name in names), "index": video.get("index", 0)}


def frame_times(tools, path, info):
    """(playback seconds, how long it stays) of every frame, in order.

    The average frame rate says nothing about one frame of a variable-rate film. The packets give
    the times without decoding; AVI and MPEG-PS often leave them out, and then the film is decoded.
    """
    output = series._run_bytes(
        [tools.ffprobe, "-v", "error", "-select_streams", str(info["index"]), "-show_entries",
         "packet=pts_time,duration_time,flags", "-of", "compact=p=0", str(path)],
        max(tools.timeout, info["length"]))
    frames = []
    for line in output.decode("utf-8", "replace").splitlines():
        packet = dict(part.partition("=")[::2] for part in line.strip().split("|"))
        if "D" in packet.get("flags", ""):
            continue
        seconds = prep.finite_number(packet.get("pts_time"))
        if seconds is None:
            if "pts_time" not in packet:
                continue  # Side data on a line of its own.
            starts = [t for t, _ in scene_frames(tools, path, info)]
            return [(t, after - t) for t, after in zip(starts, starts[1:])] + \
                [(starts[-1], info["frame"])]
        seconds -= info["origin"]
        if seconds > -TIME_SLACK:
            frames.append((max(0.0, seconds),
                           prep.positive_number(packet.get("duration_time")) or info["frame"]))
    if not frames:
        raise SheetError("No picture could be decoded")
    return sorted(frames)


def open_film(tools, path):
    """(info, frames); "end" is where the last frame stops, "stated_end" what the file says."""
    info = probe_film(tools, path)
    frames = frame_times(tools, path, info)
    info["stated_end"], info["end"] = info["end"], frames[-1][0] + frames[-1][1]
    info["length"] = max(info["length"], info["end"])
    return info, frames


def scene_frames(tools, path, info):
    """(playback seconds, FFmpeg's scene score) of every frame."""
    # This run decodes the whole film, so a long film gets longer than --timeout.
    output = series._run_bytes(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(path), "-map",
         "0:%d" % info["index"], "-vf", "settb=AVTB,scale='min(320,iw)':-2,format=rgb24,"
         "select='gte(scene,0)',metadata=print:file=-", "-an", "-sn", "-dn", "-f", "null", "-"],
        max(tools.timeout, 2 * info["length"]))
    frames = []
    # One block a frame; a frame may carry other values (a timecode) between these two.
    for block in re.split(r"^frame:", output.decode("utf-8", "replace"), flags=re.M):
        # Whole microseconds: older FFmpeg prints pts_time with too few digits for long films.
        at = re.search(r"\bpts:\s*(-?\d+)", block)
        scored = re.search(r"lavfi\.scene_score=(\S+)", block)
        if at and scored:
            score = prep.finite_number(scored.group(1))
            if score is not None:
                frames.append((max(0.0, int(at.group(1)) / 1e6), score))
    if not frames:
        raise SheetError("No picture could be decoded")
    return sorted(frames)


def take_picture(tools, path, info, start, boxes, size):
    """(width, height, RGB bytes) of the frame that starts at this time, boxes burnt in first."""
    # FFmpeg gives the first frame at or after the seek point.
    seek = max(0.0, start - TIME_SLACK)
    early = max(0.0, seek - SEEK_MARGIN) if info["coarse"] else seek
    filters = ["scale=w='if(gt(sar,0),iw*sar,iw)':h=ih", "setsar=1", "format=yuv420p"]
    filters += series.cover_filters(boxes)
    filters += ["scale=w='min(%d,iw)':h='min(%d,ih)':force_original_aspect_ratio=decrease:"
                "force_divisible_by=2" % size, "format=rgb24"]
    data = tools.run("-ss", "%.6f" % early, "-i", path, "-ss", "%.6f" % (seek - early), "-map",
                     "0:%d" % info["index"], "-frames:v", "1", "-vf", ",".join(filters), "-f",
                     "image2pipe", "-c:v", "ppm", "pipe:1")
    header = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", data)
    if not header:
        raise SheetError("No picture at %s" % series.clock_text(start))
    width, height = int(header.group(1)), int(header.group(2))
    return width, height, data[header.end():header.end() + width * height * 3]


def jpeg(tools, picture, quality):
    width, height, rgb = picture
    return series._run_bytes(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", "%dx%d" % (width, height), "-i", "pipe:0", "-frames:v", "1", "-pix_fmt", "yuvj420p",
         "-q:v", str(quality), "-map_metadata", "-1", "-f", "image2pipe", "-c:v", "mjpeg",
         "pipe:1"], tools.timeout, rgb)


def has_drawtext(tools):
    listing = prep.run([tools.ffmpeg, "-hide_banner", "-filters"], tools.timeout)
    return any(line.split()[1:2] == ["drawtext"] for line in listing.splitlines())


# -- The PDF -----------------------------------------------------------------

def write_pdf(title, pages):
    """pages: lists of (image, x, y from the top, width, height) in points.

    An image is ("jpeg"|"gray", pixel width, pixel height, bytes); grey ones are raw samples.
    """
    objects = [None, None]

    def add(body, stream=None):
        if stream is not None:
            body = b"%s /Length %d >>\nstream\n%s\nendstream" % (body[:-3], len(stream), stream)
        objects.append(body)
        return len(objects)

    page_numbers = []
    for placed in pages:
        names, commands, counts = [], [], {"jpeg": 0, "gray": 0}
        for (kind, width, height, data), x, y, w, h in placed:
            counts[kind] += 1
            name = b"%s%d" % (b"P" if kind == "jpeg" else b"T", counts[kind])
            body = (b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /BitsPerComponent 8 "
                    b"/ColorSpace %s /Filter %s >>" %
                    (width, height, b"/DeviceRGB" if kind == "jpeg" else b"/DeviceGray",
                     b"/DCTDecode" if kind == "jpeg" else b"/FlateDecode"))
            number = add(body, data if kind == "jpeg" else zlib.compress(data, 9))
            names.append(b"/%s %d 0 R" % (name, number))
            commands.append(b"q %.2f 0 0 %.2f %.2f %.2f cm /%s Do Q" %
                            (w, h, x, PAGE_HEIGHT - y - h, name))
        content = add(b"<< >>", b"\n".join(commands))
        page_numbers.append(add(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Resources << /XObject << %s >> >> "
            b"/Contents %d 0 R >>" % (PAGE_WIDTH, PAGE_HEIGHT, b" ".join(names), content)))
    info = add(b"<< /Title <%s> /Producer (review-kit) >>" %
               (b"\xfe\xff" + title.encode("utf-16-be", "replace")).hex().encode("ascii"))
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = (b"<< /Type /Pages /Count %d /Kids [%s] >>" %
                  (len(page_numbers), b" ".join(b"%d 0 R" % n for n in page_numbers)))
    result = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(result))
        result += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = len(result)
    result += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    result += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    result += (b"trailer\n<< /Size %d /Root 1 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" %
               (len(objects) + 1, info, table))
    return bytes(result)


# -- Pages -------------------------------------------------------------------

def _line_height(size):
    return int(round(size * DOTS * LEADING))


def _text(painter, lines, size, x, y, width):
    """A placed grey image of text lines and its height in points."""
    data, pixel_width, pixel_height = painter.block(lines, int(round(size * DOTS)),
                                                    int(width * DOTS), _line_height(size))
    height = pixel_height / DOTS
    return (("gray", pixel_width, pixel_height, data), x, y, pixel_width / DOTS, height), height


class Layout:
    """Title block and a grid of pictures with their captions."""

    def __init__(self, painter, title, columns, rows, caption_lines):
        self.painter, self.columns, self.rows = painter, columns, rows
        self.wide = PAGE_WIDTH - 2 * MARGIN
        self.title = painter.fit(title, int(round(TITLE_SIZE * DOTS)), int(self.wide * DOTS), 2)
        self.head = (len(self.title) * _line_height(TITLE_SIZE) + _line_height(TEXT_SIZE)) / DOTS + 8
        self.cell_width = (self.wide - (columns - 1) * GAP) / columns
        self.cell_height = (PAGE_HEIGHT - 2 * MARGIN - self.head - (rows - 1) * GAP) / rows
        self.box_height = self.cell_height - caption_lines * _line_height(TEXT_SIZE) / DOTS - 3
        if self.box_height < 36:
            raise SheetError("--grid leaves no room for the pictures; use fewer rows")
        self.size = (int(self.cell_width * DOTS) // 2 * 2, int(self.box_height * DOTS) // 2 * 2)
        self.text_width = int(self.cell_width * DOTS)

    def caption(self, parts):
        """Wrap (text, most lines) parts to the width of a cell."""
        lines = []
        for text, most in parts:
            if text:
                lines += self.painter.fit(text, int(round(TEXT_SIZE * DOTS)), self.text_width, most)
        return lines

    def pages(self, cells, info):
        """cells: {"picture": (w, h, rgb), "jpeg": bytes, "lines": caption}."""
        per_page = self.columns * self.rows
        chunks = [cells[i:i + per_page] for i in range(0, len(cells), per_page)]
        head, result = {}, []
        for number, chunk in enumerate(chunks, 1):
            title, height = _text(self.painter, self.title, TITLE_SIZE, MARGIN, MARGIN, self.wide)
            line = "%s | %d picture%s | page %d of %d" % (
                info, len(cells), "" if len(cells) == 1 else "s", number, len(chunks))
            head[number], _ = _text(self.painter, [line], TEXT_SIZE, MARGIN, MARGIN + height,
                                    self.wide)
            placed = [title, head[number]]
            for index, cell in enumerate(chunk):
                row, column = divmod(index, self.columns)
                left = MARGIN + column * (self.cell_width + GAP)
                top = MARGIN + self.head + row * (self.cell_height + GAP)
                width, pixels_high, _ = cell["picture"]
                scale = min(self.cell_width / width, self.box_height / pixels_high)
                picture_width, picture_height = width * scale, pixels_high * scale
                placed.append((("jpeg", width, pixels_high, cell["jpeg"]),
                               left + (self.cell_width - picture_width) / 2, top,
                               picture_width, picture_height))
                if "text" not in cell:
                    cell["text"] = _text(self.painter, cell["lines"], TEXT_SIZE, 0, 0,
                                         self.cell_width)[0]
                image, _, _, text_width, text_height = cell["text"]
                placed.append((image, left, top + picture_height + 3, text_width, text_height))
            result.append(placed)
        return result


def fit_pdf(tools, layout, title, info, cells, max_bytes):
    """(pdf, pages, cells used, notes): lower the quality, then the number of pictures."""
    def render(used, quality):
        for cell in used:
            if quality not in cell.setdefault("made", {}):
                cell["made"][quality] = jpeg(tools, cell["picture"], quality)
            cell["jpeg"] = cell["made"][quality]
        pages = layout.pages(used, info)
        return write_pdf(title, pages), len(pages)

    limit = "%g MB" % (max_bytes / MEGABYTE)
    for quality in QUALITIES:
        pdf, pages = render(cells, quality)
        if len(pdf) <= max_bytes:
            notes = [] if quality == QUALITIES[0] else [
                "over %s at full quality: JPEG quality lowered (q=%d of %d..%d)" %
                (limit, quality, QUALITIES[0], QUALITIES[-1])]
            return pdf, pages, cells, notes
    for count in range(len(cells) - 1, 0, -1):
        used = evenly(cells, count)
        pdf, pages = render(used, QUALITIES[-1])
        if len(pdf) <= max_bytes:
            return pdf, pages, used, [
                "over %s at the lowest quality: %d of %d pictures left out" %
                (limit, len(cells) - count, len(cells))]
    raise SheetError("Even one picture does not fit in --max-mb %g" % (max_bytes / MEGABYTE))


# -- The run -----------------------------------------------------------------

def _length_text(seconds):
    tenths = int(round(seconds * 10))
    hours, rest = divmod(tenths, 36000)
    return ("%d:%02d:%02d.%d" % (hours, rest // 600, rest // 10 % 60, rest % 10) if hours
            else series.clock_text(seconds))


class _Run:
    """What one call shares between its films."""

    def __init__(self, tools, out, options):
        self.tools, self.out, self.options = tools, out, options
        self.work = out / (".sheet-work-%s" % uuid.uuid4().hex[:12])
        self.lock = threading.Lock()
        self.fonts, self.used_boxes = {}, set()
        self.drawtext = False
        if options["font"]:
            font = self.font(options["font"])
            self.drawtext = has_drawtext(tools)
            if not self.drawtext:
                lettering.Painter(font)  # Refuse a font the built-in renderer cannot use.

    def font(self, path):
        with self.lock:
            if path not in self.fonts:
                self.fonts[path] = lettering.Font(path)
            return self.fonts[path]

    def painter(self, texts):
        """The given font, else the first system font that has every character of texts."""
        if self.options["font"]:
            run = (lambda arguments: self.tools.run(*arguments)) if self.drawtext else None
            if run:
                self.work.mkdir(exist_ok=True)
            return lettering.Painter(self.font(self.options["font"]), run, self.work)
        wanted = "".join(texts) + "0123456789:.|"
        first_problem = None
        for path in lettering.system_fonts():
            try:
                font = self.font(path)
                if not font.outlines:
                    continue
            except lettering.LetteringError:
                continue
            char = font.missing(wanted)
            if char is None:
                return lettering.Painter(font)
            first_problem = first_problem or char
        if first_problem is None:
            raise SheetError("No usable font on this system; give --font FILE.ttf")
        raise SheetError("Cannot draw %r (U+%04X) with any font found on this system; give --font "
                         "with a font that has it" % (first_problem, ord(first_problem)))

    def boxes_at(self, seconds):
        found = []
        for at, box, number in self.options["boxes"]:
            if abs(at - seconds) <= BOX_REACH + 1e-6:
                found.append(box)
                with self.lock:
                    self.used_boxes.add(number)
        return found

    def picture(self, film, info, starts, seconds, size):
        """The picture on screen at a moment; starts are the film's frame times."""
        if seconds >= info["end"] - 1e-6:
            raise SheetError("%s is past the end of the picture (%s)" %
                             (series.clock_text(seconds), _length_text(info["end"])))
        return take_picture(self.tools, film, info, frame_at(starts, seconds),
                            self.boxes_at(seconds), size)


def _moments(run, film, info, packets):
    options = run.options
    end = info["end"]
    if options["at"]:
        return list(options["at"]), []
    if options["every"]:
        count = int(math.ceil(end / options["every"] - 1e-9))
        times = [i * options["every"] for i in range(max(1, count))]
        if len(times) <= options["max_pictures"]:
            return times, []
        return evenly(times, options["max_pictures"]), [
            "--every gives %d pictures; --max-pictures left %d out" %
            (len(times), len(times) - options["max_pictures"])]
    frames = scene_frames(run.tools, film, info)
    notes = []
    # The last decoded frame stays as long as its packet says, which may be a long time.
    last = frames[-1][0]
    reached = last + dict(packets)[frame_at([t for t, _ in packets], last)]
    if reached < info["stated_end"] - max(1.0, 2 * info["frame"]):
        notes.append("the picture could only be decoded up to %s of %s" %
                     (_length_text(reached), _length_text(info["stated_end"])))
    times, cuts, left_out = choose_times(
        frames, reached, scene=options["scene"], min_gap=options["min_gap"],
        max_gap=options["max_gap"], max_pictures=options["max_pictures"])
    if left_out:
        notes.append("--max-pictures left out %d of %d moments (%d scene changes found)" %
                     (left_out, left_out + len(times), cuts))
    return times, notes


def _film_sheet(run, film):
    """(pdf, manifest fields, notes) of one film."""
    options = run.options
    identity = prep.identity(film)
    info, packets = open_film(run.tools, film)
    starts = [t for t, _ in packets]
    times, notes = _moments(run, film, info, packets)
    cues = []
    sidecar = find_subtitle(film)
    if sidecar:
        cues, note = read_subtitle(sidecar)
        notes += [note] if note else []
    title = lettering.clean(film.name)
    lines = [subtitle_at(cues, seconds) for seconds in times]
    painter = run.painter([title] + lines)
    layout = Layout(painter, title, *options["grid"], caption_lines=1 + SUBTITLE_LINES)
    cells = []
    for seconds, line in zip(times, lines):
        cells.append({"picture": run.picture(film, info, starts, seconds, layout.size),
                      "time": seconds, "subtitle": line,
                      "lines": layout.caption([(series.clock_text(seconds), 1),
                                               (line, SUBTITLE_LINES)])})
    head = "Length %s | Size %.1f MB" % (_length_text(info["length"]), identity[2] / MEGABYTE)
    pdf, pages, used, more = fit_pdf(run.tools, layout, title, head, cells, options["max_bytes"])
    if prep.identity(film) != identity:
        raise SheetError("The film changed while it was read")
    fields = {"pages": pages, "seconds": round(info["length"], 3),
              "pictures": [{"time": round(c["time"], 3), "subtitle": c["subtitle"]} for c in used]}
    return pdf, fields, notes + more


def _topic_sheet(run, title, picks):
    """One two-column PDF from (film, seconds, note) picks, in their order."""
    title = lettering.clean(title)
    films, wanted = {}, []
    for film, seconds, note in picks:
        if film not in films:
            cues, said = [], None
            sidecar = find_subtitle(film)
            if sidecar:
                cues, said = read_subtitle(sidecar)
            info, packets = open_film(run.tools, film)
            films[film] = (info, cues, said, prep.identity(film), [t for t, _ in packets])
        info, cues = films[film][:2]
        wanted.append((film, info, seconds, lettering.clean(note), subtitle_at(cues, seconds)))
    names = [lettering.clean(film.name) for film, *_ in wanted]
    painter = run.painter([title] + names + [w[3] + w[4] for w in wanted])
    layout = Layout(painter, title, 2, run.options["grid"][1], caption_lines=5)
    cells = []
    for (film, info, seconds, note, line), name in zip(wanted, names):
        moment = ("%s  %s" % (series.clock_text(seconds), note)).strip()
        cells.append({"picture": run.picture(film, info, films[film][4], seconds, layout.size),
                      "film": film.name, "time": seconds, "note": note, "subtitle": line,
                      "lines": layout.caption([(name, 1), (moment, 2), (line, 2)])})
    head = "%d moment%s from %d film%s" % (len(cells), "" if len(cells) == 1 else "s", len(films),
                                           "" if len(films) == 1 else "s")
    pdf, pages, used, notes = fit_pdf(run.tools, layout, title, head, cells,
                                      run.options["max_bytes"])
    if len(used) < len(cells):
        kept = {id(c) for c in used}
        notes.append("left out: " + ", ".join(
            "%s %s" % (c["film"], series.clock_text(c["time"])) for c in cells if id(c) not in kept))
    for film, (_, _, said, identity, _) in films.items():
        notes += [said] if said else []
        if prep.identity(film) != identity:
            raise SheetError("%s changed while it was read" % film.name)
    fields = {"pages": pages, "pictures": [
        {"film": c["film"], "time": round(c["time"], 3), "note": c["note"],
         "subtitle": c["subtitle"]} for c in used]}
    return pdf, fields, notes


# -- Topic lists -------------------------------------------------------------

def read_picks(path, films):
    """[(film path, seconds, note)] from "film time note" lines.

    A film is named as one of the given films (name or name without suffix), else by a path,
    absolute or from the list's folder. A name with spaces may be quoted.
    """
    base = Path(path).expanduser().parent

    def same(a, b):
        return unicodedata.normalize("NFC", a) == unicodedata.normalize("NFC", b)

    def find(name, number):
        for attribute in ("name", "stem"):
            found = [f for f in films if same(getattr(f, attribute), name)]
            if len(found) > 1:
                raise SheetError("--pick line %d: several films are named %s" % (number, name))
            if found:
                return found[0]
        candidate = Path(name).expanduser()
        candidate = candidate if candidate.is_absolute() else base / candidate
        return candidate.absolute() if candidate.is_file() else None

    def split(line, number):
        if line.startswith('"') and line.count('"') >= 2:
            name, rest = line[1:].split('"', 1)
            parts = rest.split(None, 1)
            film = find(name, number)
            if film and parts:
                return film, parse_time(parts[0]), parts[1] if len(parts) > 1 else ""
        else:
            # The film is what stands before the first word that is a time and follows a film.
            for word in list(re.finditer(r"\S+", line))[1:]:
                if re.fullmatch(r"(\d+:){0,2}\d+(\.\d+)?", word.group()):
                    film = find(line[:word.start()].rstrip(), number)
                    if film:
                        return film, parse_time(word.group()), line[word.end():].strip()
        raise SheetError("--pick line %d needs: film time note, with a film that exists: %s" %
                         (number, line))

    picks = [split(line, number) for number, line in _read_lines(path, "--pick")]
    if not picks:
        raise SheetError("--pick holds no moment")
    return picks


# -- The output folder -------------------------------------------------------

def _file_name(stem):
    """A PDF base name that other disks accept too."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", unicodedata.normalize("NFC", stem)).strip(" .")
    while len(name.encode("utf-8")) > 180:
        name = name[:-1]
    return name or "sheet"


def _new_name(stem, taken):
    base, number = _file_name(stem), 1
    name = base + ".pdf"
    while name.casefold() in taken:
        number += 1
        name = "%s-%d.pdf" % (base, number)
    taken.add(name.casefold())
    return name


def _write(path, data):
    """Replace a file in one step, through a new file beside it."""
    temporary = path.parent / (".%s.tmp" % uuid.uuid4().hex)
    try:
        temporary.write_bytes(data)
        os.replace(str(temporary), str(path))
    finally:
        temporary.unlink(missing_ok=True)


def _write_if_new(path, text):
    data = text.encode("utf-8", "replace")
    if not path.is_file() or path.read_bytes() != data:
        _write(path, data)


def _open_out(out):
    """The sheets already listed in the folder; refuse a folder that holds other such files."""
    manifest, readme = out / "MANIFEST.json", out / "README.md"
    if out.exists() and not out.is_dir():
        raise SheetError("The output is not a folder: %s" % out)
    if not out.exists() and not out.parent.is_dir():
        raise SheetError("The parent of the output folder does not exist: %s" % out.parent)
    old = None
    if manifest.exists():
        try:
            old = json.loads(manifest.read_text(encoding="utf-8"))
            if old.get("schema") != SCHEMA:
                raise ValueError
            sheets = list(old["sheets"])
            # The listed names are written to again: none may point outside the folder.
            if any(Path(e["pdf"]).name != e["pdf"] or not e["pdf"].endswith(".pdf")
                   for e in sheets):
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise SheetError("%s is not a sheet manifest; choose another output folder" % manifest)
    elif readme.exists() and readme.read_bytes()[:len(README_FIRST_LINE)] != \
            README_FIRST_LINE.encode():
        raise SheetError("%s already holds a README.md; choose another output folder" % out)
    out.mkdir(exist_ok=True)
    return sheets if old else []


def _readme(sheets, failed):
    def cell(value):
        return str(value).replace("|", "\\|").replace("\n", " ")

    lines = [README_FIRST_LINE, "",
             "Made by `review-kit sheet`: each PDF is read instead of its film. `MANIFEST.json` "
             "holds sizes, SHA256, settings and the time of every picture.", "",
             "| PDF | from | length | pictures | pages | MB |", "|---|---|---|---|---|---|"]
    for entry in sheets:
        source = entry["film"]["name"] if "film" in entry else "topic: %s" % entry["topic"]
        length = _length_text(entry["seconds"]) if "seconds" in entry else ""
        lines.append("| %s |" % " | ".join(cell(v) for v in (
            entry["pdf"], source, length, len(entry["pictures"]), entry["pages"],
            "%.2f" % (entry["bytes"] / MEGABYTE))))
    if failed:
        lines += ["", "## Not done", ""] + ["- %s: %s" % (f["film"], f["error"]) for f in failed]
    return "\n".join(lines) + "\n"


def _save(run, sheets, failed):
    sheets = sorted(sheets, key=lambda e: e["pdf"])
    failed = sorted(failed, key=lambda f: (f["film"], f["error"]))
    _write_if_new(run.out / "MANIFEST.json", json.dumps(
        {"schema": SCHEMA, "tool": {"name": "review-kit", "version": __version__,
                                    "ffmpeg": run.tools.version},
         "sheets": sheets, "failed": failed}, ensure_ascii=False, indent=2) + "\n")
    _write_if_new(run.out / "README.md", _readme(sheets, failed))


def _public_error(error, film=None):
    """An error without local paths, and the same text for the same fault."""
    text = str(error)
    if film is not None:
        text = text.replace(str(film), film.name).replace(str(film.parent) + os.sep, "")
    text = text.replace(str(Path.home()), "~")
    text = re.sub(r" @ (0x)?[0-9a-fA-F]+\]", "]", text)
    return " ".join(text.split())[-300:]


def _up_to_date(out, entry, settings):
    path = out / entry["pdf"]
    return (entry.get("settings") == settings and path.is_file()
            and path.stat().st_size == entry.get("bytes") and prep.sha256(path) == entry["sha256"])


def _store(run, entry, pdf, fields, notes):
    _write(run.out / entry["pdf"], pdf)
    entry.update(fields, bytes=len(pdf), sha256=hashlib.sha256(pdf).hexdigest())
    for note in notes:
        _say("note: %s: %s" % (entry["pdf"], note))
    _say("%s: %d pictures, %d page%s, %.2f MB" %
         (entry["pdf"], len(entry["pictures"]), entry["pages"],
          "" if entry["pages"] == 1 else "s", len(pdf) / MEGABYTE))


def _taken_names(out, sheets):
    taken = {entry["pdf"].casefold() for entry in sheets}
    if out.is_dir():
        taken |= {unicodedata.normalize("NFC", p.name).casefold() for p in out.iterdir()}
    return taken


def _plan_films(run, films, sheets, jobs):
    """(to make, up to date, failed): match the films to the entries of the folder."""
    failed = []

    def look(film):
        sidecar = find_subtitle(film)
        return {"name": film.name, "bytes": film.stat().st_size, "sha256": prep.sha256(film),
                "source": hashlib.sha256(str(film).encode("utf-8", "replace")).hexdigest()[:16],
                "subtitle": prep.sha256(sidecar) if sidecar else None}

    found = []
    with ThreadPoolExecutor(jobs) as pool:
        for film, future in [(f, pool.submit(look, f)) for f in films]:
            try:
                if not film.stat().st_size:
                    raise SheetError("The file is empty")
                found.append((film, future.result()))
            except (OSError, ValueError) as exc:
                failed.append({"film": film.name, "error": _public_error(exc, film)})
    claimed = {}
    # The same content under the same name first, so that a changed film takes no other's PDF;
    # of identical films, each takes the PDF made from its own path.
    for keys in (("sha256", "source"), ("sha256",), ("source",)):
        for film, seen in found:
            if film in claimed:
                continue
            for entry in sheets:
                listed = entry.get("film")
                if (listed and all(listed[key] == seen[key] for key in ("name",) + keys)
                        and all(entry is not other for other in claimed.values())):
                    claimed[film] = entry
                    break
    taken = _taken_names(run.out, sheets)
    todo, current = [], []
    for film, seen in found:
        subtitle = seen.pop("subtitle")
        settings = dict(run.options["settings"], subtitle=subtitle)
        entry = claimed.get(film)
        if entry and entry["film"]["sha256"] == seen["sha256"] \
                and _up_to_date(run.out, entry, settings):
            # The film may have moved: a later, other film at its old path must not claim this PDF.
            entry["film"] = seen
            current.append(entry["pdf"])
            _say("%s: up to date (%s)" % (film.name, entry["pdf"]))
            continue
        name = entry["pdf"] if entry else _new_name(film.stem, taken)
        todo.append((film, entry, {"pdf": name, "film": seen, "settings": settings}))
    return todo, current, failed


def build(inputs, output, *, every=None, at=None, max_pictures=24, min_gap=2.0, max_gap=10.0,
          scene=0.3, grid="2x3", font=None, crop_note=None, max_mb=5.0, jobs=2, topic=None,
          pick=None, timeout=600.0):
    """Write the PDFs into output and return {"out", "made", "current", "failed"}.

    at is the "12.5,40" text of --at; crop_note and pick are paths of list files.
    """
    numbers = [min_gap, max_gap, scene, max_mb, timeout] + ([every] if every is not None else [])
    if not all(math.isfinite(v) and v > 0 for v in numbers):
        raise SheetError("--every, --min-gap, --max-gap, --scene, --max-mb and --timeout must be "
                         "positive numbers")
    if max_pictures < 1 or jobs < 1:
        raise SheetError("--max-pictures and --jobs must be at least 1")
    if min_gap > max_gap:
        raise SheetError("--min-gap must not be larger than --max-gap")
    if every is not None and at is not None:
        raise SheetError("Give --every or --at, not both")
    if (topic is None) != (pick is None):
        raise SheetError("--topic and --pick go together")
    if pick is not None and (every is not None or at is not None):
        raise SheetError("--pick names its own moments; leave out --every and --at")
    if topic is not None and not lettering.clean(topic):
        raise SheetError("--topic needs a title")
    inputs = [inputs] if isinstance(inputs, (str, os.PathLike)) else list(inputs)
    if not inputs and pick is None:
        raise SheetError("Give at least one film or folder")
    out = Path(output).expanduser().absolute()
    times = parse_times(at) if at is not None else None
    columns_rows = parse_grid(grid)
    boxes = read_boxes(crop_note) if crop_note else []
    films = collect_films(inputs)
    picks = read_picks(pick, films) if pick is not None else None
    tools = series.Tools(timeout)
    font_path = Path(font).expanduser().resolve() if font else None
    settings = {"max_mb": max_mb, "grid": list(columns_rows),
                "font": {"name": font_path.name, "sha256": prep.sha256(font_path)}
                if font_path and font_path.is_file() else None,
                "boxes": [[t, list(box)] for t, box, _ in boxes]}
    if topic is None:
        settings.update(every=every, at=times, max_pictures=max_pictures, min_gap=min_gap,
                        max_gap=max_gap, scene=scene)
    options = {"every": every, "at": times, "max_pictures": max_pictures, "min_gap": min_gap,
               "max_gap": max_gap, "scene": scene, "grid": columns_rows, "font": font_path,
               "boxes": boxes, "max_bytes": int(max_mb * MEGABYTE), "settings": settings}
    run = _Run(tools, out, options)
    sheets = _open_out(out)
    try:
        if topic is not None:
            return _build_topic(run, sheets, topic, picks)
        return _build_films(run, sheets, films, jobs)
    finally:
        shutil.rmtree(run.work, ignore_errors=True)


def _warn_unused_boxes(run):
    unused = [number for _, _, number in run.options["boxes"] if number not in run.used_boxes]
    if unused:
        _say("WARNING: no picture is within %g s of --crop-note line %s: nothing was covered for "
             "it" % (BOX_REACH, ", ".join(map(str, unused))), error=True)


def _build_films(run, sheets, films, jobs):
    todo, current, failed = _plan_films(run, films, sheets, jobs)
    for item in failed:
        _say("FAILED %s: %s" % (item["film"], item["error"]), error=True)
    # Entries of films that this run does not name stay as they are.
    made = []
    pool = ThreadPoolExecutor(jobs)
    try:
        futures = {pool.submit(_film_sheet, run, film): (film, old, entry)
                   for film, old, entry in todo}
        for future in as_completed(futures):
            film, old, entry = futures[future]
            try:
                _store(run, entry, *future.result())
            except (OSError, ValueError, RuntimeError, prep.PrepError) as exc:
                error = _public_error(exc, film)
                failed.append({"film": film.name, "error": error})
                _say("FAILED %s: %s" % (film.name, error), error=True)
                continue
            if old is not None:
                sheets.remove(old)
            sheets.append(entry)
            made.append(entry["pdf"])
            _save(run, sheets, failed)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    _save(run, sheets, failed)
    if made and not current:
        _warn_unused_boxes(run)
    _say("sheets: %d made, %d up to date, %d failed -> %s" %
         (len(made), len(current), len(failed), run.out))
    return {"out": run.out, "made": made, "current": current, "failed": failed}


def _build_topic(run, sheets, topic, picks):
    title = lettering.clean(topic)
    seen = {}
    for film, _, _ in picks:
        if film not in seen:
            sidecar = find_subtitle(film)
            seen[film] = [film.name, prep.sha256(film),
                          prep.sha256(sidecar) if sidecar else None]
    settings = dict(run.options["settings"],
                    picks=[seen[film] + [seconds, note] for film, seconds, note in picks])
    old = next((e for e in sheets if e.get("topic") == title), None)
    failed = []
    if old and _up_to_date(run.out, old, settings):
        _say("%s: up to date" % old["pdf"])
        return {"out": run.out, "made": [], "current": [old["pdf"]], "failed": failed}
    name = old["pdf"] if old else _new_name(title, _taken_names(run.out, sheets))
    entry = {"pdf": name, "topic": title, "settings": settings}
    _store(run, entry, *_topic_sheet(run, title, picks))
    if old is not None:
        sheets.remove(old)
    sheets.append(entry)
    _save(run, sheets, failed)
    _warn_unused_boxes(run)
    return {"out": run.out, "made": [name], "current": [], "failed": failed}


# -- Command line ------------------------------------------------------------

def add_arguments(parser):
    parser.add_argument("inputs", nargs="*", metavar="film-or-folder",
                        help="films, or folders whose films are taken (not recursive)")
    parser.add_argument("-o", "--output", required=True, help="folder for the PDFs")
    moments = parser.add_mutually_exclusive_group()
    moments.add_argument("--every", type=prep.finite_positive, metavar="N",
                         help="a picture every N seconds instead of at scene changes")
    moments.add_argument("--at", metavar="TIMES",
                         help="pictures at these times, such as 12.5,40,01:02.5")
    parser.add_argument("--max-pictures", type=prep.positive_int, default=24,
                        help="most pictures in a film's PDF (default 24)")
    parser.add_argument("--min-gap", type=prep.finite_positive, default=2.0,
                        help="smallest seconds between pictures at scene changes (default 2)")
    parser.add_argument("--max-gap", type=prep.finite_positive, default=10.0,
                        help="largest seconds without a picture (default 10)")
    parser.add_argument("--scene", type=prep.finite_positive, default=0.3,
                        help="FFmpeg scene score that counts as a change, 0 to 1 (default 0.3)")
    parser.add_argument("--grid", default="2x3", help="pictures a page, COLUMNSxROWS (default 2x3)")
    parser.add_argument("--font", help="font file for the text; default: a system font that has "
                                       "every character")
    parser.add_argument("--crop-note", metavar="FILE",
                        help='lines "time x y w h" (fractions of the picture) to cover')
    parser.add_argument("--max-mb", type=prep.finite_positive, default=5.0,
                        help="decimal MB limit of a PDF (default 5)")
    parser.add_argument("--jobs", type=prep.positive_int, default=2,
                        help="films worked on at once (default 2)")
    parser.add_argument("--topic", metavar="TITLE",
                        help="one PDF of chosen moments of many films; needs --pick")
    parser.add_argument("--pick", metavar="LIST", help='lines "film time note"')
    parser.add_argument("--timeout", type=prep.finite_positive, default=600.0,
                        help="seconds per FFmpeg run (default 600)")


def main_from_args(args):
    try:
        result = build(args.inputs, args.output, every=args.every, at=args.at,
                       max_pictures=args.max_pictures, min_gap=args.min_gap, max_gap=args.max_gap,
                       scene=args.scene, grid=args.grid, font=args.font,
                       crop_note=args.crop_note, max_mb=args.max_mb, jobs=args.jobs,
                       topic=args.topic, pick=args.pick, timeout=args.timeout)
    except prep.PrepError as exc:
        raise SheetError(str(exc))
    return 1 if result["failed"] else 0
