#!/usr/bin/env python3
"""`review-kit sheet` on made films; Python stdlib + installed FFmpeg only.

CI runs these as part of test_review_kit.py. The films come from FFmpeg's test sources and the
text from a tiny font built here, so the results do not depend on the machine's fonts. Opening
the PDFs in a second reader uses what the machine has; on GitHub Actions pypdfium2 is installed
into a temporary folder when there is none.
"""
import contextlib
import hashlib
import importlib
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from unittest import mock
import zlib

from review_kit import cli, lettering, series, sheet

__all__ = ["SheetValueTests", "SheetLetteringTests", "SheetFilmTests", "SheetFolderTests",
           "SheetTopicTests"]

KOREAN = ("안녕하세요", "첫 장면", "둘째 줄", "셋째 끝", "비교", "긴 자막")
SECOND_READER = "pypdfium2==4.30.0"
PICTURE_MB = sheet.MEGABYTE


def ffmpeg(*options, data=None):
    result = subprocess.run([shutil.which("ffmpeg"), "-hide_banner", "-v", "error", "-y"]
                            + [str(o) for o in options], capture_output=True, timeout=300,
                            **({"input": data} if data is not None
                               else {"stdin": subprocess.DEVNULL}))
    if result.returncode:
        raise AssertionError(result.stderr.decode("utf-8", "replace"))
    return result.stdout


