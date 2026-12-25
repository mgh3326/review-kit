#!/usr/bin/env python3
"""`review-kit series` on made films; Python stdlib + installed FFmpeg only."""
import contextlib
import csv
from datetime import datetime
import getpass
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import prep_video as prep
from review_kit import cli, series

MADE_COMMENT = "made-comment-7f3a"
MADE_POSITION = "+00.1234+000.5678/"
CUE_POSITION = "POS +00.1000+000.2000"


def ffmpeg(*options):
    result = subprocess.run([shutil.which("ffmpeg"), "-hide_banner", "-v", "error", "-nostdin", "-y"]
                            + [str(o) for o in options], capture_output=True, timeout=120)
    if result.returncode:
        raise AssertionError(result.stderr.decode("utf-8", "replace"))
    return result.stdout


def make_film(path, seconds, hue=0, size="64x36", rate=10, extra=()):
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=%s:rate=%d" % (size, rate), "-t", seconds,
           "-vf", "hue=h=%d" % hue, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
           *extra, path)


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def probe(path):
    return prep.probe(path, shutil.which("ffprobe"), 60)


def stream_kinds(path):
    return sorted(s["codec_type"] for s in probe(path)["streams"])


def mean_luma(path, seconds, crop):
    """Mean, minimum and maximum of the stored luma inside crop=w:h:x:y."""
    seek = ("-ss", seconds) if seconds else ()
    data = ffmpeg(*seek, "-i", path, "-frames:v", "1", "-vf",
                  "crop=%s,format=yuv420p,extractplanes=y" % crop, "-f", "rawvideo", "pipe:1")
    return sum(data) / len(data), min(data), max(data)


class SeriesCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            raise unittest.SkipTest("Installed ffmpeg and ffprobe required")
        cls.temporary = tempfile.TemporaryDirectory()
        cls.work = Path(cls.temporary.name).resolve()
        cls.make_films()

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    @classmethod
    def make_films(cls):
        pass

    @staticmethod
    def build(inputs, output, **options):
        with contextlib.redirect_stderr(io.StringIO()):
            return series.build(inputs, output, **options)


class ParsingTests(unittest.TestCase):
    def test_name_time_patterns(self):
        default = series.name_time_expression(series.DEFAULT_NAME_TIME)
        self.assertEqual(series.time_from_name("cam_20010203-040506_F", default),
                         datetime(2001, 2, 3, 4, 5, 6))
        self.assertIsNone(series.time_from_name("clip_20011399-040506", default))
        self.assertIsNone(series.time_from_name("clip", default))
        short = series.name_time_expression("YY.MM.DD_HHMM")
        self.assertEqual(series.time_from_name("x01.02.03_0405", short), datetime(2001, 2, 3, 4, 5))
        for bad in ("YYYYMMDD", "YYYY-YYYY", "HHMMSS"):
            with self.subTest(pattern=bad), self.assertRaises(series.SeriesError):
                series.name_time_expression(bad)

    def test_creation_time(self):
        self.assertEqual(series.parse_creation_time("2001-02-03T04:05:06.500000Z"),
                         datetime(2001, 2, 3, 4, 5, 6, 500000))
        self.assertEqual(series.parse_creation_time("2001-02-03 04:05:06+0100"),
                         datetime(2001, 2, 3, 3, 5, 6))
        for unset in ("1970-01-01T00:00:00Z", "1904-01-01T00:00:00Z", "yesterday", ""):
            with self.subTest(value=unset):
                self.assertIsNone(series.parse_creation_time(unset))

    def test_cover_and_still_values(self):
        self.assertEqual(series.parse_cover("0,0.5,1,0.5"), (0.0, 0.5, 1.0, 0.5))
        for bad in ("0,0,0,1", "0.5,0,0.6,1", "a,b,c,d", "0,0,1", "0,0,nan,1"):
            with self.subTest(value=bad), self.assertRaises(series.SeriesError):
                series.parse_cover(bad)
        self.assertEqual(series.parse_still("a@b.mp4@2.5"), ("a@b.mp4", 2.5))
        for bad in ("a.mp4", "a.mp4@-1", "@1", "a.mp4@nan"):
            with self.subTest(value=bad), self.assertRaises(series.SeriesError):
                series.parse_still(bad)

    def test_jump_threshold_follows_the_motion(self):
        calm = [0.0] + [1.0] * 60
        calm[30] = 20.0
        self.assertEqual([j[0] for j in series.find_jumps(calm, 30)], [30])
        busy = [0.0] + [18.0, 22.0] * 30
        busy[30] = 30.0
        self.assertEqual(series.find_jumps(busy, 30), [])


