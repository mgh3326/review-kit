# review-kit

Prepare, package, and share review material. `prep_video.py` remains available for creating short, size-limited MP4 parts with traceable timestamps; the new `review-kit` command can assemble review folders and share them through private storage with expiring links.

[한국어 사용 설명서](README_ko.md)

## Requirements

- Python 3.10 or newer, standard library only.
- `sheet` needs `ffmpeg` and `ffprobe` too, with the `mjpeg`, `ppm` encoders and the `select`, `metadata`, `scale` and `drawbox` filters; it does not need libx264. Its `drawtext` filter is optional (see [Sheet](#sheet-a-picture-pdf-to-read-instead-of-a-film)).
- `ffmpeg` and `ffprobe` are needed only when preparing videos. They must be on PATH with libx264 and AAC encoders and the `scale` (with `in_range`/`out_range`), `setsar`, `fps`, `format`, and `setparams` filters. Encoding is always software libx264.
- For video output, a local filesystem supporting hard links for atomic, no-overwrite finalization.
- Node (version in `site/.nvmrc`) and `npm ci --prefix site` are needed only for `review-kit site`, the way FFmpeg is needed only for video. `site build` also uses the `handoffkeep` CLI (or `HANDOFFKEEP_URL` + `HANDOFFKEEP_TOKEN`), `gh` and `git` for the sources it reads. Every other command stays Python standard library only.

Sharing uses the Python standard library and does not need FFmpeg. Configure a private Supabase Storage bucket or S3-compatible object store before using upload, status, listing, cleanup, or signing commands.

OS support — exactly what has been verified:

- **macOS Apple Silicon (arm64): tests pass locally** with the color-range fix — macOS 27.0.1, Python 3.14.7, FFmpeg/ffprobe 9.0.2 (Homebrew). A real 245.7 s full-range (`yuvj420p`/`pc`, BT.709, rotation 90) HEVC screen recording was also processed end to end into 3 validated clips.
- **macOS Intel (x86_64): not yet re-verified with the color-range fix.** Earlier code (before the fix) passed tests on macOS 26.6.2, Python 3.9.6, FFmpeg/ffprobe 8.1; Python 3.9 is no longer supported, so Intel has not been verified on a supported Python. CI's `macos-latest` runner is Apple Silicon, so CI does not cover Intel.
- **CI:** ubuntu-latest, macos-latest, and windows-latest × Python 3.10, 3.12 and 3.14, 9 jobs; 3.10 is the declared minimum (`.github/workflows/ci.yml`). Python 3.9 was dropped after it reached end of life in October 2025. The last all-green run of the earlier matrix, which included Python 3.9, is [41421222876](https://github.com/mgh3326/review-kit/actions/runs/41421222876).

FFmpeg/ffprobe are external runtime dependencies for video preparation: they are not bundled with and are not installed by this project. FFmpeg needs libx264 and AAC encoders. Upload and signing use the standard library and require a configured storage account.

## Install

The tools have no third-party Python dependencies, so you can run the video splitter in place:

```bash
python3 prep_video.py --help
```

Or install the package to get the `prep-video` command on PATH:

```bash
python3 -m pip install .
prep-video --help
review-kit --help
```

## Review material workflow

The full flow is **prepare → package → share → reviewer opens INDEX.md → done**. The original video-splitting CLI and its output files remain available.

### Prepare and package

Split a video directly with the existing command, or let `review-kit package` prepare videos and collect stills into one review folder:

```bash
review-kit package ./review-package \
  --video ./recording.mp4 \
  --still ./screenshots/screen-01.png \
  --title "Review the latest change" \
  --context "Describe the behavior and relevant change here." \
  --check "Verify the visible states and text." \
  --check "Look for regressions in the recorded flow."
```

The package contains `README_review_request.md`, a `videos/` directory with the validated `prep_video.py` outputs, and a `stills/` directory. Video parts use a strict decimal **45 MB** limit by default, below a 50 MB per-file limit; override it with `--max-mb`. Video packaging needs FFmpeg/ffprobe. Output directories must not already exist. Prepared video manifests contain the source path and probe metadata, so review the package contents before sharing.

### Play a page on a phone-sized screen

Use an HTTP(S) URL or a local HTML file. Install Chrome or Chromium and FFmpeg with libx264. Choose the browser with `--chrome PATH` or `CHROME` if automatic detection fails. Each run uses an empty temporary profile. Use a trusted script because the wait expression runs JavaScript on the page.

Save this array as `steps.json`. Coordinates are CSS pixels from the upper left. Times are milliseconds. Drag points are `[x,y,elapsed]` starting at zero. A conditional wait polls until true for up to 5000 ms by default.

```json
[
  {"action":"wait","until":"document.querySelector('button') !== null","timeout":3000},
  {"action":"tap","x":120,"y":240},
  {"action":"wait","ms":500},
  {"action":"mark","name":"opened"},
  {"action":"drag","points":[[120,480,0],[120,360,150],[120,240,300]]},
  {"action":"hold","x":120,"y":240,"ms":600},
  {"action":"key","key":"Enter"},
  {"action":"still","name":"result"}
]
```

```bash
review-kit play ./index.html -o ./session --steps steps.json
review-kit package ./request --play ./session
```

The defaults are `--size 390x844 --scale 3 --slow 4 --max-mb 45`. Scale sets the device pixel ratio. Slow sets Chrome's CPU throttling factor. Use `--no-touch-marks` to omit the rings drawn on the film. Stills use unique names with letters A–Z, digits, underscores or hyphens.

Open `README.md` in the new folder for marks, `film.mp4` (silent, 30 fps, below the decimal MB limit), `first-10s.mp4` and `stills/`. The log records seconds from navigation, console messages, errors, failed and outside requests by number, bytes loaded and first picture time. `MANIFEST.json` lists file sizes and hashes. Page errors and wait timeouts return 1 and keep the recording with the reason at the top. Check visible page content before sharing. The package copies the whole folder into `play/`.

### Series: a set of recorder films for a reader

A car recorder writes one drive as many short files. `series` puts them in time order, makes films and stills a person or a model can read, and writes down how the pieces fit:

```bash
review-kit series ./recorder-files -o ./reader --join --still 20010101-000100.mp4@12.5
```

The start time comes from the file name (`--name-time`, default `YYYYMMDD-HHMMSS` anywhere in the name), else from the film's creation time; a file with neither is refused by name. The new folder, which appears only when complete, holds:

- `README.md` for the reader and `MANIFEST.json` (size and SHA256 of every output, source SHA256 and base names, settings, tool version), written last.
- `borders.csv` / `borders.json`: each file against the one before, with the gap in seconds and `NEAR` (within 2 s), `GAP` or `OVERLAP`, and the groups of `NEAR` files. `NEAR` is a likely join, never a proven one. Files with identical content are listed once.
- `films/`: one MP4 per source file, or one per `NEAR` group with `--join`, each under `--max-mb` (decimal, default 95), capped by `--height` (1080) and `--fps` (30). `map.csv` gives the source file and second for every second of every film.
- `jumps.csv`: places where one frame differs from the next far more than the frames around it do. These are candidate cuts, not findings.
- `sheets/`: a labelled still every `--every` seconds (2), three across 1600 px and at most 12 a sheet. `stills/`: full-size frames asked for with `--still FILE@SECONDS`.
- `tags.csv`, when the films carry tags or a text track (a position, for example): every value by time.

**Sound, container tags and text printed on the picture are kept by default.** Ask for removal: `--drop-audio`, `--strip-metadata` (tags and position or text tracks, including `tags.csv`), and `--cover x,y,w,h` (fractions of the picture, repeatable; a solid box burnt into films, sheets and stills). A box covers the picture only. Faces and number plates are not searched for. No written file contains an absolute path or the machine's user or host name; tag values that do are left out.

Give one camera's files at a time (two cameras show as `OVERLAP`). Binary data tracks are reported but not decoded. The same function is importable as `review_kit.series.build(inputs, output, ...)`.

`prep_video.py` itself is unchanged unless you pass `--relative-paths`, which keeps absolute paths, user and host names (and source tags) out of its manifest and README.

### Sheet: a picture PDF to read instead of a film

`sheet` makes one small PDF for each film: the file name, length and size, then a grid of pictures with the time under each and the subtitle line of that moment.

```bash
review-kit sheet ./films -o ./sheets --jobs 4
review-kit sheet talk.mp4 -o ./sheets --at 12.5,40,01:02.5
review-kit sheet drive.mp4 -o ./sheets --every 30 --crop-note boxes.txt
review-kit sheet ./films --topic "The same door" --pick moments.txt -o ./sheets
```

**Which pictures.** By default, a picture at each scene change (FFmpeg's scene score of at least `--scene`, 0.3), no two closer than `--min-gap` (2 s) and never more than `--max-gap` (10 s) without one, and at least three a film where it has the frames. Over `--max-pictures` (24), the pictures spread over the film stay. `--every N` takes one every N seconds (also held to `--max-pictures`, and it says so); `--at` takes exactly the times you name. Times are seconds, `mm:ss.s` or `h:mm:ss.s`, as a player shows them.

**Page.** `--grid` is columns x rows (default `2x3`). A `.srt` or `.vtt` with the film's base name beside it supplies the subtitle of each moment (UTF-8 or UTF-16; a file that is neither is read as CP949, and that is printed). At most three lines are shown; a longer one ends in `...`. HDR films are not tone-mapped, so their pictures can look pale.

**Text and fonts.** Titles, times and subtitles are drawn into the page as pictures, so a reader needs no font. Drawing needs a font file on the machine that makes the PDF:

- Without `--font`, a system font that has every character is used: AppleGothic or Arial Unicode on macOS, Malgun Gothic on Windows, Nanum Gothic (Debian/Ubuntu: `apt install fonts-nanum`) or DejaVu on Linux. DejaVu has no Korean.
- With `--font FILE`, FFmpeg's `drawtext` filter draws with it when your FFmpeg has that filter (Homebrew's `ffmpeg` formula does not). Without the filter, the font must have TrueType outlines (`.ttf`; many `.otf` and Noto CJK `.ttc` files do not), and text that needs shaping (Arabic, Hebrew, combining marks) is refused.

A character the font cannot draw is an error that names it. Nothing is drawn as a blank or a box: that film gets no PDF, the other films go on.

**Size.** A PDF stays within `--max-mb` (decimal, default 5): JPEG quality is lowered first, then pictures are left out, and either is printed.

**Covering.** `--crop-note FILE` lists areas to cover with a plain black box before a picture goes in, one `time x y w h` a line, with x y w h as fractions of the picture (`12.5 0.40 0.62 0.15 0.08`). A line applies to pictures within 0.5 s of its time, in every film of the run; a line that met no picture is warned about. Make the PDF once, read the times under the pictures, then write the note. Nothing is searched for: plates and faces you did not list stay visible, as do other pictures of the same thing.

**Folders.** Films are read where they lie and are never changed or moved; everything is written into `-o`, which may be on another disk. `MANIFEST.json` there records each film's size and SHA256, the settings and the time of every picture, and `README.md` lists the PDFs. A later run skips a film whose PDF, film, subtitle and settings are unchanged. A film that cannot be read is listed as not done, the rest go on, and the exit status is 1. `--jobs` (2) films are worked on at once.

**Topic.** `--topic TITLE --pick LIST` makes one PDF, two columns, of moments from many films in the order of the list, with the film's name under each. A line is `film time note`:

```text
# film time note
door-a.mp4 00:12 before the change
"door b.mp4" 41.5 after it
```

A film is one of the films given on the command line (by name, with or without the suffix), else a path from the list's folder. A line that cannot be used stops the run, so that no comparison is silently short.

The same function is importable as `review_kit.sheet.build(inputs, output, ...)`.

### Round: collect findings and ask for a second look

Start with local pictures or a film. Give each reviewer their own `request-NAME.md` and the files in `material/`. Keep `round.json` with the organizer. Use `blind` for first impressions without context, `motion` for timing, `picture` for visibility, `sound` for audio, `rules` for expectations, `compare` for two versions or `again` for willingness to continue.

```bash
review-kit round new review --title "First screen" --context "Check the new menu" \
  --material menu.png --reviewer A:blind B:picture
review-kit round add review --reviewer A a.md
review-kit round add review --reviewer B b.md
review-kit round same review 1 2
review-kit round set review 1 fix --note "Raised contrast" --after updated.png
review-kit round sheet review
review-kit round again review
review-kit round status review
review-kit round summary review
```

Fill in the five columns in the request, for example `| menu.png | Dim label | big | Raise contrast | seen |`. Use a picture name or a time such as `00:12` in a single film. The round keeps answers and reports unread lines. Joined numbers share a decision. Give a reason for `later` or `no`. Only `sheet` needs FFmpeg. It writes numbered before/after pairs. Give each reviewer their own `again-NAME.md` with the pictures it links to. Status returns 1 for undecided blockers or big findings and fixes missing pictures, 0 when clear. Summary prints to the terminal. Add `--lang ko` to `new` for Korean. Use public file names and aliases. Local paths and machine details in text are masked. Media files are copied as supplied.

### Configure a profile

Profiles are plain `KEY=VALUE` files at `~/.config/review-kit/<profile>.env`. Select one with `review-kit --profile <profile> ...` or `REVIEW_KIT_PROFILE`. Credentials can be supplied in environment variables. The optional `SUPABASE_ENV_FILE` and `S3_ENV_FILE` settings import a separate existing env file; no shell is evaluated. Values from the imported file sit below the profile, which sits below process environment variables.

Supabase profile (placeholders only):

```ini
BACKEND=supabase
SUPABASE_BUCKET=<PRIVATE_BUCKET>
SUPABASE_ENV_FILE=/path/to/existing/supabase-credentials.env
```

The referenced credentials file provides `SUPABASE_URL` and `SUPABASE_SECRET_KEY` (or `SUPABASE_SERVICE_KEY`). Keep profile and credential files outside the repository and restrict their permissions. The Supabase API URL and bucket are profile settings.

Generic S3-compatible profile:

```ini
BACKEND=s3
S3_ENDPOINT=<HTTPS_ENDPOINT>
S3_REGION=<PROVIDER_REGION>
S3_BUCKET=<PRIVATE_BUCKET>
S3_ACCESS_KEY_ID=<ACCESS_KEY_ID>
S3_SECRET_ACCESS_KEY=<SECRET_ACCESS_KEY>
S3_ADDRESSING_STYLE=path
```

`S3_ENDPOINT` is the service endpoint, and `S3_REGION` is its SigV4 region. `S3_ADDRESSING_STYLE` accepts `path` or `virtual`; the default is `path`.

Cloudflare R2 with an existing secret file:

```ini
BACKEND=s3
S3_ENV_FILE=/path/to/existing/r2-credentials.env
```

The referenced file may use the usual `S3_*` names or Cloudflare's `R2_*` names (`R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`, `R2_ENDPOINT`). `R2_*` names map onto the matching `S3_*` settings; when `R2_ENDPOINT` is missing or still a template such as `https://<account_id>.r2.cloudflarestorage.com`, the endpoint is derived from `R2_ACCOUNT_ID`. R2 imports default to `S3_REGION=auto` and path-style addressing.

| Provider | Endpoint and region settings | Addressing |
|---|---|---|
| Cloudflare R2 | Set `S3_ENDPOINT=<R2_ACCOUNT_ENDPOINT_URL>` and `S3_REGION=auto`. | `path` works with the R2 S3 API. |
| Oracle Cloud Infrastructure Object Storage | Set `S3_ENDPOINT=<OCI_S3_COMPATIBILITY_ENDPOINT>` and `S3_REGION` to the same OCI region identifier included in that endpoint. | The namespace endpoint uses `path`; OCI also offers a virtual-host compatibility endpoint. |
| NAVER Cloud Platform Object Storage | Set `S3_ENDPOINT=<NCP_REGIONAL_OBJECT_STORAGE_ENDPOINT>` and use the matching region name (`kr-standard`, `us-standard`, `sg-standard`, `jp-standard`, or `de-standard`). | Start with `path`. |

The S3 client signs requests with SigV4 and can create signed GET links. R2 is covered by the live check in this project; OCI and NCP settings are documented but have not been live-tested here.

Provider endpoint references: [Cloudflare R2 S3 compatibility](https://developers.cloudflare.com/r2/api/s3/api/), [OCI S3 compatibility](https://docs.oracle.com/en-us/iaas/Content/Object/Tasks/s3compatibleapi.htm), and [NAVER Cloud Object Storage endpoints](https://api.ncloud-docs.com/docs/en/storage-objectstorage).

### Share, read INDEX, and clean up

The caller may search Google Drive and pass a JSON map of relative paths to existing Drive URLs. `review-kit` does not access Drive. A mapped file is linked directly and is not uploaded. Files missing from the map are uploaded to the selected storage backend. If every file is mapped, only `INDEX.md` is uploaded. An optional folder URL appears at the top of INDEX.

```bash
review-kit --profile work share upload ./review-package pa-review-123 \
  --days 7 \
  --drive-manifest ./drive-manifest.json \
  --drive-folder-url "<DRIVE_FOLDER_URL>"
```

Example manifest shape:

```json
{
  "README_review_request.md": "<DRIVE_FILE_URL>",
  "stills/screen-01.png": "<DRIVE_FILE_URL>"
}
```

`INDEX.md` (and the machine-readable `MANIFEST.json`, below) lists each relative file, byte size, local SHA256, source (`drive` or `storage`), and link. It includes the expiry date and optional Drive folder link. The command prints a signed link to INDEX. Anyone who holds a signed link can read that file until the link expires; share the printed INDEX link only with the intended reviewer. Signed links expire after 1–7 days, but the stored objects do **not** expire or delete automatically.

```bash
review-kit status                 # storage use and tracked packages
review-kit ls [prefix]            # remote object keys
review-kit prune --dry-run        # preview oldest packages if above high water
review-kit prune                  # reduce usage to low water when over high water
review-kit resign pa-review-123   # refresh signed links without re-uploading files
review-kit done pa-review-123     # delete this package after review
```

`--backend supabase|s3|dropbox|drive` is a global option for commands that inspect or manage a backend. Put it before the command (`review-kit --backend s3 done pa-review-123`); `share upload` also accepts it after the prefix. Cleanup and re-sign commands verify the ledger's recorded backend before acting. Capacity pruning only considers tracked packages for the selected backend; records without a backend field use the selected backend for compatibility.

Expiry applies to links; it does not delete stored files. Retention is based on bucket capacity. `prune` does nothing at or below the high-water mark; above it, it removes the oldest tracked packages until usage reaches the low-water mark. Defaults are **900 MB high / 700 MB low** (decimal MB) for a 1 GB bucket. Set `PRUNE_HIGH_WATER_MB` and `PRUNE_LOW_WATER_MB` in the profile, or override them on the `prune` command. `share upload` runs this capacity check before uploading.

The ledger is JSON beside the selected profile by default (`<profile>.ledger.json`); set `LEDGER_PATH` to move it. Ledger writes are atomic. It records the exact storage objects and file hashes; `done` and `prune` only delete objects in those records, never Drive files or untracked bucket content. `status` warns above 800 MB. When a kept package's links expire, `resign` checks each stored object's SHA256 metadata against the ledger, signs fresh GET links, updates INDEX.md, and updates the expiry date without uploading unchanged package files. It preserves the original upload date used for oldest-first retention.

### MANIFEST.json and verify

`share upload` also writes and uploads `MANIFEST.json` next to `INDEX.md`, and `resign` refreshes it with the new links and expiry. INDEX.md links to it. It is the machine-readable twin of INDEX.md:

```json
{"schema": "review-kit-manifest/1", "package_id": "pa-review-123", "version": "1",
 "issue_id": "<ISSUE_ID or null>", "created_utc": "...", "expires_utc": "...",
 "files": [{"relative_path": "stills/screen-01.png", "bytes": 0, "sha256": "...",
            "source": "storage", "url": "<SIGNED_OR_DRIVE_LINK>"}]}
```

`--version` (default `1`) and `--issue` (default `null`) are free-form single-line strings: `review-kit share upload ./review-package pa-review-123 --issue <ISSUE_ID> --version 2`. `INDEX.md` and `MANIFEST.json` are generated, so the input folder may not contain `INDEX.md`, `MANIFEST.review-kit.json`, or a `MANIFEST.json` in the review-kit schema, and neither lists itself. A package that ships its own `MANIFEST.json` in another schema keeps it: that file is uploaded and listed as ordinary content, and review-kit's manifest goes beside it as `MANIFEST.review-kit.json` (pass that path to `verify`).

**The manifest is private material, like INDEX.md.** It carries the same signed links, so anyone who holds it can read the listed files until the links expire.

After downloading the files into a folder, the reviewer checks them with:

```bash
review-kit verify ./downloaded-package ./MANIFEST.json
```

It compares the size and SHA256 of every listed file, prints `MISSING`, `MISMATCH` and `EXTRA` lines plus their counts, and exits non-zero on any problem. `INDEX.md`, `MANIFEST.json` and `MANIFEST.review-kit.json` in the folder are not counted as extra. It needs no profile or network.

Upload refuses to overwrite any existing storage key unless its recorded SHA256 matches. Use a fresh prefix for each package; run `done` to remove an active package before reusing its prefix.

### Share to Google Drive with a real upload check

Drive for desktop shows a copied file at once, but it may still be uploading. `share` copies into the Drive mount, asks macOS File Provider (`fileproviderctl evaluate`) whether every file is uploaded, and falls back when the upload does not finish in time:

```bash
review-kit --profile work share ./pa-review-123 reviews/2026-11 --wait 10m
review-kit --profile work share ./clip.mp4 reviews/2026-11 --host drive-mac   # copy to another Mac over ssh/rsync
```

The routes are backends of the same share code, tried in this order:

1. **drive**: copy into `<drive_root>/<drive-dest>/<src name>`, then poll every `--interval` (15s) until every file reports `isUploaded = 1` and `isUploading = 0`, for at most `--wait` (10m). Success prints `route: drive` and the Drive path.
2. **dropbox**: on timeout or copy failure, `share upload` to `DROPBOX_REMOTE` with rclone (`copyto`, `link`). It prints `route: dropbox` and the INDEX link.
3. **supabase / s3**: when Dropbox fails, `share upload` to the storage backend with signed links: the global `--backend`, else the profile's `BACKEND`, else `supabase`. It prints `route: supabase` (or `s3`) and the INDEX link. Each route is tried once: with `BACKEND=dropbox` (or `drive`) there is no storage step.

`share` never overwrites a Drive file. When a file under `drive-dest` already holds other bytes, it stops before copying anything and does not fall back; choose another `drive-dest` or move the old file. A file with the same SHA256 is left as it is. Each file is written in a new private hidden folder beside its target and renamed into place when complete, so a failed copy leaves no partial file to block a retry. A symbolic link anywhere below the Drive root on the way to a file is refused too, so a copy cannot land outside Drive. Dropbox uploads refuse other bytes under an existing key in the same way; `resign` still rewrites `INDEX.md` and the manifest in place.

When rclone reports `path/insufficient_space`, the note says Dropbox is full, gives the `rclone about` usage, and lists the Dropbox packages that `share-gc --apply` would remove. Nothing is deleted; `share` goes on to the storage step.

Exit status is 0 when any route worked. The reason for each fallback goes to stderr as `note: ...`. Dropbox and storage packages are recorded in the profile ledger together with the Drive path of each file, so `status`, `done`, `prune`, `resign` and `ls` work on them, and `--backend dropbox` (or `drive`) works with every command. Rclone share links do not expire, so on Dropbox the INDEX expiry date is a review window only. Dotfiles (`.DS_Store` and similar) and hidden folders (`.git/` and similar) are never shared or listed.

#### Check upload state

```bash
review-kit drive-status ~/Library/CloudStorage/GoogleDrive-*/My\ Drive/reviews/pa-review-123
review-kit drive-status --host drive-mac --json reviews/pa-review-123
```

Each file prints `uploaded`, `uploading`, `not-uploaded` or `unknown` (for example a missing file, no `fileproviderctl`, or an unreachable host). The exit status is 0 only when every file is uploaded. Folders are expanded. Local paths are relative to the current directory. With `--host`, relative paths are relative to that host's `drive_root`.

#### Hosts

Host names, ssh targets and Drive roots come from `~/.config/review-kit/hosts.toml` (or `$REVIEW_KIT_CONFIG_DIR/hosts.toml`), never from the repository:

```toml
[local]                      # this Mac
drive_root = "~/Library/CloudStorage/GoogleDrive-<account>/My Drive"

[hosts.drive-mac]                  # a Mac that mounts Drive, reached with ssh
ssh = "you@drive-mac.local"
drive_root = "/Users/you/Library/CloudStorage/GoogleDrive-<account>/My Drive"
# fileproviderctl = "/usr/bin/fileproviderctl"   # optional
```

`ssh` runs with `BatchMode=yes`, so set up key authentication first. The mount host needs `fileproviderctl`, `shasum` and `rsync` (all ship with macOS). A remote `drive_root` may start with `~`; it is the remote `$HOME`. `local` is reserved for the default host, so `[hosts.local]` is refused: `--host local` (or no `--host`) uses `[local]` on this machine, or the profile's `DRIVE_MOUNT_DIR` when it is set, which may itself be an ssh target (below).

A profile that already sets `DRIVE_MOUNT_DIR` (as the earlier `deliver` command used it) keeps working without `hosts.toml`. When `--host` is not given, `DRIVE_MOUNT_DIR` is the Drive root and takes precedence over `[local]`. It may be a local path or an ssh target `[user@]host:/path`. `drive-dest` is optional, so `review-kit --profile work share ./pa-review-123` copies to `DRIVE_MOUNT_DIR/pa-review-123`, like `deliver` did. `DROPBOX_REMOTE`, `BACKEND`, `SUPABASE_BUCKET`, `SUPABASE_ENV_FILE` and `MIRO_ENV_FILE` are read as before.

#### share-gc

```bash
review-kit --profile work share-gc            # dry run: prints what it would remove
review-kit --profile work share-gc --apply    # deletes and appends to the log
```

`share-gc` deletes a Dropbox or Supabase/S3 package only when every one of its files is uploaded on Drive and has the recorded SHA256. A Drive file that is still uploading, edited, missing or on an unreachable host keeps its copies. After that it prunes any fallback backend above its capacity mark, oldest first (the `prune` rules; `PRUNE_HIGH_WATER_MB`/`PRUNE_LOW_WATER_MB`, or `DROPBOX_HIGH_WATER_MB`/`DROPBOX_LOW_WATER_MB` for Dropbox). Drive itself is never pruned. With `--apply`, every removal is appended as one JSON line to `~/.local/state/review-kit/share-gc.log` (set `SHARE_GC_LOG` to move it). A failed deletion exits 1. Run it on the machine that ran `share`, because it reads that machine's ledger.

```ini
# profile additions
DROPBOX_REMOTE=dropbox:review-share
# optional Dropbox capacity marks (MB); default to the PRUNE_* marks
DROPBOX_HIGH_WATER_MB=1500
DROPBOX_LOW_WATER_MB=1200
```

`import-ledger <file.json>` is a one-shot migration into the profile ledger:

- An older flat dots-share ledger (`{prefix: {uploaded, expires, bytes}}`) is tracked under the selected backend (`--backend` or `BACKEND`).
- The `deliveries.json` of the removed `deliver` command (`~/.local/state/review-kit/deliveries.json`) has its live Dropbox copies tracked under `dropbox`, using the profile's `DROPBOX_REMOTE`. Its storage copies were already in the ledger.

Their object keys were never recorded, so `done` and `prune` list them by prefix:

```bash
review-kit --profile work import-ledger ~/.local/state/review-kit/deliveries.json
```

This replaces the earlier `deliver`, `cleanup`, `drive-visible` and `deliveries` commands: use `share`, `share-gc`, `drive-status` and `status`.

### Board: Miro wireflow layouts

`review-kit board` lays out captures (Canva exports, game shots, references) on a Miro board from one declarative list file — the repeatable version of ad-hoc placement scripts. It uses only the Miro REST API and the Python standard library.

```ini
# profile additions
MIRO_ACCESS_TOKEN=<TOKEN>
# or keep the token in a separate env file:
MIRO_ENV_FILE=/path/to/miro-credentials.env
```

The token is never printed or logged. Rate-limit (HTTP 429) and server errors are retried with `Retry-After`/exponential backoff.

```bash
review-kit --profile work board place <BOARD_ID> ./wireflow.json
review-kit --profile work board place <BOARD_ID> ./wireflow.json --dry-run
review-kit --profile work board place <BOARD_ID> ./wireflow.json --prune
review-kit --profile work board inventory <BOARD_ID> [--frame <FRAME_ID>] [--json]
review-kit --profile work board comments <BOARD_ID>
```

List JSON shape:

```json
{
  "frame": {"title": "Wireflow v1", "position": "auto:right"},
  "columns": 3,
  "cell": {"width": 320, "padding": 24, "header": 48},
  "items": [
    {"key": "home", "image": "./shots/home.png", "caption": "Home",
     "source": "canva", "group": "core"},
    {"key": "game", "image": "https://example.test/game.png",
     "caption": "Game", "aspect": 1.78, "group": "core"},
    {"key": "ref-1", "image": "./refs/ref.png", "caption": "Reference",
     "source": "reference", "group": "refs"}
  ],
  "links": [{"from": "home", "to": "game", "label": "tap"}],
  "text_updates": {"<WIDGET_ID>": "replacement content"}
}
```

- `frame.position`: `{"x": N, "y": N}`, `"auto:right"` (right of the rightmost frame) or `"auto:below"` (below the lowest frame). Existing frame bounds are read first, so the new frame never overlaps.
- `items[].image`: a local file (PNG/JPEG/GIF/BMP/WebP — dimensions are sniffed for the grid) or an `https://` URL (a Canva export URL works; give `aspect` or `width`/`height` since remote size is unknown, default 4:3).
- `group` buckets items under a bold header row; `source` is a free-form tag shown in `inventory`.
- Captions are the Miro image title rendered under each image. Every created widget also carries a hidden `rk:` tag (image description / HTML comment) recording its key and source.

**Idempotent.** `place` records each key → widget id in `~/.local/state/review-kit/board-<BOARD_ID>.json` and embeds the key in the widget. Re-running updates positions, captions and text in place instead of duplicating; a widget deleted on Miro is recreated (PATCH → 404 → POST). Removing an item from the list leaves its widget alone unless `--prune`, which deletes dropped keys and their connectors.

`inventory` prints a markdown table (key / widget id / type / caption / links out / links in / source) so the reviewer doesn't need to spend their own API quota listing the board. Connector links are resolved from the board-level `/connectors` endpoint, so `--frame` still sees links whose endpoints are inside the frame.

`board comments` exists but only prints a pointer: comments are **not exposed by the Miro REST API** (the Miro REST introduction marks Comment CRUD unsupported). Collect reviewer comments with the Miro MCP comment tools (e.g. `comment_list_comments`) or in the board UI; the command exits with status 2.

### Site: review snapshot behind Cloudflare Access

`review-kit site` builds a static review site with [nimbus](https://github.com/cloudflare/nimbus) from hk, GitHub and git. The site is a **snapshot**: it is read once, every page shows the time it was read, and it is never kept in sync. Build a new one to refresh. The nimbus project lives in `site/` (pinned packages, `site/package-lock.json`); run it from a checkout of this repository, or pass `--site-dir` / set `REVIEW_KIT_SITE_DIR`.

```bash
npm ci --prefix site                     # once, with the Node version in site/.nvmrc

review-kit site build --kind fleet --out ./snap-fleet \
  --repo <OWNER>/<REPO> --repo <OWNER>/<REPO2> --git ~/work/<REPO>
review-kit site build --kind decisions --project <PROJECT> --out ./snap-decisions \
  --doc-prefix research/2026-11-04 --curated ./curated.json
review-kit site deploy ./snap-fleet      # wrangler deploy with site/wrangler.jsonc
review-kit site bundle ./snap-fleet --out ./snap-fleet-md
review-kit share ./snap-fleet-md reviews/snap-fleet   # readers who cannot pass Access
```

- `--kind fleet`: open hk tasks by project and state, open PRs with their hk tasks (`Mergewake-Task:` lines in the PR body) and CI, local branches with no PR, backlog by priority, and tasks whose state disagrees with their PRs (merged but still claimed, merged or open but still backlog).
- `--kind decisions`: open tasks that wait for the operator (an open hk decision request, `kind=decide`, or `waiting: operator` in the title or latest comment), each with its comment timeline, plus the hk documents under `--doc-prefix` or referenced by those tasks (`decision/` excluded).
- Reads are read-only: `handoffkeep tasks list/comments`, `doc list/get` (or `GET /v1/...` when `HANDOFFKEEP_URL` and `HANDOFFKEEP_TOKEN` are set), `gh pr list`, and local `git for-each-ref`/`rev-list`/`log` (no fetch). `--project` limits hk tasks to one project. `--save-data DIR` keeps the normalised inputs; `--from-data DIR` builds from saved inputs offline (the test fixtures in `fixtures/site/` use this form).
- `--curated curated.json` is optional: `summary` (markdown for the home page), `pages` (`slug`, `title`, `description`, `body`; ```` ```mermaid ```` fences become diagrams), and for `decisions` `items` keyed by task id or doc key (`status` `open|owner|done`, `ask`, `options`, `recommendation`, `latest`), `exclude_docs` and `doc_project`.
- Each build deletes the Astro caches (`site/.astro`, `site/node_modules/.astro`, `.vite`, `dist`) and the generated `site/src/content/docs/` first, then runs the production build; one build runs at a time (`site/.build.lock`). The output folder gets `snapshot.json`: schema, kind, project, snapshot time, inputs (no tokens), page list and counts. The build fails if any page lacks the snapshot banner.
- All hk, GitHub, git and curated text is treated as untrusted. MDX `{…}`, `<…>`, `import`/`export` lines, markdown links/images and `:::` blocks are escaped; fenced code is re-emitted inside a fence the generator chooses. `robots.txt` disallows everything.

`site deploy DIR` runs the pinned `wrangler deploy` with `site/wrangler.jsonc` (worker `hk-review`, custom domain `review.robinco.dev`, assets = `DIR`). It needs `CLOUDFLARE_API_TOKEN` in the environment and the account id from `CLOUDFLARE_ACCOUNT_ID` or an `account_id` key in the config; neither is committed. It **refuses to deploy** unless `workers_dev` and `preview_urls` are both literally `false` (top level and every `env.*` block), because a `*.workers.dev` or preview hostname would serve the snapshot without Cloudflare Access, and it refuses any route that is not the custom-domain route. The custom domain must also be the one `site/wrangler.jsonc` approves: the tool cannot tell an Access-protected domain from any other, so a config passed in by hand cannot point the snapshot at another hostname. It prints the URL and the version id. `--dry-run` checks the config and prints the plan without a token. `--wrangler-config` picks another config file; its route must still be the approved domain.

`site bundle DIR --out OUT` copies the markdown export: `llms.txt`, `llms-full.txt`, `pages/**.md` (one file per page, plus section `llms.txt`), `snapshot.json` and a short `README.md`. Links in every markdown file are rewritten to the bundle's own files, relative to the file that holds them. The folder is ready for `review-kit share`.

## Usage

```bash
python3 prep_video.py "/path/to/input.mp4" \
  --max-mb 95 --height 1080 --vkbps 5000 --max-seconds 120 \
  --audio-origin unknown --thumbnail-every 30 -o "./review_run_01"
```

The output directory must not already exist, including an empty directory. Its parent must exist. Omit `-o` for a new, uniquely named folder next to the input. Interrupted runs are not resumed; select a new output directory.

Defaults are at most 120 seconds per clip, maximum height 1080, 5000 kb/s video, 30 fps H.264/yuv420p, and AAC 96 kb/s if source audio exists. Smaller source videos are not upscaled. Portrait orientation is retained and output dimensions are even. Anamorphic input is normalized to square pixels.

### Color range and HDR

Output is always limited-range (`tv`) yuv420p. Color primaries, transfer, and matrix tags are carried through, never invented or overwritten. The range policy is decided before encoding and recorded under `color` in `manifest.json`:

- **Full range** (`yuvj*` pixel format or `color_range=pc`, e.g. iPhone screen recordings): pixels are converted by the scaler (0/255 → 16/235), then tagged `tv`. Previously these clips came out as `yuvj420p`/`pc` and failed validation.
- **Limited range** (`tv`): passed through, not converted twice.
- **Unspecified range** on YUV input: treated as limited, which is both the H.264/HEVC default and how FFmpeg's scaler interprets it. A NOTE is printed and the policy is recorded.
- **RGB input**: converted to limited-range YUV.
- **Conflicting tags** (for example `yuvj420p` with `color_range=tv`, or stream tags that disagree with the decoded first frame): rejected before any output folder is created.
- **HDR** (PQ/SMPTE 2084, HLG/ARIB STD-B67, or mastering-display/content-light/Dolby Vision side data): rejected before any output folder is created. Tone mapping is not implemented; export an SDR (BT.709) version first.

1080/5000 defaults help preserve small HUD text and provide bitrate for the extra pixels. Inspect a sample for legibility; a size limit cannot guarantee readable detail. Original low-resolution text cannot be recovered. For the former resolution/bitrate choice:

```bash
python3 prep_video.py input.mp4 --height 720 --vkbps 2500
```

## Strict size limits and compatibility

The positional input and `--max-mb`, `--height`, `--vkbps` options remain available.

- `--max-mb 95` means **strictly below 95,000,000 bytes**, using decimal MB.
- `--max-mib 95` means **strictly below 99,614,720 bytes**, using binary MiB.
- The two options are mutually exclusive; fractional caps are floored to whole bytes.
- A prior script interpreting `--max-mb` as `1024**2` bytes needs `--max-mib` to retain that byte budget.
- Duration is additionally capped at 120 seconds by default, making clips practical to review.
- Encoding retries are bounded: default 6 attempts per clip, minimum video bitrate 64 kb/s. Set `--attempts` and `--min-vkbps` explicitly to change them. Shorter clips are preferable to lowering bitrate until text becomes unreadable.
- `--timeout` limits each external process, default 600 seconds.

## Audio provenance

`--audio-origin` is a user declaration: `actual`, `reconstructed`, or `unknown` (default). It cannot prove that sound was played by a device. Use `reconstructed` for synthesized or reconstructed test audio. If no output audio stream exists, the segment is labeled `absent` regardless of the declared origin.

Only the first source audio stream is selected and transcoded. No audio is generated or reconstructed. Delayed audio and audio ending before the video are supported. AAC priming can move packet timestamps without moving audible onset. Inputs with video/container start timestamps differing by more than one frame plus 20 ms are rejected before output creation because that timeline layout is unsupported.

## Outputs and verification

- `part_000.mp4`, `part_001.mp4`, ...: independently decoded, size-checked clips.
- `manifest.json`: source metadata/SHA256, settings/tool versions, encoding commands/attempts, and per-clip time ranges, actual durations, dimensions, byte counts, audio origin, and SHA256.
- `segments.csv`: the same segment mapping in a compact UTF-8 BOM table.
- `REVIEW_README.md`: a human-readable timeline.
- Optional JPEGs every `--thumbnail-every N` seconds, with part/local/original timestamps in filenames and the manifest. No timestamps are burned over the video HUD.
- `DONE.txt`: written last, only after all checks and metadata/thumbnail creation succeed.

All planned intervals are contiguous `[start, end)` ranges. The final end is the source video duration. Equal-sized time intervals avoid a tiny last clip. Approximate original time is `original_start_seconds + local playback time`.

Re-encoding and 30 fps rounding are not frame-exact lossless cuts. Boundary frames can be repeated or excluded. Video duration must remain within two frames plus 20 ms of the plan; the MP4 container may run up to 150 ms longer due to AAC padding. Both video and container durations are recorded. This mapping supports review, not forensic or frame-accurate timecode certification.

Every accepted clip is checked for strict byte size, H.264/yuv420p/limited range/even dimensions, unchanged SDR color tags, 30 fps, duration, faststart box order, and full video/audio decoding. A verified temporary file is atomically linked to its final filename without overwriting an existing destination. The source hash is checked again at completion.

On failure, completed clips are retained with `status: failed` and `ERROR.txt`; no DONE is created. Validation errors list the observed `codec_name`/`pix_fmt`/`width`/`height`/`color_range` and the failed conditions; `manifest.json` keeps them under `diagnostics.failure`, along with the invocation (`diagnostics.argv`), the last FFmpeg command, and the tool paths. A hard interruption can leave `running` metadata or temporary files. Never treat a directory without DONE as complete. Keep metadata private when it contains source paths or source tags. The tool does not upload anything.

## Tests

```bash
PYTHONPYCACHEPREFIX=/tmp/prep_video_pycache python3 test_prep_video.py && python3 test_review_kit.py && python3 test_series.py && python3 test_drive_share.py && python3 test_site.py
```

On Windows or a different environment, choose a writable cache path or omit the environment assignment. Tests create tiny synthetic inputs and preserve results under `test_artifacts/`. Successful paths use real FFmpeg/ffprobe. Certain oversize, timeout, missing-tool, and validation-failure cases use explicit mocks. Tests cover audio/no audio, delayed/short audio, delayed-video rejection, odd dimensions, portrait, rotation 90, full/limited/unspecified color range (black/white pixel levels checked within ±3), a reproduction of the pre-fix full-range failure, HDR rejection, conflicting color tags, missing FFmpeg filters, one-frame clips, decimal/binary caps, strict size-cap and duration boundaries, silent inputs recorded as audio absent, Korean/space paths, collisions, bounded retries/floors, interruption without DONE, corrupted media, and final-metadata failure without DONE.

`test_review_kit.py` uses a fake backend and no network. It covers mixed Drive/storage INDEX rows, Drive-only packages, ledger cleanup, capacity-based oldest-first pruning, re-signing without package re-upload, `MANIFEST.json` content and refresh, `verify` OK/missing/mismatch/extra, safe object keys, and AWS-published SigV4 signatures.

`test_sheet.py` covers `sheet` on films made from FFmpeg's test sources, with a small font the test builds; CI runs it as part of `test_review_kit.py`. The drawtext test is skipped where FFmpeg lacks the filter. The PDFs are also opened by a second reader (pypdfium2 if installed, else macOS Quartz; on GitHub Actions the test installs a pinned pypdfium2 into a temporary folder).

`test_site.py` covers the site: MDX escaping (hostile strings and a seeded fuzz), page generation on the synthetic fixtures in `fixtures/site/`, the hk/gh/git readers with fake runners, the build orchestration with a fake Astro, the deploy guard (`workers_dev`/`preview_urls`, env blocks, custom domain, token) and the bundle. `SiteBuildTest` runs the real nimbus build and checks the built HTML; it needs `npm ci --prefix site` and `REVIEW_KIT_SITE_BUILD=1` (CI's `site` job).

`test_drive_share.py` uses fake `fileproviderctl`, `ssh`, `rsync` and `rclone` runners and no real Drive mount. It covers upload-state parsing, `--host` over ssh, the Drive and Dropbox backends, the Drive → Dropbox → storage fallback, and `share-gc` dry run, SHA256 matching and capacity pruning.

## License

MIT. See [LICENSE](LICENSE). `site/` starts from the nimbus starter template (MIT, Cloudflare) and carries its Inter font files (SIL Open Font License) for social cards; no other third-party code is vendored, and npm packages are installed from `site/package-lock.json`, not committed. FFmpeg/ffprobe are external runtime dependencies with their own licenses; they are not distributed here.