def colour_film(path, parts, size="160x90", rate=10, extra=()):
    """A film of plain colours, so that its cuts are at known times: [(colour, seconds)]."""
    inputs = []
    for colour, seconds in parts:
        inputs += ["-f", "lavfi", "-i", "color=%s:s=%s:r=%s:d=%s" % (colour, size, rate, seconds)]
    ffmpeg(*inputs, "-filter_complex", "%sconcat=n=%d" %
           ("".join("[%d]" % i for i in range(len(parts))), len(parts)),
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", *extra, path)


# -- A tiny TrueType font ----------------------------------------------------

def _simple_glyph(contours):
    """contours: lists of (x, y, on_curve)."""
    if not contours:
        return b""
    points = [p for contour in contours for p in contour]
    ends, total = [], 0
    for contour in contours:
        total += len(contour)
        ends.append(total - 1)
    data = struct.pack(">hhhhh", len(contours), min(p[0] for p in points),
                       min(p[1] for p in points), max(p[0] for p in points),
                       max(p[1] for p in points))
    data += struct.pack(">%dHH" % len(ends), *ends, 0)
    data += bytes(1 if p[2] else 0 for p in points)
    for axis in (0, 1):
        before = 0
        for point in points:
            data += struct.pack(">h", point[axis] - before)
            before = point[axis]
    return data


def _box(left, bottom, right, top):
    return [(left, bottom, True), (left, top, True), (right, top, True), (right, bottom, True)]


def make_font(path, characters):
    """A font with a different shape for every character, drawn from the bits of its number.

    "O" is a ring of curve points only and "Q" is a composite of two other glyphs.
    """
    characters = sorted(set(characters) | {" "})
    glyphs, advances = [_simple_glyph([_box(100, 0, 500, 700)])], [600]
    order = {}
    for number, char in enumerate(characters, 1):
        order[char] = number
    for number, char in enumerate(characters, 1):
        wide = 1000 if ord(char) > 0x2E80 else 600
        advances.append(wide)
        if char == " ":
            glyphs.append(b"")
        elif char == "O":
            outer = [(50, 0, False), (50, 700, False), (550, 700, False), (550, 0, False)]
            glyphs.append(_simple_glyph([outer]))
        elif char == "Q":
            parts = struct.pack(">HHhh", 0x0001 | 0x0002 | 0x0020, order["I"], 0, 0)
            parts += struct.pack(">HHhh", 0x0001 | 0x0002, order["-"], 0, 300)
            glyphs.append(struct.pack(">hhhhh", -1, 0, 0, wide, 800) + parts)
        elif char == "I":
            glyphs.append(_simple_glyph([_box(250, 0, 350, 700)]))
        elif char == "-":
            glyphs.append(_simple_glyph([_box(50, 300, 550, 400)]))
        else:
            contours = [_box(60, 0, wide - 60, 60)]
            for bit in range(14):
                if number >> bit & 1:
                    column, row = bit % 2, bit // 2
                    left = 80 + column * (wide // 2 - 60)
                    contours.append(_box(left, 100 + row * 90, left + wide // 2 - 120,
                                         160 + row * 90))
            glyphs.append(_simple_glyph(contours))
    glyphs = [g + b"\0" * (-len(g) % 4) for g in glyphs]
    offsets = [0]
    for glyph in glyphs:
        offsets.append(offsets[-1] + len(glyph))
    count = len(glyphs)

    codes = sorted((ord(c), order[c]) for c in characters) + [(0xFFFF, 0)]
    segments = len(codes)
    power = 2 ** int(math.log2(segments))
    cmap4 = struct.pack(">HHHHHHH", 4, 16 + 8 * segments, 0, 2 * segments, 2 * power,
                        int(math.log2(power)), 2 * (segments - power))
    cmap4 += struct.pack(">%dHH" % segments, *[c for c, _ in codes], 0)
    cmap4 += struct.pack(">%dH" % segments, *[c for c, _ in codes])
    cmap4 += struct.pack(">%dH" % segments, *[(g - c) & 0xFFFF for c, g in codes])
    cmap4 += struct.pack(">%dH" % segments, *[0] * segments)
    names = [(1, "Sheet Test"), (2, "Regular"), (4, "Sheet Test"), (6, "SheetTest")]
    strings, records = b"", b""
    for name_id, value in names:
        encoded = value.encode("utf-16-be")
        records += struct.pack(">HHHHHH", 3, 1, 0x409, name_id, len(encoded), len(strings))
        strings += encoded
    tables = {
        b"cmap": struct.pack(">HHHHI", 0, 1, 3, 1, 12) + cmap4,
        b"glyf": b"".join(glyphs),
        b"head": struct.pack(">IIIIHHqqhhhhHHhhh", 0x10000, 0x10000, 0, 0x5F0F3CF5, 3, 1000, 0, 0,
                             0, -200, 1000, 800, 0, 8, 2, 1, 0),
        b"hhea": struct.pack(">IhhhHhhhhhhhhhhhH", 0x10000, 800, -200, 0, 1000, 0, 0, 1000, 1, 0, 0,
                             0, 0, 0, 0, 0, count),
        b"hmtx": b"".join(struct.pack(">Hh", a, 0) for a in advances),
        b"loca": struct.pack(">%dI" % len(offsets), *offsets),
        b"maxp": struct.pack(">IHHHHHHHHHHHHHH", 0x10000, count, 200, 40, 200, 40, 1, 0, 0, 0, 0, 0,
                             0, 4, 1),
        b"name": struct.pack(">HHH", 0, len(names), 6 + 12 * len(names)) + records + strings,
        b"post": struct.pack(">I", 0x30000) + b"\0" * 28,
    }
    offset = 12 + 16 * len(tables)
    directory, body = b"", b""
    for tag in sorted(tables):
        data = tables[tag]
        directory += struct.pack(">4sIII", tag, 0, offset + len(body), len(data))
        body += data + b"\0" * (-len(data) % 4)
    power = 2 ** int(math.log2(len(tables)))
    path.write_bytes(struct.pack(">IHHHH", 0x10000, len(tables), 16 * power, int(math.log2(power)),
                                 16 * (len(tables) - power)) + directory + body)
    return path


TEXT_CHARACTERS = [chr(c) for c in range(33, 127)] + [c for word in KOREAN for c in word if c != " "]


# -- Reading the PDF back ----------------------------------------------------

def read_pdf(path):
    """The pages of a sheet PDF, each a list of placed images, read through its own table."""
    data = path.read_bytes()
    assert data.startswith(b"%PDF-") and data.rstrip().endswith(b"%%EOF")
    table = int(re.search(rb"startxref\s+(\d+)\s+%%EOF\s*$", data).group(1))
    assert data[table:table + 4] == b"xref"
    size = int(re.match(rb"xref\n0 (\d+)\n", data[table:]).group(1))
    entries = data[table:].split(b"\n")[2:2 + size]
    objects = {}
    for number, entry in enumerate(entries[1:], 1):
        at = int(entry.split()[0])
        head = b"%d 0 obj\n" % number
        assert data[at:at + len(head)] == head, "wrong offset of object %d" % number
        at += len(head)
        close = data.index(b">>", at)
        stream_at, end = data.find(b">>\nstream\n", at), data.find(b"\nendobj", at)
        if stream_at >= 0 and stream_at < end:
            body = data[at:stream_at + 2]
            length = int(re.search(rb"/Length (\d+)", body).group(1))
            start = stream_at + len(b">>\nstream\n")
            assert data[start + length:].startswith(b"\nendstream")
            objects[number] = (body, data[start:start + length])
        else:
            assert close >= 0
            objects[number] = (data[at:end], None)
    root = int(re.search(rb"/Root (\d+) 0 R", data[table:]).group(1))
    tree = int(re.search(rb"/Pages (\d+) 0 R", objects[root][0]).group(1))
    kids = [int(n) for n in re.findall(rb"(\d+) 0 R",
                                       objects[tree][0].split(b"/Kids [")[1])]
    assert len(kids) == int(re.search(rb"/Count (\d+)", objects[tree][0]).group(1))
    pages = []
    for kid in kids:
        page = objects[kid][0]
        names = dict(re.findall(rb"/([PT]\d+) (\d+) 0 R", page))
        content = objects[int(re.search(rb"/Contents (\d+) 0 R", page).group(1))][1]
        placed = []
        for w, h, x, y, name in re.findall(
                rb"q ([\d.]+) 0 0 ([\d.]+) ([\d.-]+) ([\d.-]+) cm /([PT]\d+) Do Q", content):
            body, stream = objects[int(names[name])]
            width, height = (int(re.search(rb"/%s (\d+)" % key, body).group(1))
                             for key in (b"Width", b"Height"))
            jpeg = b"/DCTDecode" in body
            placed.append({"picture": name.startswith(b"P"), "x": float(x),
                           "top": sheet.PAGE_HEIGHT - float(y) - float(h), "w": float(w),
                           "h": float(h), "width": width, "height": height,
                           "data": stream if jpeg else zlib.decompress(stream)})
        pages.append(placed)
    return pages


def pictures(pages):
    return [image for page in pages for image in page if image["picture"]]


def captions(pages):
    """For each picture the text image right under it."""
    found = []
    for page in pages:
        for picture in (i for i in page if i["picture"]):
            below = [i for i in page if not i["picture"]
                     and abs(i["top"] - (picture["top"] + picture["h"] + 3)) < 0.1
                     and i["x"] - 0.1 <= picture["x"] <= i["x"] + i["w"]]
            assert len(below) == 1, "a picture without one caption under it"
            found.append(below[0])
    return found


def rgb(image):
    data = ffmpeg("-f", "mjpeg", "-i", "pipe:0", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
                  data=image["data"])
    assert len(data) == image["width"] * image["height"] * 3
    return data


def colour_at(image, fx=0.5, fy=0.5, data=None):
    data = data or rgb(image)
    at = (int(fy * image["height"]) * image["width"] + int(fx * image["width"])) * 3
    return tuple(data[at:at + 3])


def colour_name(value):
    names = {"red": (255, 0, 0), "blue": (0, 0, 255), "green": (0, 128, 0),
             "white": (255, 255, 255), "black": (0, 0, 0), "yellow": (255, 255, 0)}
    return min(names, key=lambda n: sum((a - b) ** 2 for a, b in zip(names[n], value)))


# -- A second reader ---------------------------------------------------------

_QUARTZ = """
ObjC.import('AppKit'); ObjC.import('Quartz');
function run(argv) {
  const doc = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(argv[0]));
  if (doc.isNil()) return 'unreadable';
  let drawn = 0;
  for (let i = 0; i < doc.pageCount; i++) {
    const image = doc.pageAtIndex(i).thumbnailOfSizeForBox($.NSMakeSize(149, 211), 1);
    const rep = $.NSBitmapImageRep.imageRepWithData(image.TIFFRepresentation);
    let dark = false;
    for (let y = 0; y < rep.pixelsHigh && !dark; y += 2)
      for (let x = 0; x < rep.pixelsWide && !dark; x += 2)
        if (rep.colorAtXY(x, y).greenComponent < 0.9) dark = true;
    if (dark) drawn++;
  }
  return doc.pageCount + ' ' + drawn;
}
"""


def _pdfium(module, path):
    document = module.PdfDocument(path.read_bytes())
    try:
        counts = []
        for number in range(len(document)):
            page = document[number]
            bitmap = page.render(scale=0.25)
            drawn = min(bytes(bitmap.buffer)) < 200
            images = len(list(page.get_objects(filter=[module.raw.FPDF_PAGEOBJ_IMAGE])))
            counts.append((drawn, images))
        return counts
    finally:
        document.close()


def second_reader(test):
    """A function path -> [(page has ink, images or None)] using another PDF implementation."""
    try:
        module = importlib.import_module("pypdfium2")
        return lambda path: _pdfium(module, path)
    except ImportError:
        pass
    if sys.platform == "darwin" and shutil.which("osascript"):
        def quartz(path):
            result = subprocess.run(["osascript", "-l", "JavaScript", "-e", _QUARTZ, str(path)],
                                    capture_output=True, text=True, timeout=120)
            test.assertEqual(result.returncode, 0, result.stderr)
            total, drawn = (int(n) for n in result.stdout.split())
            return [(i < drawn, None) for i in range(total)]
        return quartz
    if os.environ.get("GITHUB_ACTIONS") != "true":
        test.skipTest("No second PDF reader (pypdfium2, or macOS Quartz)")
    folder = tempfile.mkdtemp()
    test.addCleanup(shutil.rmtree, folder, True)
    subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                    "--no-deps", "--only-binary=:all:", "--target", folder, SECOND_READER],
                   check=True, timeout=600)
    sys.path.insert(0, folder)
    test.addCleanup(sys.path.remove, folder)
    module = importlib.import_module("pypdfium2")
    return lambda path: _pdfium(module, path)