class OrderTests(SeriesCase):
    """A1: a near border, a 61 s gap and a 3 s overlap."""

    @classmethod
    def make_films(cls):
        folder = cls.work / "in"
        folder.mkdir()
        cls.names = ["20010101-000000.mp4", "20010101-000003.mp4", "20010101-000106.mp4",
                     "20010101-000107.mp4"]
        for index, (name, seconds) in enumerate(zip(cls.names, (2, 2, 4, 2))):
            make_film(folder / name, seconds, hue=index * 60)
        shutil.copyfile(str(folder / cls.names[1]), str(folder / "20010101-000500.mp4"))
        (folder / "notes.txt").write_text("not a film", encoding="utf-8")
        cls.files = [folder / name for name in cls.names + ["20010101-000500.mp4"]]
        cls.first = cls.build([folder], cls.work / "from_folder")
        cls.second = cls.build(list(reversed(cls.files)), cls.work / "reversed")

    def test_borders_and_groups(self):
        table = load(self.first / "borders.json")
        self.assertEqual([(b["relation"], b["gap_seconds"]) for b in table["borders"]],
                         [("NEAR", 1.0), ("GAP", 61.0), ("OVERLAP", -3.0)])
        self.assertEqual(table["groups"], [["s01", "s02"], ["s03"], ["s04"]])
        self.assertEqual([f["file"] for f in table["files"]], self.names)
        self.assertEqual(table["files"][1]["duplicates"], ["20010101-000500.mp4"])
        border = rows(self.first / "borders.csv")[0]
        self.assertEqual((border["previous_file"], border["next_file"], border["previous_end"],
                          border["next_start"]),
                         (self.names[0], self.names[1], "2001-01-01T00:00:02", "2001-01-01T00:00:03"))
        readme = (self.first / "README.md").read_text(encoding="utf-8")
        self.assertIn("a likely join, not a proven one", readme)

    def test_argument_order_changes_nothing(self):
        for name in ("borders.json", "borders.csv", "map.csv", "jumps.csv", "README.md"):
            with self.subTest(file=name):
                self.assertEqual((self.first / name).read_bytes(), (self.second / name).read_bytes())

    def test_one_film_per_source_and_manifest(self):
        manifest = load(self.first / "MANIFEST.json")
        self.assertEqual(sorted(p.name for p in (self.first / "films").iterdir()),
                         ["film_%03d.mp4" % n for n in range(1, 5)])
        listed = {f["relative_path"]: f for f in manifest["files"]}
        written = {p.relative_to(self.first).as_posix()
                   for p in self.first.rglob("*") if p.is_file()}
        self.assertEqual(set(listed) | {"MANIFEST.json"}, written)
        for relative, entry in listed.items():
            self.assertEqual(prep.sha256(self.first / relative), entry["sha256"])
            self.assertEqual((self.first / relative).stat().st_size, entry["bytes"])
        self.assertEqual(manifest["sources"][0]["sha256"], prep.sha256(self.files[0]))
        self.assertEqual(manifest["tool"]["name"], "review-kit")
        self.assertFalse(list(self.work.glob(".*.partial-*")))

    def test_creation_time_is_the_fallback_and_refusal_names_the_file(self):
        dated, undated = self.work / "dated.mp4", self.work / "undated.mp4"
        make_film(dated, 1, hue=10, extra=("-metadata", "creation_time=2001-01-01T00:00:00Z"))
        make_film(undated, 1, hue=20)
        out = self.build([dated], self.work / "dated_out")
        self.assertEqual(load(out / "borders.json")["files"][0]["start_from"], "creation_time (UTC)")
        with self.assertRaisesRegex(series.SeriesError, "undated.mp4"):
            self.build([dated, undated], self.work / "refused")
        self.assertFalse((self.work / "refused").exists())

    def test_existing_output_and_failure_leave_nothing(self):
        kept = self.work / "kept"
        kept.mkdir()
        with self.assertRaisesRegex(series.SeriesError, "already exists"):
            self.build(self.files[:1], kept)
        self.assertEqual(list(kept.iterdir()), [])
        with mock.patch.object(series, "save_sheets", side_effect=series.SeriesError("injected")):
            with self.assertRaisesRegex(series.SeriesError, "injected"):
                self.build(self.files[:1], self.work / "broken")
        self.assertFalse((self.work / "broken").exists())
        self.assertFalse(list(self.work.glob(".*.partial-*")))

    def test_twelve_stills_a_sheet(self):
        out = self.build(self.files[2:3], self.work / "pages", every=0.3)
        # 40 frames at 10 fps, one still every 3 frames: 14 stills, so 12 and 2.
        self.assertEqual(load(out / "MANIFEST.json")["films"][0]["sheets"],
                         ["sheets/film_001_001.jpg", "sheets/film_001_002.jpg"])
        first, second = (probe(out / "sheets" / ("film_001_00%d.jpg" % n))["streams"][0]
                         for n in (1, 2))
        self.assertEqual((first["width"], second["width"]), (1600, 1600))
        self.assertEqual(first["height"], 4 * (300 + series.LABEL_HEIGHT) + 3 * series.SHEET_GAP)
        self.assertEqual(second["height"], 300 + series.LABEL_HEIGHT)

    def test_command_line(self):
        out = self.work / "from_cli"
        printed, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(errors):
            code = cli.main(["series", str(self.files[0]), "-o", str(out), "--every", "1",
                             "--still", self.names[0] + "@1"])
        self.assertEqual(code, 0, errors.getvalue())
        self.assertIn("Series ready", printed.getvalue())
        self.assertTrue((out / "stills" / "still_s01_000001.000.jpg").is_file())
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(errors):
            code = cli.main(["series", str(self.files[0]), "-o", str(self.work / "bad_still"),
                             "--still", self.names[0] + "@9"])
        self.assertEqual(code, 1)
        self.assertIn("past the end", errors.getvalue())


