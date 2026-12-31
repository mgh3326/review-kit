"""Create a local review folder from videos, stills and review notes."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from .series import Canvas, private_matcher
from .share import safe_component


PREP_VIDEO = Path(__file__).resolve().parent.parent / "prep_video.py"


def _unique_name(name, used):
    base = safe_component(name)
    candidate = base
    number = 2
    while candidate.lower() in used:
        path = Path(base)
        if path.suffix:
            candidate = "%s_%d%s" % (path.stem, number, path.suffix)
        else:
            candidate = "%s_%d" % (base, number)
        number += 1
    used.add(candidate.lower())
    return candidate


def _review_readme(title, context, checks):
    selected = checks or [
        "Check whether the observed behavior matches the request and expected result.",
        "Look for regressions, missing cases, unclear evidence, or incorrect details.",
    ]
    lines = ["# " + title, "", "## Context", "", context, "", "## What to check", ""]
    lines.extend("- " + item.replace("\n", " ") for item in selected)
    lines.extend([
        "", "## Reply format", "",
        "1. **Verdict:** approve / changes requested / unable to verify",
        "2. **Findings:** list each issue with file and timestamp or screenshot name",
        "3. **Evidence:** explain what you observed and why it matters",
        "4. **Coverage:** note what you checked and anything you could not check",
        "",
        "For a video, include the part filename and its local timestamp. Use the `REVIEW_README.md`, "
        "`segments.csv`, and `manifest.json` beside each prepared video to map local time to original time.",
        "",
    ])
    return "\n".join(lines)


def assemble_package(output, videos=(), stills=(), max_mb=45.0, title="Review request",
                     context="Add context about the change or behavior under review.", checks=()):
    try:
        max_mb = float(max_mb)
    except (TypeError, ValueError):
        raise ValueError("--max-mb must be a positive finite number")
    if not (0 < max_mb < float("inf")):
        raise ValueError("--max-mb must be a positive finite number")
    video_paths = [Path(path).expanduser().resolve() for path in videos]
    still_paths = [Path(path).expanduser().resolve() for path in stills]
    if not video_paths and not still_paths:
        raise ValueError("Provide at least one --video or --still input")
    for path in video_paths + still_paths:
        if not path.is_file():
            raise ValueError("Package input does not exist or is not a file")
    output = Path(output).expanduser().absolute()
    if output.exists():
        raise ValueError("Package output path already exists")
    if not PREP_VIDEO.is_file():
        raise RuntimeError("prep_video.py is not installed beside review_kit")
    output.mkdir(parents=True)
    try:
        with (output / "README_review_request.md").open("w", encoding="utf-8", newline="\n") as request:
            request.write(_review_readme(title, context, checks))

        video_root = output / "videos"
        used_video_names = set()
        if video_paths:
            video_root.mkdir()
        for video in video_paths:
            name = _unique_name(video.stem + "_review", used_video_names)
            destination = video_root / name
            command = [sys.executable, str(PREP_VIDEO), str(video), "--max-mb", str(max_mb),
                       "-o", str(destination)]
            result = subprocess.run(command)
            if result.returncode:
                raise RuntimeError("Video preparation failed for %s (exit %d)" %
                                   (video.name, result.returncode))

        still_root = output / "stills"
        used_still_names = set()
        if still_paths:
            still_root.mkdir()
        for still in still_paths:
            name = _unique_name(still.name, used_still_names)
            shutil.copy2(str(still), str(still_root / name))
        return output
    except Exception:
        # Keep the failed directory and any prep_video diagnostics for recovery.
        raise



# Local review rounds
QUESTIONS = {
    "blind": ("What is this? What would you do in the first ten seconds? Where did you stop?",
              "무엇으로 보이나요? 처음 10초 동안 뭘 해 보겠어요? 어디서 멈췄나요?"),
    "motion": ("Where does motion feel too fast, slow or abrupt?",
               "움직임이 너무 빠르거나 느린 곳, 갑자기 끊기는 곳이 있나요?"),
    "picture": ("What catches your eye first? What is hard to see or read?",
                "무엇이 먼저 눈에 들어오나요? 잘 안 보이거나 읽기 힘든 곳이 있나요?"),
    "sound": ("What is hard to hear? Where does sound fall out of sync?",
              "잘 안 들리는 소리가 있나요? 화면과 소리가 어긋나는 곳은 어디인가요?"),
    "rules": ("What did you expect to happen? Which rule was unclear?",
              "어떤 결과를 예상했나요? 이해하기 어려운 규칙이 있었나요?"),
    "compare": ("What improved or got worse between versions? Where?",
                "두 버전을 비교해 보니 어디가 좋아졌고 어디가 나빠졌나요?"),
    "again": ("Would you go on? If not, why not?",
              "계속하고 싶나요? 그만두고 싶다면 이유가 뭔가요?"),
}


def add_round_arguments(parser):
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("new", "add", "same", "set", "sheet", "again", "status", "summary"):
        command = commands.add_parser(action)
        command.add_argument("directory", type=Path)
        command.add_argument("--lang", choices=("en", "ko"))
        if action == "new":
            command.add_argument("--title", required=True)
            command.add_argument("--context", required=True)
            command.add_argument("--material", nargs="+", action="extend", type=Path, required=True)
            command.add_argument("--reviewer", nargs="+", action="extend", required=True,
                                  metavar="NAME:ROLE")
        elif action == "add":
            command.add_argument("--reviewer", required=True)
            command.add_argument("answer", type=Path)
        elif action == "same":
            command.add_argument("numbers", nargs=2, type=int)
        elif action == "set":
            command.add_argument("number", type=int)
            command.add_argument("decision", choices=("fix", "later", "no"))
            command.add_argument("--note", default="")
            command.add_argument("--after", type=Path)


def _publish(path, data):
    """Replace a complete file only if its bytes changed."""
    if path.is_file() and path.read_bytes() == data:
        return
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        staged = Path(folder) / "file"
        staged.write_bytes(data)
        staged.replace(path)


def _safe(text, private):
    return "\n".join("[...]" if private(line) or re.search(r"(?<![\w./])/[^\s|]", line)
                     else line for line in text.split("\n"))


def _request(state, role, ko):
    lines = ["# " + state["title"], ""]
    if role != "blind":
        lines.extend([state["context"], ""])
    lines.extend(state["material"])
    lines.extend(["", QUESTIONS[role][ko], ""])
    if ko:
        lines.extend(["한 줄에 한 가지씩 적어 주세요. 심각도는 진행 불가, 큼, 작음 중 하나를 고르세요.",
                      "직접 확인했으면 ‘확인’, 짐작한 내용이면 ‘추정’이라고 적어 주세요.", "",
                      "| 위치(시간 또는 사진) | 문제점 | 심각도 | 개선안 | 확인 또는 추정 |"])
    else:
        lines.extend(["Use one row per finding. Choose blocker, big or small and seen or guessed.", "",
                      "| where (time or picture) | what | how bad | what instead | seen or guessed |"])
    lines.extend(["|---|---|---|---|---|", "",
                  "판단하기 어려웠던 점도 적어 주세요." if ko else "What could you not judge?", ""])
    return "\n".join(lines)


def _new_round(args, private):
    reviewers = {}
    for spec in args.reviewer:
        name, _, role = spec.partition(":")
        if (not re.fullmatch(r"[\w-]+", name) or private(name) or role not in QUESTIONS
                or name.casefold() in {key.casefold() for key in reviewers}):
            raise ValueError("Use distinct reviewer names and a built-in role")
        reviewers[name] = role
    material = {}
    for path in args.material:
        if (not path.is_file() or private(path.name) or path.name.casefold() in material
                or any(c in path.name for c in "\n\r|")):
            raise ValueError("Use files with distinct, public names")
        material[path.name.casefold()] = path
    state = dict(title=_safe(args.title, private), context=_safe(args.context, private),
                 lang=args.lang or "en", reviewers=reviewers,
                 material=["material/" + p.name for p in material.values()],
                 answers={}, findings=[])
    root = args.directory
    if root.exists():
        old = json.loads((root / "round.json").read_text(encoding="utf-8"))
        if any(old[k] != state[k] for k in state if k not in ("answers", "findings")):
            raise ValueError("Different round already exists")
        state = old
    root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        folder = Path(tmp) / "round"
        folder.mkdir()
        (folder / "material").mkdir()
        for path in material.values():
            target = folder / "material" / path.name
            shutil.copyfile(path, target)
            if root.exists() and (root / "material" / path.name).read_bytes() != target.read_bytes():
                raise ValueError("Material changed")
        for name, role in reviewers.items():
            request = _request(state, role, state["lang"] == "ko")
            (folder / f"request-{name}.md").write_text(request, encoding="utf-8")
        (folder / "round.json").write_bytes(_encode(state))
        if not root.exists():
            folder.rename(root)


def _encode(state):
    return (json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode()


SEVERITY = {"blocker": "진행 불가", "big": "큼", "small": "작음"}
EVIDENCE = {"seen": "확인", "guessed": "추정"}
DECISIONS = {"fix": "수정", "later": "보류", "no": "수정 안 함", "": "미정"}


def _choice(value, choices):
    return next((key for key, label in choices.items() if value.lower() in (key, label)), None)


def _add(state, args, private, ko):
    name = args.reviewer
    if name not in state["reviewers"]:
        raise ValueError("Unknown reviewer")
    answer = _safe(args.answer.read_text(encoding="utf-8-sig"), private)
    answers = state["answers"].setdefault(name, [])
    for saved in answers:
        if saved["text"] == answer:
            for warning in saved["unread"]:
                print(warning)
            return
    unread = []
    for index, line in enumerate(answer.splitlines(), 1):
        if not line.strip():
            continue
        cells = [v.strip().replace(r"\|", "|") for v in
                 re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        if len(cells) == 5:
            if all(re.fullmatch(":?-+:?", v) for v in cells) or (cells[0].lower() in (
                    "where (time or picture)", "where", "위치(시간 또는 사진)", "위치") and cells[2].lower() in ("how bad", "심각도")):
                continue
            where, what, severity, instead, evidence = cells
            severity = _choice(severity, SEVERITY)
            evidence = _choice(evidence, EVIDENCE)
            if where and what and severity and instead and evidence:
                number = len(state["findings"]) + 1
                state["findings"].append(dict(number=number, group=number, reviewer=name,
                    where=where, what=what, severity=severity, instead=instead, evidence=evidence,
                    decision="", note="", after=""))
                continue
        unread.append((f"{index}행을 읽지 못했습니다: " if ko else f"Unread line {index}: ") + line)
    answers.append(dict(text=answer, unread=unread))
    for warning in unread:
        print(warning)


def _group(state, number):
    rows = state["findings"]
    if not 1 <= number <= len(rows):
        raise ValueError("Unknown finding")
    return [row for row in rows if row["group"] == rows[number - 1]["group"]]


def _join(state, numbers):
    left, right = (_group(state, number) for number in numbers)
    first, second = left[0], right[0]
    if first["group"] == second["group"]:
        return
    if first["decision"] and second["decision"] and any(
            first[k] != second[k] for k in ("decision", "note", "after")):
        raise ValueError("Resolve conflicting decisions before joining")
    chosen = first if first["decision"] else second
    for row in left + right:
        row.update(group=min(first["number"], second["number"]), decision=chosen["decision"],
                   note=chosen["note"], after=chosen["after"])


def _set(state, args, private):
    rows = _group(state, args.number)
    if args.decision != "fix" and not args.note.strip():
        raise ValueError("A note is required")
    after = ""
    if args.after:
        picture = args.after.read_bytes()
        suffix = args.after.suffix.lower()
        if not picture or suffix not in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".ppm"):
            raise ValueError("Use a non-empty picture file")
        after = "after-" + hashlib.sha256(picture).hexdigest()[:16] + suffix
        _publish(args.directory / after, picture)
    for row in rows:
        row.update(decision=args.decision, note=_safe(args.note, private).strip(), after=after)


def _pending(root, row):
    if row["decision"] == "fix":
        return not row["after"] or not (root / row["after"]).is_file()
    return not row["decision"] and row["severity"] in ("blocker", "big")


def _result(row, ko):
    decision = DECISIONS[row["decision"]] if ko else row["decision"] or "open"
    return " ".join(filter(None, [decision, row["note"], row["after"]]))


def _status(state, root, ko):
    print("번호 | 검토자 | 위치 | 문제점 | 심각도 | 처리 결과" if ko else
          "No. | Reviewer | Where | What | Severity | Decision")
    blocked = False
    for row in state["findings"]:
        pending = _pending(root, row)
        blocked |= pending
        print("*" if pending else " ", row["group"], "|", row["reviewer"], "|", row["where"],
              "|", row["what"], "|", SEVERITY[row["severity"]] if ko else row["severity"],
              "|", _result(row, ko))
    return int(blocked)


def _summary(state, root, ko):
    print("#", state["title"])
    print("\n## 살펴볼 곳" if ko else "\n## What to look at")
    print(state["context"], *state["material"], sep="\n")
    print("\n## 발견한 문제" if ko else "\n## Findings")
    for row in state["findings"]:
        print(f"- #{row['group']} ({row['reviewer']}) {row['where']} — {row['what']}",
              SEVERITY[row["severity"]] if ko else row["severity"])
    for fixed, heading in [(True, "고친 곳" if ko else "Changes"),
                           (False, "남은 일" if ko else "What remains")]:
        print("\n##", heading)
        for row in state["findings"]:
            if row["number"] != row["group"]:
                continue
            if (row["decision"] == "fix" and not _pending(root, row)) == fixed:
                print(f"- #{row['number']}", _result(row, ko))
    for name, answers in state["answers"].items():
        for answer in answers:
            for line in answer["unread"]:
                print("-", name, line)


def _again(state, root, ko):
    for name in state["reviewers"]:
        lines = ["# " + state["title"], "",
                 "알려 주신 문제가 해결됐나요? 아직 남은 점을 적어 주세요." if ko else
                 "Did these changes address your findings? What is still wrong?", ""]
        for row in state["findings"]:
            if row["reviewer"] != name:
                continue
            lines.extend([f"## #{row['number']} · {row['where']}", row["what"], _result(row, ko)])
            if row["after"]:
                lines.append("![수정 후](" + row["after"] + ")" if ko else
                             "![After](" + row["after"] + ")")
            lines.append("")
        _publish(root / f"again-{name}.md", "\n".join(lines).encode())


def _sheet(state, root):
    for row in state["findings"]:
        if row["number"] != row["group"] or not row["after"]:
            continue
        where = row["where"]
        material = state["material"]
        before = next((p for p in material if Path(p).name == where), None)
        if not before and len(material) == 1:
            before = material[0]
        if not before:
            raise ValueError("Use a picture name or a time in a single film")
        command = ["ffmpeg", "-nostdin", "-v", "error"]
        if re.fullmatch(r"(?:\d+:){0,2}\d+(?:\.\d+)?", where):
            seconds = 0.0
            for part in where.split(":"):
                seconds = seconds * 60 + float(part)
            command.extend(["-ss", str(seconds)])
        scale = ("scale=640:480:force_original_aspect_ratio=decrease,"
                 "pad=640:480:(ow-iw)/2:(oh-ih)/2,setsar=1")
        command.extend(["-i", str((root / before).resolve()), "-i", str((root / row["after"]).resolve()),
                        "-filter_complex", f"[0:v]{scale}[a];[1:v]{scale}[b];[a][b]hstack",
                        "-frames:v", "1", "-map_metadata", "-1", "-f", "rawvideo",
                        "-pix_fmt", "rgb24", "pipe:1"])
        result = subprocess.run(command, capture_output=True, timeout=60)
        if result.returncode or len(result.stdout) != 1280 * 480 * 3:
            raise ValueError("Cannot make sheet for #%d" % row["number"])
        canvas = Canvas(1280, 512)
        canvas.text(10, 6, str(row["number"]))
        canvas.paste(0, 32, 1280, 480, result.stdout)
        encoded = subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                                  "-s", "1280x512", "-i", "pipe:0", "-frames:v", "1",
                                  "-f", "image2pipe", "-c:v", "png", "pipe:1"],
                                 input=canvas.data, capture_output=True, timeout=60)
        if encoded.returncode or not encoded.stdout:
            raise ValueError("Cannot encode sheet")
        _publish(root / f"sheet-{row['number']}.png", encoded.stdout)


def run_round(args):
    root = args.directory
    ko = args.lang == "ko"
    private = private_matcher()
    try:
        if args.action == "new":
            _new_round(args, private)
            return 0
        path = root / "round.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        ko = (args.lang or state["lang"]) == "ko"
        if args.action == "status":
            return _status(state, root, ko)
        if args.action == "summary":
            _summary(state, root, ko)
        elif args.action == "again":
            _again(state, root, ko)
        elif args.action == "sheet":
            _sheet(state, root)
        else:
            if args.action == "add":
                _add(state, args, private, ko)
            elif args.action == "same":
                _join(state, args.numbers)
            elif args.action == "set":
                _set(state, args, private)
            _publish(path, _encode(state))
        return 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        message = str(exc) if type(exc) is ValueError and not private(str(exc)) else "Check round files and inputs"
        print("검토 자료와 입력값을 확인해 주세요." if ko else message, file=sys.stderr)
        return 2

