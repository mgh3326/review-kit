"""Prepare a set of recorder films for a reader: order, films, jumps and stills.

Standard library and FFmpeg only. ``build()`` is the importable form of ``review-kit series``.
"""
import argparse
import contextlib
import csv
from datetime import datetime, timedelta
from fractions import Fraction
import getpass
import io
import json
import math
import operator
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import uuid

import prep_video as prep

from . import __version__


SCHEMA = "review-kit-series/1"
DEFAULT_NAME_TIME = "YYYYMMDD-HHMMSS"
VIDEO_SUFFIXES = (".3gp", ".avi", ".insv", ".m2ts", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg",
                  ".mpg", ".mts", ".ts", ".webm")
NEAR_SECONDS = 2.0
TEXT_CODECS = ("ass", "mov_text", "srt", "ssa", "subrip", "text", "webvtt")
# Tags the muxer writes about itself; they say nothing about the recording.
HOUSEKEEPING_TAGS = ("compatible_brands", "duration", "encoder", "handler_name", "language",
                     "major_brand", "minor_version", "vendor_id")
# A candidate cut differs JUMP_RATIO times more than the busy end (75th percentile) of the
# second around it, and by at least JUMP_FLOOR grey levels so that noise in a still scene is out.
JUMP_RATIO = 3.0
JUMP_FLOOR = 6.0
DUPLICATE_FRAME = 0.25
JUMP_SIZE = (64, 36)
SHEET_WIDTH, SHEET_COLUMNS, SHEET_STILLS, SHEET_GAP = 1600, 3, 12, 2
CELL_WIDTH = (SHEET_WIDTH - (SHEET_COLUMNS - 1) * SHEET_GAP) // SHEET_COLUMNS
TEXT_SCALE = 3
LINE_HEIGHT = 7 * TEXT_SCALE + 5
LABEL_HEIGHT = 2 * LINE_HEIGHT + 4

# 5x7 bitmap font, five column bytes per character, lowest bit on top. Drawn here because
# FFmpeg's drawtext filter and a usable font file are not present on every system.
FONT = {char: bytes.fromhex(columns) for char, columns in (
    (" ", "0000000000"), ("!", "00005F0000"), ("#", "147F147F14"), ("&", "3649552250"),
    ("'", "0005030000"), ("(", "001C224100"), (")", "0041221C00"), ("+", "08083E0808"),
    (",", "0050300000"), ("-", "0808080808"), (".", "0060600000"), ("/", "2010080402"),
    ("0", "3E5149453E"), ("1", "00427F4000"), ("2", "4261514946"), ("3", "2141454B31"),
    ("4", "1814127F10"), ("5", "2745454539"), ("6", "3C4A494930"), ("7", "0171090503"),
    ("8", "3649494936"), ("9", "064949291E"), (":", "0036360000"), ("=", "1414141414"),
    ("?", "0201510906"), ("@", "324979413E"), ("A", "7E1111117E"), ("B", "7F49494936"),
    ("C", "3E41414122"), ("D", "7F4141221C"), ("E", "7F49494941"), ("F", "7F09090901"),
    ("G", "3E4149497A"), ("H", "7F0808087F"), ("I", "00417F4100"), ("J", "2040413F01"),
    ("K", "7F08142241"), ("L", "7F40404040"), ("M", "7F020C027F"), ("N", "7F0408107F"),
    ("O", "3E4141413E"), ("P", "7F09090906"), ("Q", "3E4151215E"), ("R", "7F09192946"),
    ("S", "4649494931"), ("T", "01017F0101"), ("U", "3F4040403F"), ("V", "1F2040201F"),
    ("W", "3F4038403F"), ("X", "6314081463"), ("Y", "0708700807"), ("Z", "6151494543"),
    ("[", "007F414100"), ("]", "0041417F00"), ("_", "4040404040"))}


class SeriesError(ValueError):
    pass


# -- Options ---------------------------------------------------------------

def name_time_expression(pattern):
    """Compile YYYY/YY, MM, DD, HH, MM, SS tokens; MM after HH means minutes."""
    expression, fields = "", []
    for index, part in enumerate(re.split(r"(YYYY|YY|MM|DD|HH|SS)", pattern)):
        if index % 2 == 0:
            expression += re.escape(part)
            continue
        if part == "MM":
            field = "minute" if "hour" in fields else "month"
        else:
            field = {"YYYY": "year", "YY": "year", "DD": "day", "HH": "hour", "SS": "second"}[part]
        if field in fields:
            raise SeriesError("--name-time names the %s twice: %s" % (field, pattern))
        fields.append(field)
        expression += r"(?P<%s>\d{%d})" % (field, len(part))
    if not {"year", "month", "day", "hour", "minute"} <= set(fields):
        raise SeriesError("--name-time needs year, month, day, hour and minute (for example %s)" %
                          DEFAULT_NAME_TIME)
    return re.compile("(?=%s)" % expression)


def time_from_name(stem, expression):
    for match in expression.finditer(stem):
        values = {key: int(value) for key, value in match.groupdict().items()}
        if len(match.group("year")) == 2:
            values["year"] += 2000
        try:
            return datetime(**values)
        except ValueError:
            continue
    return None


