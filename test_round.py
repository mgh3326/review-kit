import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from review_kit.cli import main


def exercise_round(lang):
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        root = base / "review"

        def run(action, *options, code=0):
            output = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                result = main(["round", action, str(root), *map(str, options)])
            assert result == code, (action, result, output.getvalue())
            assert str(base) not in output.getvalue()
            return output.getvalue()
        before, after = base / "first.ppm", base / "last.ppm"
        for picture, color in [(before, b"\xff\0\0"), (after, b"\0\0\xff")]:
            picture.write_bytes(b"P6\n8 8\n255\n" + color * 64)

        def start():
            run("new", "--lang", lang, "--title", "Menu", "--context", "Version two",
                "--material", before, "--reviewer", "A:blind", "B:picture", "C:again")
        start()

        def read(file):
            return (root / file).read_text(encoding="utf-8")
        assert "Version two" not in read("request-A.md")
        assert "Version two" in read("request-B.md")
        assert ("처음" if lang == "ko" else "ten seconds") in read("request-A.md")
        for name, issue, level in [("A", "hidden", "blocker"), ("B", "dim", "big"), ("C", "slow", "small")]:
            answer = base / "answer.md"
            if lang == "ko":
                level = {"blocker": "진행 불가", "big": "큼", "small": "작음"}[level]
            evidence = "확인" if lang == "ko" else "seen"
            answer.write_text(f"| first.ppm | {issue} | {level} | edit | {evidence} |\nbroken | row\n{base}\n", encoding="utf-8")
            for repeat in range(2):
                assert "broken | row" in run("add", "--reviewer", name, answer)
        assert len(json.loads(read("round.json"))["findings"]) == 3
        run("status", code=1)
        run("same", 1, 2)
        joined = run("status", code=1)
        assert "A" in joined and "B" in joined and "= #1" in joined
        run("set", 3, "later", code=2)
        run("set", 3, "no", code=2)
        run("set", 2, "fix")
        run("status", code=1)

        def finish():
            start()
            run("same", 1, 2)
            run("set", 1, "fix", "--after", after)
            run("set", 3, "later", "--note", "next")
            assert "next" in run("status")
            if shutil.which("ffmpeg"):
                run("sheet")
            run("again")
            assert "hidden" in read("again-A.md") and "dim" not in read("again-A.md")
            assert "after-" in read("again-B.md") and "hidden" not in read("again-B.md")
            assert "after-" not in read("again-C.md")
            assert "next" in run("summary")
            return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}
        files = finish()
        assert files == finish()
        if shutil.which("ffmpeg"):
            assert files["sheet-1.png"][1].startswith(b"\x89PNG")
        assert all(str(base).encode() not in data for _, data in files.values())


class RoundTests(unittest.TestCase):
    def test_english(self):
        exercise_round("en")

    def test_korean(self):
        exercise_round("ko")


class RegressionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "review"
        self.picture = self.base / "first.ppm"
        self.picture.write_bytes(b"P6\n8 8\n255\n" + b"\xff\0\0" * 64)
        self.answer = self.base / "answer.md"
        self.answer.write_text("| first.ppm | dim | small | edit | seen |", encoding="utf-8")

    def cli(self, action, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["round", action, str(self.root), *map(str, args)]), 0)
        return output.getvalue()

    def start(self, title="Menu", context="Version two"):
        self.cli("new", "--title", title, "--context", context, "--material", self.picture,
                 "--reviewer", "A:blind", "B:picture")

    @patch("socket.gethostname", return_value="pc.local")
    @patch("getpass.getuser", return_value="jo")
    def test_short_identifiers(self, user, host):
        self.start("Review by jo", "On pc")
        self.answer.write_text("| first.ppm | by jo | small | on pc | seen |", encoding="utf-8")
        self.cli("add", "--reviewer", "B", self.answer)
        self.cli("set", 1, "later", "--note", "enjoy popcorn")
        output = self.cli("status") + self.cli("summary")
        self.assertIn("enjoy popcorn", output)
        for name in ("round.json", "request-B.md"):
            output += (self.root / name).read_text(encoding="utf-8")
        self.assertNotRegex(output, r"(?i)\b(?:jo|pc)\b")

    def test_private_arguments(self):
        for args in (["same", "1", "/tmp/private.txt"], ["set", "1", "/tmp/private.txt"],
                     ["status", "--lang", "/tmp/private.txt"], ["status", "/tmp/private.txt"]):
            with self.subTest(args=args):
                error = io.StringIO()
                with contextlib.redirect_stderr(error), self.assertRaises(SystemExit) as caught:
                    main(["round", args[0], str(self.root), *args[1:]])
                self.assertEqual(caught.exception.code, 2)
                self.assertNotIn("/tmp/private.txt", error.getvalue())

    def test_parallel_answers(self):
        self.start()
        # Hold both processes at the mutation until the peer arrives or the lock delays it.
        script = """
from pathlib import Path
import sys
import time
from review_kit import round
from review_kit.cli import main

original = round._add
def synchronized(state, args, private, ko):
    base = args.directory.parent
    (base / args.reviewer).touch()
    for _ in range(100):
        if (base / "A").exists() and (base / "B").exists():
            break
        time.sleep(0.01)
    original(state, args, private, ko)

round._add = synchronized
sys.exit(main(sys.argv[1:]))
"""
        with contextlib.ExitStack() as stack:
            processes = [stack.enter_context(subprocess.Popen(
                [sys.executable, "-c", script, "round", "add", str(self.root),
                 "--reviewer", name, str(self.answer)])) for name in ("A", "B")]
            for proc in processes:
                self.assertEqual(proc.wait(timeout=20), 0)
        state = json.loads((self.root / "round.json").read_text(encoding="utf-8"))
        self.assertEqual(set(state["answers"]), {"A", "B"})
        self.assertEqual([row["number"] for row in state["findings"]], [1, 2])

    @unittest.skipUnless(shutil.which("ffmpeg"), "sheet requires ffmpeg")
    def test_retire_sheets(self):
        self.start()
        for name in ("A", "B"):
            self.cli("add", "--reviewer", name, self.answer)
        unrelated = self.root / "sheet-9.png"
        unrelated.write_bytes(b"keep")
        self.cli("set", 2, "fix", "--after", self.picture)
        self.cli("sheet")
        self.assertTrue((self.root / "sheet-2.png").exists())
        self.cli("same", 1, 2)
        with patch("review_kit.round._render_pair", side_effect=ValueError("Render failed")):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["round", "sheet", str(self.root)]), 2)
        self.assertTrue((self.root / "sheet-2.png").exists())
        self.cli("sheet")
        self.assertTrue((self.root / "sheet-1.png").exists())
        self.assertFalse((self.root / "sheet-2.png").exists())
        self.cli("set", 1, "later", "--note", "next")
        self.cli("sheet")
        self.assertFalse((self.root / "sheet-1.png").exists())
        self.assertEqual(unrelated.read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