class PrivacyTests(SeriesCase):
    """A2: sound and tags survive by default and are gone with the options."""

    @classmethod
    def make_films(cls):
        cues = cls.work / "position.srt"
        cues.write_text("1\n00:00:00,000 --> 00:00:01,000\n%s\n\n2\n00:00:01,000 --> 00:00:02,000\n"
                        "POS +00.1001+000.2001\n" % CUE_POSITION, encoding="utf-8")
        cls.film = cls.work / "20010101-000000.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30", "-f", "lavfi", "-i",
               "sine=frequency=440", "-f", "srt", "-i", cues, "-t", "3", "-map", "0:v", "-map", "1:a",
               "-map", "2:s", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-c:s", "mov_text", "-metadata", "comment=" + MADE_COMMENT,
               "-metadata", "location=" + MADE_POSITION, "-metadata",
               "title=%s" % (Path.home() / "made" / "title"), cls.film)
        cls.plain = cls.build([cls.film], cls.work / "plain", still=["20010101-000000.mp4@1"])
        cls.removed = cls.build([cls.film], cls.work / "removed", still=["20010101-000000.mp4@1"],
                                drop_audio=True, strip_metadata=True, cover=["0.5,0.5,0.5,0.5"])

    def test_default_keeps_sound_tags_and_position(self):
        film = self.plain / "films" / "film_001.mp4"
        self.assertEqual(stream_kinds(film), ["audio", "video"])
        tags = probe(film)["format"]["tags"]
        self.assertEqual(tags["comment"], MADE_COMMENT)
        self.assertEqual(tags["location"], MADE_POSITION)
        values = rows(self.plain / "tags.csv")
        cues = [(r["source_second"], r["output_second"], r["value"]) for r in values
                if r["key"] == "text"]
        self.assertEqual(cues, [("0.0", "0.0", CUE_POSITION), ("1.0", "1.0", "POS +00.1001+000.2001")])
        self.assertIn(MADE_POSITION, [r["value"] for r in values if r["key"] == "location"])
        readme = (self.plain / "README.md").read_text(encoding="utf-8")
        self.assertIn("There is a position tag", readme)
        self.assertIn("text track", readme)

    def test_options_remove_sound_tags_and_position(self):
        film = self.removed / "films" / "film_001.mp4"
        self.assertEqual(stream_kinds(film), ["video"])
        tags = probe(film)["format"].get("tags", {})
        self.assertFalse(set(tags) & {"comment", "location", "location-eng", "title"})
        self.assertFalse((self.removed / "tags.csv").exists())
        for path in self.removed.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                for value in (MADE_COMMENT, MADE_POSITION, CUE_POSITION):
                    self.assertNotIn(value.encode(), data, "%s in %s" % (value, path.name))

    def test_no_local_path_or_user_name_in_any_output(self):
        needles = {str(self.work), str(Path.home())}
        with contextlib.suppress(Exception):
            if len(getpass.getuser()) >= 4:
                needles.add(getpass.getuser())
        # JSON escapes the backslashes of a Windows path.
        needles |= {n.replace("\\", "\\\\") for n in needles} | {n.replace("\\", "/") for n in needles}
        for out in (self.plain, self.removed):
            for path in out.rglob("*"):
                if not path.is_file():
                    continue
                data = path.read_bytes().lower()
                for needle in needles:
                    self.assertNotIn(needle.lower().encode("utf-8"), data,
                                     "%s in %s/%s" % (needle, out.name, path.name))
        self.assertIn("left out", (self.plain / "README.md").read_text(encoding="utf-8"))

    def test_covered_box_is_one_colour(self):
        # Inside the box, away from its compressed edge: the lower right quarter of 320x180.
        for path, seconds in ((self.removed / "films" / "film_001.mp4", 0),
                              (self.removed / "films" / "film_001.mp4", 1.5),
                              (self.removed / "films" / "film_001.mp4", 2.5),
                              (self.removed / "stills" / "still_s01_000001.000.jpg", 0)):
            with self.subTest(file=path.name, seconds=seconds):
                _, low, high = mean_luma(path, seconds, "140:70:172:102")
                self.assertLessEqual(high - low, 6)
        _, low, high = mean_luma(self.plain / "films" / "film_001.mp4", 1.5, "140:70:172:102")
        self.assertGreater(high - low, 100)
        sheet = self.removed / "sheets" / "film_001_001.jpg"
        # First cell: 532x300 below the two label lines.
        _, low, high = mean_luma(sheet, 0, "240:130:280:%d" % (series.LABEL_HEIGHT + 160))
        self.assertLessEqual(high - low, 6)

    def test_sheet_layout(self):
        stream = probe(self.plain / "sheets" / "film_001_001.jpg")["streams"][0]
        self.assertEqual(stream["width"], 1600)