# -- Tests -------------------------------------------------------------------

class SheetValueTests(unittest.TestCase):
    def test_times_and_lists(self):
        self.assertEqual(sheet.parse_times("40, 12.5,01:02.5"), [12.5, 40.0, 62.5])
        self.assertEqual(sheet.parse_time("1:00:00.5"), 3600.5)
        for bad in ("", "-1", "a", "1:2:3:4", "1,5", "nan"):
            with self.subTest(value=bad), self.assertRaises(sheet.SheetError):
                sheet.parse_time(bad)
        self.assertEqual(sheet.parse_grid("3x4"), (3, 4))
        for bad in ("2", "0x3", "7x1", "axb"):
            with self.subTest(value=bad), self.assertRaises(sheet.SheetError):
                sheet.parse_grid(bad)
        with tempfile.TemporaryDirectory() as folder:
            note = Path(folder) / "boxes.txt"
            note.write_text("# time x y w h\n\n00:01.5 0.1 0.2 0.3 0.4\n", encoding="utf-8")
            self.assertEqual(sheet.read_boxes(note), [(1.5, (0.1, 0.2, 0.3, 0.4), 3)])
            for bad in ("1 0.1 0.2 0.3", "1 10 20 30 40", "x 0 0 1 1", "# nothing"):
                note.write_text(bad + "\n", encoding="utf-8")
                with self.subTest(value=bad), self.assertRaises(sheet.SheetError):
                    sheet.read_boxes(note)

    def test_subtitle_files(self):
        srt = ("1\n00:00:01,000 --> 00:00:02,500\n<i>첫</i> 줄\n{\\an8}둘째 &amp; 셋째\n\n"
               "2\n00:00:02,500 --> 00:00:03,000\na < b\n")
        cues = sheet.parse_subtitles(srt.replace("\n", "\r\n"))
        self.assertEqual(cues, [(1.0, 2.5, "첫 줄 둘째 & 셋째"), (2.5, 3.0, "a < b")])
        self.assertEqual(sheet.subtitle_at(cues, 2.5), "a < b")
        self.assertEqual(sheet.subtitle_at(cues, 0.9), "")
        vtt = "WEBVTT\n\nNOTE made\n\nintro\n00:01.000 --> 00:02.000 align:start\n<v A>Hello</v>\n"
        self.assertEqual(sheet.parse_subtitles(vtt), [(1.0, 2.0, "Hello")])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.srt"
            for encoding, note in (("utf-8-sig", False), ("utf-16", False), ("cp949", True)):
                path.write_bytes("1\n00:00:01,000 --> 00:00:02,000\n안녕\n".encode(encoding))
                cues, said = sheet.read_subtitle(path)
                self.assertEqual((cues, bool(said)), ([(1.0, 2.0, "안녕")], note), encoding)
            film = Path(folder) / (unicodedata.normalize("NFD", "영상") + ".mp4")
            film.write_bytes(b"x")
            (Path(folder) / "영상.VTT").write_text(vtt, encoding="utf-8")
            self.assertEqual(sheet.find_subtitle(film).name, "영상.VTT")

    def test_scene_moments(self):
        frames = [(n / 10, 0.9 if n in (10, 12, 55) else 0.01) for n in range(600)]
        frames[12] = (1.2, 0.95)
        times, cuts, left_out = sheet.choose_times(frames, 60.0, scene=0.3, min_gap=2, max_gap=10,
                                                   max_pictures=24)
        # Of two cuts closer than --min-gap the stronger stays; no stretch is over --max-gap.
        self.assertIn(1.2, times)
        self.assertNotIn(1.0, times)
        self.assertIn(5.5, times)
        self.assertEqual((cuts, left_out), (2, 0))
        self.assertTrue(all(b - a <= 10.05 for a, b in zip(times, times[1:] + [60.0])), times)
        capped, _, left_out = sheet.choose_times(frames, 60.0, scene=0.3, min_gap=2, max_gap=10,
                                                 max_pictures=4)
        self.assertEqual((len(capped), left_out), (4, len(times) - 4))
        self.assertEqual(capped[0], times[0])
        still = [(n / 10, 0.0) for n in range(40)]
        self.assertEqual(len(sheet.choose_times(still, 4.0, scene=0.3, min_gap=2, max_gap=10,
                                                max_pictures=24)[0]), 3)
        self.assertEqual(sheet.choose_times([(0.0, 0.0)], 0.1, scene=0.3, min_gap=2, max_gap=10,
                                            max_pictures=24)[0], [0.0])
        self.assertEqual(sheet.evenly(list(range(10)), 4), [0, 3, 6, 9])

    def test_options_that_contradict(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            for options in ({"every": 1, "at": "1"}, {"topic": "T"}, {"pick": "list"},
                            {"min_gap": 5, "max_gap": 2}, {"max_mb": 0}, {"jobs": 0},
                            {"max_pictures": 0}, {"grid": "9x9"}):
                with self.subTest(options=options), self.assertRaises(sheet.SheetError):
                    sheet.build(["film.mp4"], out, **options)
            with self.assertRaises(sheet.SheetError):
                sheet.build([], out)
            self.assertFalse(out.exists())


class SheetLetteringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.work = Path(cls.temporary.name).resolve()
        cls.font = lettering.Font(make_font(cls.work / "test.ttf", TEXT_CHARACTERS))

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def ink(self, text, painter=None):
        painter = painter or lettering.Painter(self.font)
        data, width, height = painter.block([text], 40, 200, 50)
        self.assertEqual(len(data), width * height)
        return {(at % width, at // width) for at, value in enumerate(data) if value < 128}, data

    def test_outlines_are_filled(self):
        # A 100 x 700 unit bar at 40 px per 1000 units: 4 x 28 pixels, exactly.
        dark, data = self.ink("I")
        self.assertEqual({x for x, _ in dark}, {10, 11, 12, 13})
        self.assertEqual(len(dark), 4 * 28)
        self.assertEqual(set(data), {0, 255})
        ring, data = self.ink("O")
        self.assertIn((12, sum(y for _, y in ring) // len(ring)), ring)
        self.assertTrue(set(data) - {0, 255}, "curves are anti-aliased")
        # Only off-curve control points: the corners of their square stay white.
        top, left = min(y for _, y in ring), min(x for x, _ in ring)
        self.assertNotIn((left, top), ring)
        composite, _ = self.ink("Q")
        bar, _ = self.ink("-")
        upright, _ = self.ink("I")
        self.assertEqual(composite, upright | {(x, y - 12) for x, y in bar})

    def test_korean_and_english_are_drawn(self):
        seen = {}
        for text in ("안녕", "하세", "AB", "ab"):
            dark, data = self.ink(text)
            self.assertTrue(dark, text)
            seen[text] = data
        self.assertEqual(len(set(seen.values())), 4)
        # Decomposed Hangul, as macOS file names have it, is composed before it is drawn.
        self.assertEqual(lettering.clean(unicodedata.normalize("NFD", "안녕") + "\u200b\t!"),
                         "안녕 !")

    def test_a_character_without_a_glyph_stops(self):
        painter = lettering.Painter(self.font)
        for char in ("뷁", "\U0001F600", "é"):
            with self.subTest(char=char), self.assertRaisesRegex(lettering.LetteringError,
                                                                 "U\\+%04X" % ord(char)):
                painter.fit("AB " + char, 22, 500, 2)
        shaped = make_font(self.work / "shaped.ttf", TEXT_CHARACTERS + ["א", "\u0301", "q"])
        with self.assertRaisesRegex(lettering.LetteringError, "shaping"):
            lettering.Painter(lettering.Font(shaped)).fit("q\u0301", 22, 500, 1)
        with self.assertRaisesRegex(lettering.LetteringError, "shaping"):
            lettering.Painter(lettering.Font(shaped)).fit("א", 22, 500, 1)
        broken = self.work / "not-a-font.ttf"
        broken.write_bytes(b"not a font at all")
        with self.assertRaisesRegex(lettering.LetteringError, "Not a usable"):
            lettering.Font(broken)
        with self.assertRaisesRegex(lettering.LetteringError, "Cannot read"):
            lettering.Font(self.work / "absent.ttf")

    def test_long_lines_wrap_and_mark_a_cut(self):
        painter = lettering.Painter(self.font)
        lines = painter.fit("aaa bbb ccc ddd eee", 20, 100, 3)
        self.assertEqual(lines, ["aaa bbb", "ccc ddd", "eee"])
        cut = painter.fit("aaa bbb ccc ddd eee", 20, 100, 2)
        self.assertEqual(len(cut), 2)
        self.assertTrue(cut[-1].endswith("..."))
        self.assertTrue(all(self.font.width(line, 20) <= 100 for line in cut))
        unbroken = painter.fit("a" * 40, 20, 100, 9)
        self.assertEqual("".join(unbroken), "a" * 40)

    def test_filter_values_survive_ffmpeg(self):
        folder = self.work / "a folder, with 'quotes' [and];"
        folder.mkdir()
        target = folder / "out.txt"
        ffmpeg("-f", "lavfi", "-i", "color=s=16x16:d=0.1", "-vf", "metadata=add:key=k:value=v,"
               "metadata=print:file=%s" % lettering.filter_value(target.as_posix()),
               "-f", "null", "-")
        self.assertIn("k=v", target.read_text(encoding="utf-8"))

    def test_drawtext_when_ffmpeg_has_it(self):
        tools = series.Tools(120)
        if not sheet.has_drawtext(tools):
            self.skipTest("This FFmpeg has no drawtext filter")
        folder = self.work / "fonts, 'quoted' [1]"
        folder.mkdir(exist_ok=True)
        font = lettering.Font(shutil.copy(self.font.path, folder / "test.ttf"))
        painter = lettering.Painter(font, lambda arguments: tools.run(*arguments), folder)
        korean, data = self.ink("안녕", painter)
        english, other = self.ink("AB", painter)
        self.assertTrue(korean and english)
        self.assertNotEqual(data, other)
        builtin, _ = self.ink("안녕")
        for axis in (0, 1):
            self.assertLessEqual(abs(min(p[axis] for p in korean) - min(p[axis] for p in builtin)),
                                 3)
        self.assertEqual(list(folder.iterdir()), [folder / "test.ttf"])

    def test_system_font_with_korean(self):
        for path in lettering.system_fonts():
            font = lettering.Font(path)
            if font.outlines and font.missing("한글") is None:
                break
        else:
            self.skipTest("No system font with Korean")
        painter = lettering.Painter(font)
        painter.require("한글 abc")
        one, _ = self.ink("한", painter)
        two, _ = self.ink("글", painter)
        self.assertGreater(len(one), 50)
        self.assertNotEqual(one, two)


class _FilmCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            raise unittest.SkipTest("Installed ffmpeg and ffprobe required")
        cls.temporary = tempfile.TemporaryDirectory()
        cls.work = Path(cls.temporary.name).resolve()
        cls.font = make_font(cls.work / "test.ttf", TEXT_CHARACTERS)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def build(self, inputs, out, **options):
        """(result, printed) of one run with the test font."""
        options.setdefault("font", self.font)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            result = sheet.build(inputs, out, **options)
        return result, printed.getvalue()

    def entries(self, out):
        manifest = json.loads((out / "MANIFEST.json").read_text(encoding="utf-8"))
        return {entry["pdf"]: entry for entry in manifest["sheets"]}

    def caption_of(self, lines, image):
        """The text image that these lines must give."""
        tools = series.Tools(120)
        run = (lambda a: tools.run(*a)) if sheet.has_drawtext(tools) else None
        painter = lettering.Painter(lettering.Font(self.font), run, self.work)
        line_height = int(round(sheet.TEXT_SIZE * sheet.DOTS * sheet.LEADING))
        data, width, height = painter.block(lines, int(round(sheet.TEXT_SIZE * sheet.DOTS)),
                                            image["width"], line_height)
        self.assertEqual((width, height), (image["width"], image["height"]))
        return data

    def assert_caption(self, image, lines):
        expected = self.caption_of(lines, image)
        # drawtext may shift a grey level by rounding; another text differs in thousands.
        different = sum(abs(a - b) > 64 for a, b in zip(image["data"], expected))
        self.assertLess(different, 20, lines)


class SheetFilmTests(_FilmCase):
    CUTS = [("red", 4.0), ("blue", 3.4), ("green", 4.6), ("white", 3.0)]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cuts = cls.work / "cuts.mp4"
        colour_film(cls.cuts, cls.CUTS)
        (cls.work / "cuts.srt").write_text(
            "1\n00:00:00,000 --> 00:00:04,000\n안녕하세요\n\n"
            "2\n00:00:04,000 --> 00:00:07,000\nSecond line\n\n"
            "3\n00:00:11,900 --> 00:00:15,000\n셋째 끝\n", encoding="utf-8")

    def test_cuts_subtitles_and_layout(self):
        out = self.work / "out-cuts"
        before = (self.cuts.read_bytes(), self.cuts.stat().st_mtime_ns)
        with contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["sheet", str(self.cuts), "-o", str(out), "--font", str(self.font)])
        self.assertEqual(code, 0)
        self.assertEqual((self.cuts.read_bytes(), self.cuts.stat().st_mtime_ns), before)
        entry = self.entries(out)["cuts.pdf"]
        times = [p["time"] for p in entry["pictures"]]
        self.assertEqual(len(times), 4, times)
        for found, known in zip(times, (0.0, 4.0, 7.4, 12.0)):
            self.assertAlmostEqual(found, known, delta=0.2)
        self.assertEqual([p["subtitle"] for p in entry["pictures"]],
                         ["안녕하세요", "Second line", "", "셋째 끝"])
        pages = read_pdf(out / "cuts.pdf")
        shown = pictures(pages)
        self.assertEqual((len(pages), len(shown)), (entry["pages"], 4))
        self.assertEqual([colour_name(colour_at(i)) for i in shown],
                         ["red", "blue", "green", "white"])
        # Two columns, three rows, in reading order.
        self.assertEqual(len({round(i["x"]) for i in shown}), 2)
        self.assertLess(shown[1]["x"] - shown[0]["x"], sheet.PAGE_WIDTH)
        self.assertGreater(shown[2]["top"], shown[0]["top"])
        for image, moment, line in zip(captions(pages), times, entry["pictures"]):
            lines = [series.clock_text(moment)] + ([line["subtitle"]] if line["subtitle"] else [])
            self.assert_caption(image, lines)
        self.assertEqual(sorted(p.name for p in out.iterdir()),
                         ["MANIFEST.json", "README.md", "cuts.pdf"])
        self.assertIn("cuts.mp4", (out / "README.md").read_text(encoding="utf-8"))
        text = (out / "MANIFEST.json").read_text(encoding="utf-8")
        self.assertNotIn(json.dumps(str(self.work))[1:-1], text)
        self.assertEqual(entry["film"]["sha256"], hashlib.sha256(before[0]).hexdigest())
        self.assertEqual(entry["film"]["bytes"], len(before[0]))

    def test_built_in_renderer_without_drawtext(self):
        out = self.work / "out-builtin"
        with mock.patch.object(sheet, "has_drawtext", return_value=False):
            self.build(self.cuts, out)
            self.assert_caption(captions(read_pdf(out / "cuts.pdf"))[0],
                                ["00:00.0", "안녕하세요"])

    def test_still_film_gives_three_pictures(self):
        for seconds in (3, 25):
            with self.subTest(seconds=seconds):
                film = self.work / ("still%d.mp4" % seconds)
                colour_film(film, [("green", seconds)])
                out = self.work / ("out-still%d" % seconds)
                self.build(film, out)
                times = [p["time"] for p in self.entries(out)["still%d.pdf" % seconds]["pictures"]]
                self.assertGreaterEqual(len(times), 3)
                self.assertEqual(len(set(times)), len(times))
                self.assertTrue(all(0 <= t < seconds for t in times), times)
                self.assertEqual(len(pictures(read_pdf(out / ("still%d.pdf" % seconds)))),
                                 len(times))

    def test_late_picture_and_transport_stream_keep_their_times(self):
        late = self.work / "late.mp4"
        ffmpeg("-itsoffset", "2", "-i", self.cuts, "-f", "lavfi", "-i", "sine=d=17", "-map", "0:v",
               "-map", "1:a", "-c:v", "copy", "-c:a", "aac", late)
        stream = self.work / "stream.ts"
        colour_film(stream, self.CUTS, extra=("-g", "25"))
        for film, shift in ((late, 2.0), (stream, 0.0)):
            with self.subTest(film=film.name):
                out = self.work / ("out-" + film.stem)
                self.build(film, out, at=",".join("%g" % (shift + t) for t in (1, 5, 9, 13)))
                shown = pictures(read_pdf(out / (film.stem + ".pdf")))
                self.assertEqual([colour_name(colour_at(i)) for i in shown],
                                 ["red", "blue", "green", "white"])
                auto = self.work / ("auto-" + film.stem)
                self.build(film, auto)
                times = [p["time"] for p in self.entries(auto)[film.stem + ".pdf"]["pictures"]]
                for known in (4.0, 7.4, 12.0):
                    self.assertLessEqual(min(abs(t - shift - known) for t in times), 0.2, times)

    def test_variable_frame_rate_shows_the_frame_on_screen(self):
        # A frame every 4 s, then 30 a second for 2 s, then every 4 s again: a screen recording.
        film = self.work / "vfr.mp4"
        inputs = []
        for colour, rate, seconds in (("red", "1/4", 8), ("blue", "1/4", 8), ("green", 30, 2),
                                      ("white", "1/4", 8)):
            inputs += ["-f", "lavfi", "-i",
                       "color=%s:s=160x90:r=%s:d=%d" % (colour, rate, seconds)]
        ffmpeg(*inputs, "-filter_complex", "[0][1][2][3]concat=n=4", "-fps_mode", "passthrough",
               "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", film)

        def shown(out, **options):
            result, printed = self.build(film, out, **options)
            self.assertEqual(result["failed"], [], printed)
            times = [p["time"] for p in self.entries(out)["vfr.pdf"]["pictures"]]
            colours = [colour_name(colour_at(i)) for i in pictures(read_pdf(out / "vfr.pdf"))]
            return list(zip(times, colours)), printed

        found, printed = shown(self.work / "vfr-auto")
        self.assertNotIn("could only be decoded", printed)
        for moment, colour in ((8.0, "blue"), (16.0, "green"), (18.0, "white")):
            self.assertIn(colour, [c for t, c in found if abs(t - moment) <= 0.2], found)
        # Inside a long frame, and in the last one, which no other frame follows.
        found, _ = shown(self.work / "vfr-at", at="7,11,17,25")
        self.assertEqual(found, [(7.0, "red"), (11.0, "blue"), (17.0, "green"), (25.0, "white")])

    def test_films_whose_packets_have_no_times(self):
        # MPEG-PS leaves most times out, and this one also states less than its 8 s of picture.
        film = self.work / "program.mpg"
        colour_film(self.work / "two.mp4", [("red", 4), ("blue", 4)])
        ffmpeg("-i", self.work / "two.mp4", "-c:v", "mpeg2video", "-f", "mpeg", film)
        out = self.work / "out-program"
        result, printed = self.build(film, out, at="1,5,7.8")
        self.assertEqual(result["failed"], [], printed)
        self.assertEqual([colour_name(colour_at(i))
                          for i in pictures(read_pdf(out / "program.pdf"))],
                         ["red", "blue", "blue"])

    def test_a_linked_film_keeps_its_name_and_subtitle(self):
        store = self.work / "store"
        shelf = self.work / "shelf"
        store.mkdir()
        shelf.mkdir()
        shutil.copy(self.cuts, store / "0001.mp4")
        try:
            os.symlink(store / "0001.mp4", shelf / "talk.mp4")
        except OSError:
            self.skipTest("This system does not allow symbolic links")
        (shelf / "talk.srt").write_text("1\n00:00:00,000 --> 00:00:04,000\nSecond line\n",
                                        encoding="utf-8")
        out = self.work / "out-link"
        result, _ = self.build([shelf, store / "0001.mp4"], out, at="1")
        self.assertEqual(result["made"], ["talk.pdf"])
        self.assertEqual(self.entries(out)["talk.pdf"]["pictures"][0]["subtitle"], "Second line")

    def test_named_and_regular_times_and_the_cap(self):
        out = self.work / "out-at"
        self.build(self.cuts, out, at="12.5,1,00:05")
        entry = self.entries(out)["cuts.pdf"]
        self.assertEqual([p["time"] for p in entry["pictures"]], [1.0, 5.0, 12.5])
        out = self.work / "out-every"
        _, printed = self.build(self.cuts, out, every=2, max_pictures=5)
        times = [p["time"] for p in self.entries(out)["cuts.pdf"]["pictures"]]
        self.assertEqual((len(times), times[0], times[-1]), (5, 0.0, 14.0))
        self.assertIn("--max-pictures left 3 out", printed)
        result, printed = self.build(self.cuts, self.work / "out-past", at="99")
        self.assertEqual(len(result["failed"]), 1)
        self.assertIn("past the end", printed)

    def test_cover_boxes_are_over_the_pixels(self):
        note = self.work / "boxes.txt"
        note.write_text("1.2 0.25 0.25 0.5 0.5\n60 0 0 0.1 0.1\n", encoding="utf-8")
        out = self.work / "out-boxes"
        _, printed = self.build(self.cuts, out, at="1,5", crop_note=note)
        covered, free = pictures(read_pdf(out / "cuts.pdf"))
        data = rgb(covered)
        width, height = covered["width"], covered["height"]
        inside = [max(data[(y * width + x) * 3:(y * width + x) * 3 + 3])
                  for y in range(math.ceil(height * 0.25) + 2, int(height * 0.75) - 2)
                  for x in range(math.ceil(width * 0.25) + 2, int(width * 0.75) - 2)]
        self.assertLess(max(inside), 24)
        for point in ((0.1, 0.5), (0.9, 0.5), (0.5, 0.1), (0.5, 0.9)):
            self.assertEqual(colour_name(colour_at(covered, *point, data=data)), "red", point)
        self.assertEqual(colour_name(colour_at(free)), "blue")
        self.assertIn("--crop-note line 2", printed)

    def test_size_limit_holds_and_is_said(self):
        film = self.work / "noise.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=640x360:r=10:d=12", "-vf",
               "noise=alls=40:allf=t", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt",
               "yuv420p", film)
        full = self.work / "out-full"
        _, printed = self.build(film, full, every=1)
        size = (full / "noise.pdf").stat().st_size
        self.assertNotIn("note:", printed)
        for share, fewer in ((0.6, False), (0.12, True)):
            with self.subTest(share=share):
                limit = size * share / sheet.MEGABYTE
                out = self.work / ("out-%d" % int(share * 100))
                _, printed = self.build(film, out, every=1, max_mb=limit)
                self.assertLessEqual((out / "noise.pdf").stat().st_size, limit * sheet.MEGABYTE)
                count = len(pictures(read_pdf(out / "noise.pdf")))
                self.assertEqual(count < 12, fewer, count)
                self.assertIn("pictures left out" if fewer else "quality lowered", printed)
                self.assertEqual(count, len(self.entries(out)["noise.pdf"]["pictures"]))
        result, printed = self.build(film, self.work / "out-none", every=1, max_mb=0.001)
        self.assertIn("does not fit", result["failed"][0]["error"])
        self.assertFalse((self.work / "out-none" / "noise.pdf").exists())

    def test_text_that_cannot_be_drawn_stops_that_film(self):
        film = self.work / "odd.mp4"
        shutil.copy(self.cuts, film)
        (self.work / "odd.vtt").write_text("WEBVTT\n\n00:00.000 --> 00:16.000\n뷁\n",
                                           encoding="utf-8")
        out = self.work / "out-odd"
        result, printed = self.build(film, out)
        self.assertEqual(result["made"], [])
        self.assertIn("U+BDC1", result["failed"][0]["error"])
        self.assertIn("U+BDC1", printed)
        self.assertFalse((out / "odd.pdf").exists())

    def test_opens_in_a_second_reader(self):
        out = self.work / "out-reader"
        self.build(self.cuts, out, grid="1x2")
        pages = read_pdf(out / "cuts.pdf")
        self.assertEqual((len(pages), len(pictures(pages))), (2, 4))
        seen = second_reader(self)(out / "cuts.pdf")
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(drawn for drawn, _ in seen), seen)
        for (_, images), page in zip(seen, pages):
            if images is not None:
                self.assertEqual(images, len(page))


class SheetFolderTests(_FilmCase):
    def snapshot(self, folder):
        return {p.name: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
                for p in folder.iterdir()}

    def test_folder_run(self):
        films = self.work / "films"
        films.mkdir()
        colour_film(films / "one.mp4", [("red", 3), ("blue", 3)])
        colour_film(films / "two.mp4", [("green", 4)])
        (films / "broken.mp4").write_bytes(b"this is no film" * 100)
        (films / "empty.mp4").write_bytes(b"")
        (films / "notes.txt").write_text("not a film", encoding="utf-8")
        untouched = self.snapshot(films)
        out = self.work / "out"
        out.mkdir()
        (out / "two.pdf").write_bytes(b"someone else's file")
        result, printed = self.build(films, out, jobs=3)
        self.assertEqual(sorted(result["made"]), ["one.pdf", "two-2.pdf"])
        self.assertEqual(sorted(f["film"] for f in result["failed"]), ["broken.mp4", "empty.mp4"])
        self.assertEqual((out / "two.pdf").read_bytes(), b"someone else's file")
        self.assertEqual(self.snapshot(films), untouched)
        manifest = json.loads((out / "MANIFEST.json").read_text(encoding="utf-8"))
        self.assertEqual([f["film"] for f in manifest["failed"]], ["broken.mp4", "empty.mp4"])
        readme = (out / "README.md").read_text(encoding="utf-8")
        self.assertIn("broken.mp4", readme)
        self.assertNotIn(str(self.work), readme + json.dumps(manifest))
        for entry in manifest["sheets"]:
            self.assertEqual(hashlib.sha256((out / entry["pdf"]).read_bytes()).hexdigest(),
                             entry["sha256"])

        first = self.snapshot(out)
        again, printed = self.build(films, out)
        self.assertEqual((again["made"], sorted(again["current"])),
                         ([], ["one.pdf", "two-2.pdf"]))
        self.assertEqual(self.snapshot(out), first)

        # A changed film, subtitle or setting is made again, into its own PDF.
        colour_film(films / "one.mp4", [("white", 5)])
        self.assertEqual(self.build(films, out)[0]["made"], ["one.pdf"])
        (films / "two.srt").write_text("1\n00:00:00,000 --> 00:00:09,000\nhello\n",
                                       encoding="utf-8")
        self.assertEqual(self.build(films, out)[0]["made"], ["two-2.pdf"])
        self.assertEqual(sorted(self.build(films, out, max_pictures=2)[0]["made"]),
                         ["one.pdf", "two-2.pdf"])
        (out / "one.pdf").write_bytes(b"damaged")
        self.assertEqual(self.build(films, out, max_pictures=2)[0]["made"], ["one.pdf"])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["sheet", str(films), "-o", str(out), "--font",
                                       str(self.font)]), 1)

        # The same name in another folder gets a PDF of its own and keeps the first one.
        other = self.work / "other"
        other.mkdir()
        colour_film(other / "one.mp4", [("yellow", 3)])
        kept = (out / "one.pdf").read_bytes()
        self.assertEqual(self.build(other, out)[0]["made"], ["one-2.pdf"])
        self.assertEqual((out / "one.pdf").read_bytes(), kept)
        self.assertEqual(sorted(self.entries(out)), ["one-2.pdf", "one.pdf", "two-2.pdf"])

    def test_a_console_without_korean_does_not_fail_the_film(self):
        film = self.work / "안녕하세요.mp4"
        colour_film(film, [("red", 2)])
        raw = io.BytesIO()
        console = io.TextIOWrapper(raw, encoding="cp1252")
        with contextlib.redirect_stdout(console), contextlib.redirect_stderr(console):
            result = sheet.build(film, self.work / "out-console", font=self.font)
        console.flush()
        self.assertEqual((result["made"], result["failed"]), (["안녕하세요.pdf"], []))
        self.assertIn(b"\\uc548", raw.getvalue())

    def test_a_moved_film_keeps_its_pdf(self):
        first, second = self.work / "first", self.work / "second"
        first.mkdir()
        second.mkdir()
        colour_film(first / "a.mp4", [("red", 2)])
        out = self.work / "out-moved"
        self.build(first, out, at="1")
        shutil.copy(first / "a.mp4", second / "a.mp4")
        self.assertEqual(self.build(second, out, at="1")[0]["current"], ["a.pdf"])
        colour_film(first / "a.mp4", [("blue", 2)])  # Another film, where the first one was.
        self.assertEqual(self.build(first, out, at="1")[0]["made"], ["a-2.pdf"])
        self.assertEqual(colour_name(colour_at(pictures(read_pdf(out / "a.pdf"))[0])), "red")
        # Identical films keep their own entries, so that a second run changes nothing.
        shutil.copy(second / "a.mp4", first / "a.mp4")
        twins = self.work / "out-twins"
        self.build([first, second], twins, at="1")
        manifest = (twins / "MANIFEST.json").read_bytes()
        result, _ = self.build([first, second], twins, at="1")
        self.assertEqual((result["made"], sorted(result["current"])),
                         ([], ["a-2.pdf", "a.pdf"]))
        self.assertEqual((twins / "MANIFEST.json").read_bytes(), manifest)

    def test_output_that_holds_other_files_is_refused(self):
        film = self.work / "a.mp4"
        colour_film(film, [("red", 2)])
        for name, text in (("MANIFEST.json", '{"schema": "other/1"}'), ("README.md", "# Mine\n")):
            with self.subTest(name=name):
                out = self.work / ("taken-" + name.split(".")[0])
                out.mkdir()
                (out / name).write_text(text, encoding="utf-8")
                with self.assertRaises(sheet.SheetError):
                    self.build(film, out)
                self.assertEqual([p.name for p in out.iterdir()], [name])
        # A manifest that names a file elsewhere is not followed.
        out = self.work / "taken-outside"
        self.build(film, out)
        manifest = out / "MANIFEST.json"
        manifest.write_text(manifest.read_text(encoding="utf-8").replace('"a.pdf"', '"../a.pdf"'),
                            encoding="utf-8")
        with self.assertRaises(sheet.SheetError):
            self.build(film, out, max_pictures=2)
        self.assertFalse((self.work / "a.pdf").exists())
        with self.assertRaises(sheet.SheetError):
            self.build(film, self.work / "no" / "parent")
        with self.assertRaisesRegex(sheet.SheetError, "does not exist"):
            self.build(self.work / "absent.mp4", self.work / "out-absent")


