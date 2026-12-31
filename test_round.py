import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