class JumpTests(SeriesCase):
    """A3: two cuts inside moving picture, and fast motion without any."""

    @classmethod
    def make_films(cls):
        cls.cuts = cls.work / "20010101-000000.mp4"
        parts = ["testsrc2=size=320x180:rate=30,scroll=horizontal=0.01",
                 "mandelbrot=size=320x180:rate=30",
                 "smptebars=size=320x180:rate=30,scroll=horizontal=0.01"]
        inputs = []
        for part in parts:
            inputs += ["-f", "lavfi", "-t", "2", "-i", part]
        ffmpeg(*inputs, "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1,format=yuv420p",
               "-c:v", "libx264", "-preset", "ultrafast", cls.cuts)
        cls.fast = cls.work / "20010101-000100.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30,scroll=horizontal=0.04", "-t", "4",
               "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", cls.fast)
        cls.out = cls.build([cls.cuts, cls.fast], cls.work / "jumps")

    def test_both_cuts_and_nothing_in_fast_motion(self):
        found = rows(self.out / "jumps.csv")
        self.assertEqual({r["source_file"] for r in found}, {self.cuts.name})
        seconds = [float(r["source_second"]) for r in found]
        for cut in (2.0, 4.0):
            self.assertTrue(any(abs(s - cut) <= 1 / 30 + 1e-3 for s in seconds), seconds)
        self.assertLessEqual(len(seconds), 3)
        self.assertTrue(all(float(r["score"]) >= series.JUMP_RATIO for r in found))
        self.assertIn("candidates", (self.out / "README.md").read_text(encoding="utf-8"))