class SheetTopicTests(_FilmCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        colour_film(cls.work / "first.mp4", [("red", 3), ("blue", 3)])
        colour_film(cls.work / "second film.mp4", [("green", 3), ("yellow", 3)])
        (cls.work / "first.srt").write_text("1\n00:00:04,000 --> 00:00:05,000\n비교\n",
                                            encoding="utf-8")

    def test_listed_moments_in_order(self):
        listing = self.work / "picks.txt"
        listing.write_text("# film time note\nsecond film 00:04 late part\nfirst.mp4 4.5 둘째 줄\n"
                           '"second film.mp4" 1\nfirst 1 opening 2\n', encoding="utf-8")
        films = [self.work / "first.mp4", self.work / "second film.mp4"]
        out = self.work / "out"
        result, _ = self.build(films, out, topic="Compare 비교", pick=listing)
        self.assertEqual(result["made"], ["Compare 비교.pdf"])
        entry = self.entries(out)["Compare 비교.pdf"]
        self.assertEqual([(p["film"], p["time"], p["note"]) for p in entry["pictures"]],
                         [("second film.mp4", 4.0, "late part"), ("first.mp4", 4.5, "둘째 줄"),
                          ("second film.mp4", 1.0, ""), ("first.mp4", 1.0, "opening 2")])
        pages = read_pdf(out / "Compare 비교.pdf")
        shown = pictures(pages)
        self.assertEqual([colour_name(colour_at(i)) for i in shown],
                         ["yellow", "blue", "green", "red"])
        self.assertEqual(len({round(i["x"]) for i in shown}), 2)
        under = captions(pages)
        self.assert_caption(under[0], ["second film.mp4", "00:04.0  late part"])
        self.assert_caption(under[1], ["first.mp4", "00:04.5  둘째 줄", "비교"])
        self.assert_caption(under[2], ["second film.mp4", "00:01.0"])
        again, _ = self.build(films, out, topic="Compare 비교", pick=listing)
        self.assertEqual((again["made"], again["current"]), ([], ["Compare 비교.pdf"]))

        # Without films on the command line a name is a path from the list's folder.
        listing.write_text("first.mp4 5\n", encoding="utf-8")
        alone = self.work / "out-alone"
        self.build([], alone, topic="a/b: c", pick=listing)
        self.assertEqual(sorted(self.entries(alone)), ["a_b_ c.pdf"])

    def test_a_bad_line_or_film_writes_nothing(self):
        listing = self.work / "bad.txt"
        (self.work / "broken.mp4").write_bytes(b"no film" * 50)
        for text in ("absent.mp4 1 note\n", "first.mp4 note\n", "first.mp4 99 note\n",
                     "broken.mp4 1\n", "# only a comment\n"):
            with self.subTest(text=text):
                listing.write_text(text, encoding="utf-8")
                out = self.work / "out-bad"
                with self.assertRaises(ValueError):
                    self.build([], out, topic="Bad", pick=listing)
                self.assertFalse((out / "Bad.pdf").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