def parse_creation_time(text):
    """An ISO 8601 creation_time as naive UTC, or None when unset or unreadable."""
    match = re.match(r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)(\.\d+)?\s*(Z|[+-]\d\d:?\d\d)?$",
                     str(text).strip())
    if not match:
        return None
    day, clock, fraction, zone = match.groups()
    try:
        value = datetime.strptime(day + " " + clock, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    value += timedelta(seconds=float(fraction or 0))
    if zone and zone != "Z":
        offset = timedelta(hours=int(zone[1:3]), minutes=int(zone[-2:]))
        value -= offset if zone[0] == "+" else -offset
    # Cameras with an unset clock write the 1904 or 1970 epoch.
    return value if value.year > 1970 else None


def parse_cover(text):
    try:
        box = tuple(float(part) for part in str(text).split(","))
    except ValueError:
        box = ()
    if (len(box) != 4 or not all(math.isfinite(v) for v in box) or box[0] < 0 or box[1] < 0
            or box[2] <= 0 or box[3] <= 0 or box[0] + box[2] > 1 + 1e-9 or box[1] + box[3] > 1 + 1e-9):
        raise SeriesError("--cover needs x,y,w,h as fractions inside the picture, got: %s" % text)
    return box


def parse_still(text):
    name, separator, seconds = str(text).rpartition("@")
    try:
        value = float(seconds)
    except ValueError:
        value = -1.0
    if not separator or not name or not math.isfinite(value) or value < 0:
        raise SeriesError("--still needs FILE@SECONDS, got: %s" % text)
    return name, value


def add_arguments(parser):
    parser.add_argument("inputs", nargs="+", metavar="file-or-folder",
                        help="films, or folders whose films are taken (not recursive)")
    parser.add_argument("-o", "--output", required=True, help="new folder for the result")
    parser.add_argument("--name-time", default=DEFAULT_NAME_TIME,
                        help="start time in file names (default %s); else creation_time" %
                             DEFAULT_NAME_TIME)
    parser.add_argument("--join", action="store_true", help="one film per group of NEAR files")
    parser.add_argument("--max-mb", type=prep.finite_positive, default=95.0,
                        help="strict decimal MB cap per MP4 (default 95)")
    parser.add_argument("--height", type=prep.positive_int, default=1080,
                        help="maximum height; no upscaling (default 1080)")
    parser.add_argument("--fps", type=prep.positive_int, default=30,
                        help="maximum frame rate (default 30)")
    parser.add_argument("--vkbps", type=prep.positive_int, default=5000,
                        help="initial video kb/s (default 5000)")
    parser.add_argument("--drop-audio", action="store_true", help="remove sound (kept by default)")
    parser.add_argument("--strip-metadata", action="store_true",
                        help="remove container tags and position tracks (kept by default)")
    parser.add_argument("--cover", action="append", default=[], metavar="x,y,w,h",
                        help="burn a solid box in; fractions of the picture; repeatable")
    parser.add_argument("--every", type=prep.finite_positive, default=2.0,
                        help="seconds between stills on the sheets (default 2)")
    parser.add_argument("--still", action="append", default=[], metavar="FILE@SECONDS",
                        help="one full-size frame; repeatable")
    parser.add_argument("--timeout", type=prep.finite_positive, default=600.0,
                        help="seconds per FFmpeg run (default 600)")


# -- FFmpeg ----------------------------------------------------------------

def _run_bytes(command, timeout, data=None):
    try:
        result = subprocess.run(command, input=data, capture_output=True, timeout=timeout,
                                **({} if data is not None else {"stdin": subprocess.DEVNULL}))
    except subprocess.TimeoutExpired:
        raise SeriesError("Command timed out after %ss: %s" % (timeout, command[0]))
    except OSError as exc:
        raise SeriesError("Cannot run %s: %s" % (command[0], exc))
    if result.returncode:
        raise SeriesError("Command failed (%s): %s\n%s" % (
            result.returncode, command[0], result.stderr.decode("utf-8", "replace")[-4000:]))
    return result.stdout


class Tools:
    def __init__(self, timeout):
        self.timeout = timeout
        self.ffmpeg, self.ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
        if not self.ffmpeg or not self.ffprobe:
            raise SeriesError("ffmpeg and ffprobe must both be installed and on PATH")
        first = prep.run([self.ffmpeg, "-version"], timeout).splitlines()[0]
        self.version = first.split(" Copyright")[0]
        self.formats = prep.pixel_formats(self.ffprobe, timeout)

    def run(self, *options):
        return _run_bytes([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
                          + [str(o) for o in options], self.timeout)

    def frames(self, size, *options):
        """Raw frames of size bytes from FFmpeg's output, one at a time: long films stay out of memory."""
        command = ([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
                   + [str(o) for o in options])
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=errors)
            expired = threading.Event()
            timer = threading.Timer(self.timeout, lambda: (expired.set(), process.kill()))
            timer.start()
            try:
                while True:
                    block = process.stdout.read(size)
                    if len(block) < size:
                        break
                    yield block
                process.wait()
            finally:
                timer.cancel()
                if process.poll() is None:
                    process.kill()
                process.stdout.close()
                process.wait()
            if expired.is_set():
                raise SeriesError("Command timed out after %ss: %s" % (self.timeout, command[0]))
            if process.returncode:
                errors.seek(0)
                raise SeriesError("Command failed (%s): %s\n%s" % (
                    process.returncode, command[0], errors.read().decode("utf-8", "replace")[-4000:]))

    def picture(self, path):
        """(width, height, frame count) of a film this command encoded."""
        stream = prep.probe(path, self.ffprobe, self.timeout)["streams"][0]
        return int(stream["width"]), int(stream["height"]), int(stream["nb_frames"])


# -- Sources ---------------------------------------------------------------

def collect(inputs):
    """Expand folders to their films. The same file given twice is one file."""
    paths, seen = [], set()
    for item in inputs:
        path = Path(item).expanduser()
        if path.is_dir():
            found = [p for p in path.iterdir() if p.is_file() and not p.name.startswith(".")]
            films = sorted(p for p in found if p.suffix.lower() in VIDEO_SUFFIXES)
            if not films:
                raise SeriesError("No video files in folder: %s" % item)
            if len(films) != len(found):
                print("note: %d non-video file(s) skipped in %s" % (len(found) - len(films), item),
                      file=sys.stderr)
        elif path.is_file():
            films = [path]
        else:
            raise SeriesError("Input does not exist: %s" % item)
        for film in films:
            resolved = film.resolve()
            if resolved not in seen:
                seen.add(resolved)
                paths.append(resolved)
    if not paths:
        raise SeriesError("Give at least one film or folder")
    return paths


def _probe(tools, path):
    try:
        return prep.probe(path, tools.ffprobe, tools.timeout)
    except prep.PrepError as exc:
        raise SeriesError("Cannot read %s: %s" % (path.name, exc))


def _creation_time(metadata):
    for section in [metadata.get("format", {})] + metadata.get("streams", []):
        for key, value in section.get("tags", {}).items():
            if key.lower() == "creation_time" and parse_creation_time(value):
                return parse_creation_time(value)
    return None


def _describe(tools, source, metadata):
    """Add what encoding and mapping need; refuse what prep_video would refuse."""
    name, path = source["name"], source["path"]
    streams = metadata.get("streams", [])
    videos = [s for s in streams if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")]
    if not videos:
        raise SeriesError("No playable video stream: %s" % name)
    if videos[0] is not next(s for s in streams if s.get("codec_type") == "video"):
        raise SeriesError("Leading cover-art video is unsupported: %s" % name)
    video = videos[0]
    try:
        plan = prep.color_plan(video, prep.first_frame(path, tools.ffprobe, tools.timeout),
                               tools.formats)
    except prep.PrepError as exc:
        raise SeriesError("%s: %s" % (name, exc))
    video_start = prep.finite_number(video.get("start_time"))
    format_start = prep.finite_number(metadata.get("format", {}).get("start_time"))
    if (video_start is not None and format_start is not None
            and abs(video_start - format_start) > 1 / 30 + 0.02):
        raise SeriesError("Video and container playback origins differ in %s" % name)
    duration = (prep.positive_number(video.get("duration"))
                or prep.positive_number(metadata.get("format", {}).get("duration")))
    if not duration:
        raise SeriesError("No finite positive duration: %s" % name)
    rate = 0
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            rate = rate or Fraction(video.get(key, "0"))
        except (ValueError, ZeroDivisionError):
            pass
    source.update(duration=duration, rate=float(rate), in_range=plan["in_range"],
                  area=int(video.get("width", 0)) * int(video.get("height", 0)),
                  color=tuple(prep.specified(video.get(k)) for k in
                              ("color_space", "color_transfer", "color_primaries")),
                  audio=any(s.get("codec_type") == "audio" for s in streams))


def load_sources(tools, paths, expression):
    """One source per distinct content, in time order, with stable ids."""
    by_content = {}
    for path in sorted(paths, key=lambda p: (p.name, str(p))):
        if not path.stat().st_size:
            raise SeriesError("Input is empty: %s" % path.name)
        identity = prep.identity(path)
        by_content.setdefault(prep.sha256(path), []).append((path, identity))
    sources = []
    for digest, copies in by_content.items():
        named = sorted((time_from_name(path.stem, expression), path.name, index)
                       for index, (path, _) in enumerate(copies)
                       if time_from_name(path.stem, expression))
        path, identity = copies[named[0][2] if named else 0]
        metadata = _probe(tools, path)
        start, basis = (named[0][0], "file name") if named else (_creation_time(metadata),
                                                                 "creation_time (UTC)")
        if start is None:
            raise SeriesError("No start time in the name or the film: %s (see --name-time)" % path.name)
        others = [p.name for p, _ in copies if p != path]
        source = {"name": path.name, "path": path, "paths": [p for p, _ in copies], "sha256": digest,
                  "identity": identity, "bytes": identity[2], "duplicates": others,
                  "start": start, "basis": basis, "metadata": metadata}
        _describe(tools, source, metadata)
        sources.append(source)
    sources.sort(key=lambda s: (s["start"], s["name"], s["sha256"]))
    width = max(2, len(str(len(sources))))
    for number, source in enumerate(sources, 1):
        source["id"] = "s%0*d" % (width, number)
    return sources


# -- Tags and position tracks ----------------------------------------------

def private_matcher(*, min_length=3):
    """Return a test for text that names a local path, this account or this machine."""
    patterns = [prep.ABSOLUTE_PATH.pattern, r"^\s*/[^\s/]+/"]
    home = str(Path.home())
    if len(home) > 3:
        patterns.append(re.escape(home))
    words = []
    with contextlib.suppress(Exception):
        words.append(getpass.getuser())
    host = socket.gethostname()
    words += [host, host.split(".")[0]]
    patterns += [r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(word)
                 for word in words if len(word) >= min_length]
    expression = re.compile("|".join(patterns), re.IGNORECASE)
    return lambda text: bool(expression.search(text))


def parse_srt(text):
    """(start seconds, end seconds, text) for each cue of FFmpeg's SRT output."""
    cues = []
    stamp = r"(\d+):(\d\d):(\d\d)[,.](\d{3})"
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").lstrip("\ufeff")):
        lines = block.strip().split("\n")
        for index, line in enumerate(lines):
            match = re.match(stamp + r"\s*-->\s*" + stamp, line.strip())
            if match:
                numbers = [int(n) for n in match.groups()]
                times = [h * 3600 + m * 60 + s + ms / 1000 for h, m, s, ms in
                         (numbers[:4], numbers[4:])]
                value = " ".join(part.strip() for part in lines[index + 1:])
                value = re.sub(r"<[^>]*>|\{\\[^}]*\}", "", value).strip()
                if value:
                    cues.append((times[0], times[1], value))
                break
    return cues


def read_tags(tools, source, is_private):
    """Container tags to keep on the films, plus every value for the table by time."""
    keep, values, notes, omitted = {}, [], [], 0
    metadata = source["metadata"]
    sections = [("container", metadata.get("format", {}))]
    sections += [("stream %d" % s.get("index", n), s) for n, s in enumerate(metadata.get("streams", []))]
    for origin, section in sections:
        for key, value in section.get("tags", {}).items():
            value = str(value)
            if key.lower() in HOUSEKEEPING_TAGS or (origin != "container" and keep.get(key) == value):
                continue
            if is_private(key) or is_private(value):
                omitted += 1
                continue
            if origin == "container":
                keep[key] = value
            values.append({"seconds": 0.0, "origin": origin + " tag", "key": key, "value": value})
    for stream in metadata.get("streams", []):
        kind, codec = stream.get("codec_type"), stream.get("codec_name")
        if kind == "subtitle" and codec in TEXT_CODECS:
            try:
                text = prep.run([tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-i",
                                 str(source["path"]), "-map", "0:%d" % stream["index"], "-f", "srt",
                                 "pipe:1"], tools.timeout)
            except prep.PrepError as exc:
                raise SeriesError("Cannot read the text track of %s: %s" % (source["name"], exc))
            for start, _, value in parse_srt(text):
                if is_private(value):
                    omitted += 1
                    continue
                values.append({"seconds": start, "origin": "text track %d" % stream["index"],
                               "key": "text", "value": value})
        elif kind in ("subtitle", "data") and stream.get("codec_tag_string") != "tmcd":
            notes.append("%s has a %s track (%s) that this tool cannot decode; its values are only "
                         "in the original file." %
                         (source["id"], kind, codec or stream.get("codec_tag_string") or "unknown"))
    source.update(keep_tags=keep, values=values, track_notes=notes, omitted=omitted)


# -- Order -----------------------------------------------------------------

def border_table(sources):
    """Borders between neighbours in time order, and groups joined by NEAR borders."""
    borders, groups = [], [[sources[0]]]
    for previous, following in zip(sources, sources[1:]):
        end = previous["start"] + timedelta(seconds=previous["duration"])
        gap = (following["start"] - end).total_seconds()
        relation = ("NEAR" if abs(gap) <= NEAR_SECONDS + 1e-6 else "GAP" if gap > 0 else "OVERLAP")
        previous_group = len(groups)
        if relation == "NEAR":
            groups[-1].append(following)
        else:
            groups.append([following])
        borders.append({"previous_id": previous["id"], "previous_file": previous["name"],
                        "next_id": following["id"], "next_file": following["name"],
                        "previous_end": stamp(end), "next_start": stamp(following["start"]),
                        "gap_seconds": round(gap, 3), "relation": relation,
                        "previous_group": previous_group, "next_group": len(groups)})
    return borders, groups


def stamp(value):
    return value.isoformat(timespec="milliseconds" if value.microsecond else "seconds")


# -- Films -----------------------------------------------------------------

def cover_filters(boxes):
    """Solid boxes in even pixels, rounded outwards so nothing at an edge shows."""
    return ["drawbox=x='floor(iw*%r/2)*2':y='floor(ih*%r/2)*2':"
            "w='ceil(iw*%r/2)*2-floor(iw*%r/2)*2':h='ceil(ih*%r/2)*2-floor(ih*%r/2)*2':"
            "color=black:t=fill" % (x, y, x + w, x, y + h, y) for x, y, w, h in boxes]


def render_piece(tools, source, work, number, fps, size, height, covers, audio):
    """One source as a near-lossless piece: capped, covered, constant rate, no tags."""
    filters = [prep.scale_filter(height, source["in_range"]), "setparams=range=tv"]
    filters += cover_filters(covers)
    if size:
        filters += ["scale=%d:%d:force_original_aspect_ratio=decrease:force_divisible_by=2" % size,
                    "pad=%d:%d:(ow-iw)/2:(oh-ih)/2" % size, "setsar=1"]
    filters += ["fps=fps=%d" % fps, "format=yuv420p", "setparams=range=tv"]
    video = work / ("video_%04d.mov" % number)
    tools.run("-i", source["path"], "-map", "0:v:0", "-vf", ",".join(filters), "-an",
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-bf", "0", "-a53cc", "0",
              "-pix_fmt", "yuv420p", "-color_range", "tv", "-map_metadata", "-1",
              "-map_chapters", "-1", "-sn", "-dn", video)
    width, out_height, frames = tools.picture(video)
    piece = {"source": source, "path": video, "frames": frames, "size": (width, out_height)}
    if audio:
        # PCM of exactly the picture's length, so joined pieces cannot drift apart.
        sound = (["-i", source["path"]] if source["audio"] else
                 ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"])
        fill = ["-af", "aresample=async=1:first_pts=0,apad"] if source["audio"] else []
        joined = work / ("piece_%04d.mov" % number)
        tools.run("-i", video, *sound, "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", *fill,
                  "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", "-t", "%.6f" % (frames / fps),
                  "-map_metadata", "-1", joined)
        video.unlink()
        piece["path"] = joined
    return piece


def locate(pieces, seconds):
    """The piece that shows this film time."""
    found = pieces[0]
    for piece in pieces:
        if piece["offset"] <= seconds + 1e-6:
            found = piece
    return found


def split_film(tools, film, work, options, fps, height, part_tags):
    """Run the existing splitter and return its segment records."""
    out = work / "split"
    args = prep.parser().parse_args([str(film), "-o", str(out)])
    args.max_mb, args.vkbps, args.height = options["max_mb"], options["vkbps"], height
    args.max_seconds, args.timeout = 1e9, tools.timeout
    try:
        # The splitter reports on its own temporary input; none of that concerns the user.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            prep.process(args, fps=fps, part_tags=part_tags)
    except prep.PrepError as exc:
        raise SeriesError("Splitting failed: %s" % str(exc).split("\nPartial results")[0])
    return out, json.loads((out / "manifest.json").read_text(encoding="utf-8"))["segments"]


# -- Jumps -----------------------------------------------------------------

def frame_differences(tools, path):
    """Mean grey-level change of every frame from the one before, on a small copy."""
    size = JUMP_SIZE[0] * JUMP_SIZE[1]
    differences, before = [], None
    for after in tools.frames(size, "-i", path, "-map", "0:v:0", "-vf",
                              "scale=%d:%d:flags=area,format=gray" % JUMP_SIZE,
                              "-f", "rawvideo", "pipe:1"):
        differences.append(0.0 if before is None else
                           sum(map(abs, map(operator.sub, after, before))) / size)
        before = after
    return differences


def find_jumps(differences, fps):
    """(frame, score, change) where a frame differs far more than its neighbours do."""
    window = max(4, fps)
    jumps = []
    for index in range(1, len(differences)):
        change = differences[index]
        if change < JUMP_FLOOR:
            continue
        near = sorted(value for other, value in
                      enumerate(differences[max(1, index - window):index + window + 1],
                                max(1, index - window))
                      if other != index and value >= DUPLICATE_FRAME)
        usual = near[int(0.75 * (len(near) - 1))] if near else 0.0
        score = change / max(usual, 1.0)
        if score >= JUMP_RATIO:
            jumps.append((index, round(score, 2), round(change, 2)))
    return jumps


# -- Stills ----------------------------------------------------------------

class Canvas:
    def __init__(self, width, height, grey=32):
        self.width, self.height = width, height
        self.data = bytearray([grey]) * (width * height * 3)

    def paste(self, x, y, width, height, rgb):
        for row in range(height):
            start = ((y + row) * self.width + x) * 3
            self.data[start:start + width * 3] = rgb[row * width * 3:(row + 1) * width * 3]

    def text(self, x, y, text, scale=TEXT_SCALE):
        dot = bytes([255]) * (scale * 3)
        for char in text.upper():
            for column, bits in enumerate(FONT.get(char, FONT["?"])):
                for row in range(7):
                    if bits >> row & 1:
                        for line in range(scale):
                            start = ((y + row * scale + line) * self.width + x + column * scale) * 3
                            self.data[start:start + len(dot)] = dot
            x += 6 * scale

    def save(self, tools, path):
        _run_bytes([tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo",
                    "-pix_fmt", "rgb24", "-s", "%dx%d" % (self.width, self.height), "-i", "pipe:0",
                    "-frames:v", "1", "-pix_fmt", "yuvj420p", "-q:v", "3", "-map_metadata", "-1",
                    "-update", "1", str(path)], tools.timeout, bytes(self.data))


def short_name(stem, room):
    if len(stem) <= room:
        return stem
    head = (room - 2) // 2
    return stem[:head] + ".." + stem[-(room - 2 - head):]


def clock_text(seconds):
    tenths = int(round(seconds * 10))
    return "%02d:%02d.%d" % (tenths // 600, tenths // 10 % 60, tenths % 10)


def sheet_cells(tools, piece, fps, every):
    """Labelled stills of one piece, one at a time: (two label lines, width, height, RGB bytes)."""
    source = piece["source"]
    width, height = piece["size"]
    cell_height = max(2, int(round(CELL_WIDTH * height / width / 2)) * 2)
    step = float(every * fps)
    wanted = [n for n in range(piece["frames"])
              if math.floor((n + 0.5) / step) > math.floor((n - 0.5) / step)]
    stills = tools.frames(
        CELL_WIDTH * cell_height * 3, "-i", piece["path"], "-map", "0:v:0", "-vf",
        "select='gt(floor((n+0.5)/%r),floor((n-0.5)/%r))',setpts=N/(FRAME_RATE*TB),"
        "scale=%d:%d,format=rgb24" % (step, step, CELL_WIDTH, cell_height),
        # FFmpeg would otherwise repeat the last still up to the end of the input.
        "-frames:v", len(wanted), "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1")
    room = (CELL_WIDTH - 16) // (6 * TEXT_SCALE) - len(source["id"]) - 1
    count = 0
    for rgb in stills:
        seconds = wanted[count] / fps
        clock = source["start"] + timedelta(seconds=seconds)
        label = ("%s %s" % (source["id"], short_name(Path(source["name"]).stem, room)),
                 "+%s  %s" % (clock_text(seconds), clock.strftime("%Y-%m-%d %H:%M:%S")))
        yield label, CELL_WIDTH, cell_height, rgb
        count += 1
    if count != len(wanted):
        raise SeriesError("Expected %d stills from %s, decoded %d" %
                          (len(wanted), source["name"], count))


def save_sheet(tools, cells, path):
    rows = [cells[i:i + SHEET_COLUMNS] for i in range(0, len(cells), SHEET_COLUMNS)]
    heights = [max(cell[2] for cell in row) + LABEL_HEIGHT for row in rows]
    canvas = Canvas(SHEET_WIDTH, sum(heights) + SHEET_GAP * (len(rows) - 1))
    top = 0
    for row, row_height in zip(rows, heights):
        for column, (label, width, height, rgb) in enumerate(row):
            left = column * (CELL_WIDTH + SHEET_GAP)
            for line, text in enumerate(label):
                canvas.text(left + 8, top + 4 + line * LINE_HEIGHT, text)
            canvas.paste(left, top + LABEL_HEIGHT, width, height, rgb)
        top += row_height + SHEET_GAP
    canvas.save(tools, path)


def save_sheets(tools, cells, folder, film):
    """Write the film's sheets as the stills arrive and return their relative names."""
    names, page = [], []

    def flush():
        name = "%s_%03d.jpg" % (film, len(names) + 1)
        save_sheet(tools, page, folder / name)
        names.append("sheets/" + name)
        page.clear()

    for cell in cells:
        page.append(cell)
        if len(page) == SHEET_STILLS:
            flush()
    if page:
        flush()
    return names


def match_stills(sources, requests):
    matched = []
    for name, seconds in requests:
        target = Path(name).expanduser()
        found = []
        if target.is_file():
            found = [s for s in sources if target.resolve() in s["paths"]]
        if not found:
            found = [s for s in sources if name in [p.name for p in s["paths"]]]
        if not found:
            raise SeriesError("--still names no input film: %s" % name)
        if len(found) > 1:
            raise SeriesError("--still %s matches several films; give its path" % name)
        if seconds >= found[0]["duration"]:
            raise SeriesError("--still %s@%g is past the end (%.3f s)" %
                              (name, seconds, found[0]["duration"]))
        matched.append((found[0], seconds))
    return matched


def save_still(tools, source, seconds, covers, folder):
    """One frame at the source's own size, with the same boxes as the films."""
    name = "still_%s_%010.3f.jpg" % (source["id"], seconds)
    ranges = ":in_range=%s" % source["in_range"] if source["in_range"] else ""
    filters = ["scale=w='max(2,trunc(iw*sar/2)*2)':h='max(2,trunc(ih/2)*2)'%s:out_range=limited" %
               ranges, "setsar=1", "format=yuv420p", "setparams=range=tv"]
    filters += cover_filters(covers) + ["format=rgb24"]
    tools.run("-ss", "%.6f" % seconds, "-i", source["path"], "-map", "0:v:0", "-frames:v", "1",
              "-vf", ",".join(filters), "-pix_fmt", "yuvj420p", "-q:v", "2", "-map_metadata", "-1",
              "-update", "1", folder / name)
    if not (folder / name).is_file() or not (folder / name).stat().st_size:
        raise SeriesError("No frame at %s@%g" % (source["name"], seconds))
    return "stills/" + name


# -- Written files ---------------------------------------------------------

def write_text(path, value):
    with path.open("w", encoding="utf-8", errors="replace", newline="") as stream:
        stream.write(value)


def write_csv(path, fields, rows):
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    write_text(path, "\ufeff" + buffer.getvalue())


def write_json(path, value):
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def _cell(value):
    return str(value).replace("|", "\\|").replace("\n", " ")


def _table(head, rows):
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    return lines + ["| " + " | ".join(_cell(v) for v in row) + " |" for row in rows]


def reader_readme(sources, borders, groups, films, jumps, stills, tag_rows, options):
    lines = ["# Reading this folder", "",
             "%d recorder film(s), %s to %s, in time order." %
             (len(sources), stamp(sources[0]["start"]),
              stamp(max(s["start"] + timedelta(seconds=s["duration"]) for s in sources))),
             "", "- `films/`: MP4 films to watch. `map.csv` gives, for every second of every film, the "
             "source file and second.",
             "- `sheets/`: stills every %g s of each source file, labelled with its id, name, time "
             "into the file and clock time." % options["every"]]
    if stills:
        lines.append("- `stills/`: single full-size frames: %s." % ", ".join(
            "`%s`" % name for name in stills))
    lines += ["- `borders.csv`, `borders.json`: how each file follows the one before.",
              "- `jumps.csv`: places where the picture may jump.",
              "- `MANIFEST.json`: sha256 and size of the outputs, sha256 of the sources, settings.",
              "", "## Source files", ""]
    lines += _table(("id", "file", "start", "seconds", "start taken from", "same content as"),
                    [(s["id"], s["name"], stamp(s["start"]), "%.3f" % s["duration"], s["basis"],
                      ", ".join(s["duplicates"])) for s in sources])
    if len({s["basis"] for s in sources}) > 1:
        lines += ["", "**Warning:** some starts come from file names (the recorder's clock) and some "
                  "from creation_time (UTC). The two may differ by a time zone, so check the order "
                  "and the gaps."]
    lines += ["", "## Borders", "",
              "NEAR (within %g s) is a likely join, not a proven one: it rests on the clock only. "
              "GAP is time with no film. OVERLAP is two files covering the same time (for example "
              "two cameras; give one camera's files at a time)." % NEAR_SECONDS, ""]
    if borders:
        lines += _table(("previous", "next", "previous end", "next start", "gap s", "relation"),
                        [(b["previous_id"], b["next_id"], b["previous_end"], b["next_start"],
                          b["gap_seconds"], b["relation"]) for b in borders])
    else:
        lines.append("There is one source file, so there are no borders.")
    lines += ["", "Groups of NEAR files: " + "; ".join(
        " + ".join(s["id"] for s in group) for group in groups) + ".", "", "## Films", ""]
    lines += _table(("film", "seconds", "source files"),
                    [("`%s`" % part["file"], "%.3f" % part["duration_seconds"],
                      ", ".join(span["source_id"] for span in part["spans"]))
                     for film in films for part in film["parts"]])
    lines += ["", "## Jumps (candidates)", "",
              "A frame that differs from the one before far more than its neighbours do. These are "
              "candidates for a cut or lost time, not findings: a sudden light change or a jolt can "
              "be listed, and a cut between two alike pictures can be missed. Joins between source "
              "files are not listed here (see Borders).", ""]
    if jumps:
        lines += _table(("film", "second", "source", "source second", "score"),
                        [("`%s`" % j["output"], j["output_second"], j["source_id"],
                          j["source_second"], j["score"]) for j in jumps[:50]])
        if len(jumps) > 50:
            lines += ["", "%d more in `jumps.csv`." % (len(jumps) - 50)]
    else:
        lines.append("None found.")
    lines += ["", "## Sound, tags, position and printed text", ""]
    if options["drop_audio"]:
        lines.append("- Sound was removed.")
    elif any(s["audio"] for s in sources):
        lines.append("- Sound is kept (the first sound track of each file). Listen: it may say "
                     "things the picture does not show.")
    else:
        lines.append("- The source files have no sound.")
    if options["strip_metadata"]:
        lines.append("- Container tags and position or text tracks were removed. Times taken from "
                     "file names or creation_time are still shown.")
    elif tag_rows:
        lines.append("- The films carry tags or a text track: the values are in `tags.csv` by time. "
                     "Each MP4 carries the container tags of the source file it starts in; text "
                     "tracks are in the table only.")
        if any("location" in row["key"].lower() for row in tag_rows):
            lines.append("- **There is a position tag.** See the `location` rows of `tags.csv`.")
        if any(row["key"] == "text" for row in tag_rows):
            lines.append("- There is a text track, which may hold position or speed: see the `text` "
                         "rows of `tags.csv`.")
    else:
        lines.append("- No tags or text tracks were found in the source files.")
    if not options["strip_metadata"]:
        lines += ["- " + note for s in sources for note in s["track_notes"]]
        omitted = sum(s["omitted"] for s in sources)
        if omitted:
            lines.append("- %d value(s) were left out because they named a local path, account or "
                         "machine." % omitted)
    if options["cover"]:
        lines.append("- Solid boxes are burnt into the picture at (x, y, w, h as fractions): %s. "
                     "They cover the picture only, not sound or tags." %
                     "; ".join(",".join("%g" % v for v in box) for box in options["cover"]))
    else:
        lines.append("- Text printed on the picture (time, speed, position) is kept.")
    lines.append("- Faces and number plates are not searched for or covered.")
    return "\n".join(lines) + "\n"


# -- Build -----------------------------------------------------------------

def _make_film(tools, group, number, staging, options):
    """Encode one film and return its record, jumps and sheet names."""
    film = "film_%03d" % number
    work = staging / ".work" / film
    work.mkdir(parents=True)
    rates = [s["rate"] for s in group if s["rate"] > 0]
    fps = max(1, min(options["fps"], int(round(max(rates))) if rates else options["fps"]))
    if len({s["color"] for s in group}) > 1:
        raise SeriesError("Cannot join files with different colour tags: %s" %
                          ", ".join(s["name"] for s in group))
    audio = not options["drop_audio"] and any(s["audio"] for s in group)
    # The largest picture sets the size of a joined film; it is rendered first for that.
    largest = max(range(len(group)), key=lambda i: group[i]["area"])
    rendered, size = {}, None
    for index in [largest] + [i for i in range(len(group)) if i != largest]:
        rendered[index] = render_piece(tools, group[index], work, index, fps, size,
                                       options["height"], options["cover"], audio)
        size = size or rendered[index]["size"]
    pieces = [rendered[index] for index in range(len(group))]
    offset = 0
    for piece in pieces:
        piece["offset"] = offset / fps
        offset += piece["frames"]
    whole = pieces[0]["path"]
    if len(pieces) > 1:
        listing = work / "pieces.txt"
        write_text(listing, "".join("file '%s'\n" % p["path"].name for p in pieces))
        whole = work / "whole.mov"
        tools.run("-f", "concat", "-safe", "0", "-i", listing, "-map", "0", "-c", "copy", whole)
    total = offset / fps

    def part_tags(start):
        return None if options["strip_metadata"] else locate(pieces, start)["source"]["keep_tags"]

    split, segments = split_film(tools, whole, work, options, fps, size[1], part_tags)
    parts = []
    for index, segment in enumerate(segments):
        name = film + (".mp4" if len(segments) == 1 else "_part_%03d.mp4" % index)
        os.replace(str(split / segment["file"]), str(staging / "films" / name))
        start = segment["original_start_seconds"]
        end = total if index == len(segments) - 1 else segment["original_end_seconds"]
        spans = []
        for piece in pieces:
            low = max(start, piece["offset"])
            high = min(end, piece["offset"] + piece["frames"] / fps)
            if high - low > 1e-6:
                spans.append({"source_id": piece["source"]["id"],
                              "output_start_seconds": round(low - start, 6),
                              "output_end_seconds": round(high - start, 6),
                              "source_start_seconds": round(low - piece["offset"], 6)})
        parts.append({"file": "films/" + name, "film_start_seconds": start,
                      "duration_seconds": segment["planned_duration_seconds"], "spans": spans})

    jumps = []
    for piece in pieces:
        source = piece["source"]
        for frame, score, change in find_jumps(frame_differences(tools, piece["path"]), fps):
            moment = piece["offset"] + frame / fps
            part = [p for p in parts if p["film_start_seconds"] <= moment + 1e-6][-1]
            jumps.append({"output": part["file"],
                          "output_second": round(moment - part["film_start_seconds"], 3),
                          "source_id": source["id"], "source_file": source["name"],
                          "source_second": round(frame / fps, 3),
                          "clock_time": stamp(source["start"] + timedelta(seconds=round(frame / fps, 3))),
                          "score": score, "change": change})
    cells = (cell for piece in pieces for cell in sheet_cells(tools, piece, fps, options["every"]))
    sheets = save_sheets(tools, cells, staging / "sheets", film)
    shutil.rmtree(work)
    record = {"film": film, "fps": fps, "sheets": sheets, "parts": parts}
    return record, jumps


def map_rows(films, by_id):
    """One row for every second of every output film."""
    rows = []
    for film in films:
        for part in film["parts"]:
            second = 0
            while second < part["duration_seconds"] - 1e-6:
                span = [s for s in part["spans"] if s["output_start_seconds"] <= second + 1e-6][-1]
                source = by_id[span["source_id"]]
                inside = span["source_start_seconds"] + second - span["output_start_seconds"]
                inside = round(max(0.0, inside), 3)
                rows.append({"output": part["file"], "output_second": second,
                             "source_id": source["id"], "source_file": source["name"],
                             "source_second": inside,
                             "clock_time": stamp(source["start"] + timedelta(seconds=inside))})
                second += 1
    return rows


def tag_table(sources, films):
    """Every tag value and text cue with its time, and where the films show it."""
    rows = []
    for source in sources:
        for value in source["values"]:
            row = {"clock_time": stamp(source["start"] + timedelta(seconds=value["seconds"])),
                   "source_id": source["id"], "source_file": source["name"],
                   "source_second": round(value["seconds"], 3), "output": "", "output_second": "",
                   "origin": value["origin"], "key": value["key"], "value": value["value"]}
            for part in (p for film in films for p in film["parts"]):
                for span in part["spans"]:
                    within = value["seconds"] - span["source_start_seconds"]
                    length = span["output_end_seconds"] - span["output_start_seconds"]
                    if span["source_id"] == source["id"] and -1e-6 <= within < length:
                        row.update(output=part["file"], output_second=round(
                            span["output_start_seconds"] + max(0.0, within), 3))
            rows.append(row)
    rows.sort(key=lambda r: (r["clock_time"], r["source_id"]))
    return rows


def _write_results(tools, staging, sources, borders, groups, films, jumps, stills, options):
    listed = [{"id": s["id"], "file": s["name"], "start": stamp(s["start"]),
               "end": stamp(s["start"] + timedelta(seconds=s["duration"])),
               "seconds": round(s["duration"], 3), "start_from": s["basis"],
               "sha256": s["sha256"], "bytes": s["bytes"], "duplicates": s["duplicates"]}
              for s in sources]
    write_csv(staging / "borders.csv",
              ["previous_id", "previous_file", "next_id", "next_file", "previous_end", "next_start",
               "gap_seconds", "relation", "previous_group", "next_group"], borders)
    write_json(staging / "borders.json",
               {"near_seconds": NEAR_SECONDS, "files": listed, "borders": borders,
                "groups": [[s["id"] for s in group] for group in groups]})
    by_id = {s["id"]: s for s in sources}
    write_csv(staging / "map.csv", ["output", "output_second", "source_id", "source_file",
                                    "source_second", "clock_time"], map_rows(films, by_id))
    write_csv(staging / "jumps.csv",
              ["output", "output_second", "source_id", "source_file", "source_second", "clock_time",
               "score", "change"], jumps)
    tag_rows = [] if options["strip_metadata"] else tag_table(sources, films)
    if tag_rows:
        write_csv(staging / "tags.csv",
                  ["clock_time", "source_id", "source_file", "source_second", "output",
                   "output_second", "origin", "key", "value"], tag_rows)
    write_text(staging / "README.md",
               reader_readme(sources, borders, groups, films, jumps, stills, tag_rows, options))
    files = [{"relative_path": path.relative_to(staging).as_posix(), "bytes": path.stat().st_size,
              "sha256": prep.sha256(path)}
             for path in sorted(staging.rglob("*")) if path.is_file()]
    write_json(staging / "MANIFEST.json", {
        "schema": SCHEMA,
        "tool": {"name": "review-kit", "version": __version__, "ffmpeg": tools.version},
        "settings": {**options, "cover": [list(box) for box in options["cover"]]},
        "sources": [{"id": s["id"], "name": s["name"], "sha256": s["sha256"], "bytes": s["bytes"],
                     "duplicates": s["duplicates"]} for s in sources],
        "films": films, "stills": stills, "files": files})


def build(inputs, output, *, name_time=DEFAULT_NAME_TIME, join=False, max_mb=95.0, height=1080,
          fps=30, vkbps=5000, drop_audio=False, strip_metadata=False, cover=(), every=2.0,
          still=(), timeout=600.0):
    """Build the reader's folder and return its path. It appears only when it is complete.

    cover takes "x,y,w,h" strings and still takes "FILE@SECONDS" strings, as on the command line.
    """
    if not all(math.isfinite(v) and v > 0 for v in (max_mb, every, timeout)):
        raise SeriesError("max_mb, every and timeout must be finite positive numbers")
    if height < 2 or fps < 1 or vkbps < 64:
        raise SeriesError("--height must be >= 2, --fps >= 1 and --vkbps >= 64")
    covers = [parse_cover(value) for value in cover]
    requests = [parse_still(value) for value in still]
    expression = name_time_expression(name_time)
    out = Path(output).expanduser().absolute()
    if out.exists() or out.is_symlink():
        raise SeriesError("Output folder already exists; choose a new path: %s" % out)
    if not out.parent.is_dir():
        raise SeriesError("The parent of the output folder does not exist: %s" % out.parent)
    paths = collect([inputs] if isinstance(inputs, (str, os.PathLike)) else inputs)
    tools = Tools(timeout)
    sources = load_sources(tools, paths, expression)
    wanted = match_stills(sources, requests)
    is_private = private_matcher()
    for source in sources:
        if strip_metadata:
            source.update(keep_tags={}, values=[], track_notes=[], omitted=0)
        else:
            read_tags(tools, source, is_private)
    borders, groups = border_table(sources)
    if len({s["basis"] for s in sources}) > 1:
        print("note: start times mix file names and creation_time (UTC); check the order",
              file=sys.stderr)
    options = {"name_time": name_time, "join": bool(join), "max_mb": max_mb, "height": height,
               "fps": fps, "vkbps": vkbps, "drop_audio": bool(drop_audio),
               "strip_metadata": bool(strip_metadata), "cover": covers, "every": every}
    staging = out.parent / (".%s.partial-%s" % (out.name, uuid.uuid4().hex[:12]))
    staging.mkdir()
    try:
        (staging / "films").mkdir()
        (staging / "sheets").mkdir()
        films, jumps = [], []
        plan = groups if join else [[source] for source in sources]
        for number, group in enumerate(plan, 1):
            print("film %d/%d: %s" % (number, len(plan), ", ".join(s["name"] for s in group)),
                  file=sys.stderr, flush=True)
            record, found = _make_film(tools, group, number, staging, options)
            films.append(record)
            jumps += found
        stills = []
        if wanted:
            (staging / "stills").mkdir()
            stills = [save_still(tools, source, seconds, covers, staging / "stills")
                      for source, seconds in wanted]
        for source in sources:
            if prep.identity(source["path"]) != source["identity"]:
                raise SeriesError("Source changed during processing: %s" % source["name"])
        shutil.rmtree(staging / ".work")
        _write_results(tools, staging, sources, borders, groups, films, jumps, stills, options)
        if out.exists():
            raise SeriesError("Output folder appeared during processing: %s" % out)
        os.rename(str(staging), str(out))
    except BaseException:
        # Only the folder made above is removed.
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return out


def main_from_args(args):
    try:
        out = build(args.inputs, args.output, name_time=args.name_time, join=args.join,
                    max_mb=args.max_mb, height=args.height, fps=args.fps, vkbps=args.vkbps,
                    drop_audio=args.drop_audio, strip_metadata=args.strip_metadata,
                    cover=args.cover, every=args.every, still=args.still, timeout=args.timeout)
    except prep.PrepError as exc:
        raise SeriesError(str(exc))
    print("Series ready: %s" % out)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="review-kit series", description=__doc__)
    add_arguments(parser)
    try:
        return main_from_args(parser.parse_args(argv))
    except (OSError, ValueError) as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted; no output folder was made", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