class SplitAndMapTests(SeriesCase):
    """A4: parts stay under the cap and the map gives the right source second."""

    @classmethod
    def make_films(cls):
        # The left half is one grey level per second and file; the right half is noise,
        # so that a small cap forces several parts.
        cls.files = []
        for name, base in (("20010101-000000.mp4", 30), ("20010101-000004.mp4", 130)):
            path = cls.work / name
            ffmpeg("-f", "lavfi", "-i",
                   "nullsrc=size=320x180:rate=10,format=yuv420p,"
                   "geq=lum='if(lt(X,W/2),%d+20*floor(T),random(1)*255)':cb=128:cr=128" % base,
                   "-t", "4", "-c:v", "libx264", "-preset", "ultrafast", path)
            cls.files.append(path)
        options = {"max_mb": 0.12, "vkbps": 400}
        cls.apart = cls.build(cls.files, cls.work / "apart", **options)
        cls.joined = cls.build(cls.files, cls.work / "joined", join=True, **options)

    def check(self, out, expected_films):
        manifest = load(out / "MANIFEST.json")
        parts = [p for film in manifest["films"] for p in film["parts"]]
        self.assertEqual(len(manifest["films"]), expected_films)
        self.assertGreater(len(parts), expected_films)
        for part in parts:
            self.assertLess((out / part["file"]).stat().st_size, 120000)
        table = rows(out / "map.csv")
        self.assertEqual(len(table), 8)
        for row in (table[1], table[4], table[7]):
            with self.subTest(out=out.name, row=(row["output"], row["output_second"])):
                level, _, _ = mean_luma(out / row["output"], int(row["output_second"]) + 0.5,
                                        "140:180:0:0")
                base = 30 if row["source_id"] == "s01" else 130
                self.assertEqual(row["source_file"], self.files[base == 130].name)
                self.assertAlmostEqual(level, base + 20 * int(float(row["source_second"]) + 0.5),
                                       delta=8)
        self.assertEqual({r["source_id"] for r in table}, {"s01", "s02"})

    def test_one_film_per_file(self):
        self.check(self.apart, 2)

    def test_joined_group(self):
        self.check(self.joined, 1)


class SizeAndSoundTests(SeriesCase):
    def test_join_takes_the_largest_picture_and_fills_missing_sound(self):
        small, large = self.work / "20010101-000000.mp4", self.work / "20010101-000002.mp4"
        make_film(small, 2, size="160x90", rate=10)
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=20", "-f", "lavfi", "-i",
               "sine=frequency=440", "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
               large)
        out = self.build([small, large], self.work / "mixed", join=True, fps=15, height=200)
        film = out / "films" / "film_001.mp4"
        video = next(s for s in probe(film)["streams"] if s["codec_type"] == "video")
        self.assertEqual((video["width"], video["height"], video["avg_frame_rate"]), (266, 200, "15/1"))
        self.assertEqual(stream_kinds(film), ["audio", "video"])
        self.assertAlmostEqual(float(probe(film)["format"]["duration"]), 4.0, delta=0.2)


class RelativePathTests(SeriesCase):
    """prep_video --relative-paths; without it the manifest is as before."""

    @classmethod
    def make_films(cls):
        cls.film = cls.work / "clip.mp4"
        make_film(cls.film, 1, extra=("-metadata", "comment=%s" % (Path.home() / "made")))

    def split(self, name, *extra):
        out = self.work / name
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            prep.process(prep.parser().parse_args([str(self.film), "-o", str(out)] + list(extra)))
        return out

    def test_no_absolute_path(self):
        out = self.split("relative", "--relative-paths")
        for name in ("manifest.json", "REVIEW_README.md", "segments.csv", "DONE.txt"):
            text = (out / name).read_text(encoding="utf-8").replace("\\\\", "\\")
            for needle in (str(self.work), str(Path.home()), str(Path(shutil.which("ffmpeg")).parent)):
                self.assertNotIn(needle, text, name)
        manifest = load(out / "manifest.json")
        self.assertEqual(manifest["source"]["path"], "clip.mp4")
        self.assertEqual(manifest["settings"]["input"], "clip.mp4")
        self.assertTrue(manifest["settings"]["relative_paths"])

    def test_failure_report_is_relative_too(self):
        failure = prep.PrepError("broke at %s" % (self.work / "failed" / "part_000.mp4"))
        with mock.patch.object(prep, "validate", side_effect=failure):
            with self.assertRaises(prep.PrepError):
                self.split("failed", "--relative-paths")
        for name in ("ERROR.txt", "manifest.json"):
            text = (self.work / "failed" / name).read_text(encoding="utf-8").replace("\\\\", "\\")
            self.assertNotIn(str(self.work), text, name)

    def test_default_manifest_is_unchanged(self):
        manifest = load(self.split("default") / "manifest.json")
        self.assertNotIn("relative_paths", manifest["settings"])
        self.assertEqual(manifest["source"]["path"], str(self.film))
        self.assertIn("argv", manifest["diagnostics"])


if __name__ == "__main__":
    unittest.main()
