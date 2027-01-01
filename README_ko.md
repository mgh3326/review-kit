# review-kit: 검토 자료 준비·패키지·공유

`prep_video.py`는 원본을 읽어서 검토용 H.264/AAC MP4 조각을 새 폴더에 만듭니다. Python 표준 라이브러리와 이미 설치된 `ffmpeg`, `ffprobe`만 사용합니다. 설치·외부 업로드·원본 덮어쓰기는 하지 않습니다. 기존 `prep_video.py`를 교체하지 말고 이 파일을 별도 위치에서 실행하세요.

```bash
# 선택: 패키지로 설치하면 prep-video 명령이 PATH에 생깁니다.
python3 -m pip install .
prep-video --help
review-kit --help
```

## 검토 자료 흐름

전체 흐름은 **준비 → 패키지 구성 → 공유 → 검수자가 INDEX.md 확인 → done으로 삭제**입니다. 기존 `prep_video.py`와 `prep-video` 명령, 출력 형식은 그대로 사용할 수 있습니다.

### 패키지 구성

영상은 기존 분할 도구로 바로 준비하거나, `review-kit package`로 영상 조각·스틸 이미지·검수 요청 안내를 한 폴더에 모을 수 있습니다.

```bash
review-kit package ./review-package \
  --video ./recording.mp4 \
  --still ./screenshots/screen-01.png \
  --title "변경 사항 검수" \
  --context "검토할 동작과 변경 내용을 적습니다." \
  --check "화면에 보이는 상태와 문구를 확인해 주세요." \
  --check "녹화된 흐름에서 회귀가 있는지 확인해 주세요."
```

패키지에는 `README_review_request.md`, `videos/`의 검증된 분할 결과, `stills/`의 이미지가 들어갑니다. 영상 조각은 기본적으로 파일마다 **십진 45 MB 미만**으로 만듭니다. `--max-mb`로 변경할 수 있습니다. 동영상 패키징에는 FFmpeg/ffprobe가 필요하고, 출력 폴더는 미리 존재하면 안 됩니다. 영상 변환 manifest에는 원본 경로와 ffprobe 메타데이터가 포함되므로 공유 전에 패키지 내용을 확인하세요.

### play: 휴대폰 화면에서 페이지 조작 녹화

로컬 HTML 파일이나 HTTP(S) 주소를 지정합니다. Chrome 또는 Chromium과 libx264를 지원하는 FFmpeg가 필요합니다. 브라우저를 찾지 못하면 `--chrome PATH`나 `CHROME`으로 지정하세요. 실행할 때마다 빈 임시 프로필을 만듭니다. 대기 조건은 페이지에서 자바스크립트로 실행하므로 신뢰할 수 있는 스크립트를 사용하세요.

아래 배열을 `steps.json`으로 저장하세요. 좌표는 왼쪽 위를 기준으로 한 CSS 픽셀이고 시간 단위는 밀리초입니다. 드래그 지점은 `[x,y,경과시간]` 순서이며 0부터 시작합니다. 조건이 참이 될 때까지 기본 5000밀리초 동안 확인합니다.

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

기본값은 `--size 390x844 --scale 3 --slow 4 --max-mb 45`입니다. scale은 기기 픽셀 비율이고 slow는 CPU 감속 배수입니다. `--no-touch-marks`로 영상의 터치 표시를 끌 수 있습니다. 스틸 이름에는 영문자, 숫자, 밑줄, 붙임표를 쓰고 중복을 피하세요.

새 폴더의 `README.md`에서 표시한 시점과 `film.mp4`(무음, 초당 30장, 지정한 십진 MB 미만), `first-10s.mp4`, `stills/`를 확인하세요. `log.json`에는 탐색 시작부터 초 단위로 기록한 시각, 콘솔 메시지, 오류, 실패한 요청과 외부 요청의 번호, 전송 바이트 수, 첫 화면까지 걸린 시간이 들어갑니다. `MANIFEST.json`에는 파일 크기와 해시가 들어갑니다. 페이지 오류나 대기 시간 초과 시 종료 코드 1을 반환하고 폴더를 보존하며 안내문 맨 위에 이유를 적습니다. 공유 전에 화면에 보이는 내용을 확인하세요. 패키지는 전체 폴더를 `play/`에 복사합니다.

### series: 블랙박스 영상 묶음을 읽는 사람에게 넘기기

블랙박스는 한 번의 주행을 짧은 파일 여러 개로 남깁니다. `series`는 이를 시간순으로 정리해, 사람이나 모델이 읽을 영상·스틸과 조각이 어떻게 이어지는지를 새 폴더에 만듭니다.

```bash
review-kit series ./recorder-files -o ./reader --join --still 20010101-000100.mp4@12.5
```

시작 시각은 파일 이름(`--name-time`, 기본 `YYYYMMDD-HHMMSS`가 이름 어디에든 있으면 됨)에서, 없으면 영상의 creation_time에서 가져옵니다. 둘 다 없으면 그 파일 이름을 알리고 거부합니다. 출력 폴더는 완성됐을 때만 나타나며 다음을 담습니다.

- 읽는 사람용 `README.md`(영어)와 `MANIFEST.json`(모든 출력의 크기·SHA256, 원본 SHA256과 파일 이름, 설정, 도구 버전). 마지막에 씁니다.
- `borders.csv`/`borders.json`: 앞 파일과의 간격(초)과 `NEAR`(2초 이내)·`GAP`·`OVERLAP`, 그리고 `NEAR` 묶음. `NEAR`는 이어질 가능성이 높다는 뜻이지 증명이 아닙니다. 내용이 같은 파일은 한 번만 올립니다.
- `films/`: 원본당 MP4 하나, `--join`이면 `NEAR` 묶음당 하나. 각각 `--max-mb`(십진, 기본 95) 미만이고 `--height`(1080)·`--fps`(30)를 넘지 않습니다. `map.csv`는 모든 출력의 매 초가 어느 원본의 몇 초인지 알려 줍니다.
- `jumps.csv`: 주변 프레임보다 훨씬 크게 달라지는 지점입니다. 장면 끊김 **후보**일 뿐입니다.
- `sheets/`: `--every`초(기본 2)마다 라벨이 붙은 스틸. 1600 px에 한 줄 3장, 한 장에 최대 12장. `stills/`: `--still 파일@초`로 요청한 원본 크기 프레임.
- `tags.csv`: 영상에 태그나 텍스트 트랙(예: 위치)이 있으면 모든 값을 시간순으로 적습니다.

**소리, 컨테이너 태그, 화면에 찍힌 글자는 기본으로 남깁니다.** 빼려면 `--drop-audio`, `--strip-metadata`(태그와 위치·텍스트 트랙, `tags.csv` 포함), `--cover x,y,w,h`(화면 비율, 반복 가능. 영상·시트·스틸에 단색 상자를 새겨 넣음)를 씁니다. 상자는 화면만 가립니다. 얼굴과 번호판은 찾지 않습니다. 어떤 출력 파일에도 절대 경로나 이 기기의 사용자·호스트 이름을 쓰지 않으며, 그런 값이 든 태그는 뺍니다.

카메라 한 대의 파일을 한 번에 넘기세요(두 대를 섞으면 `OVERLAP`으로 나옵니다). 이진 데이터 트랙은 있다고만 알리고 해석하지 않습니다. `review_kit.series.build(inputs, output, ...)`로 가져다 쓸 수도 있습니다.

`prep_video.py`는 `--relative-paths`를 주지 않으면 그대로입니다. 주면 manifest와 README에 절대 경로·사용자·호스트 이름(과 원본 태그)을 쓰지 않습니다.

### sheet: 영상 대신 읽는 사진 PDF

`sheet`는 영상 하나당 작은 PDF 하나를 만듭니다. 파일 이름·길이·크기를 적고, 그 아래에 사진을 격자로 놓습니다. 사진마다 아래에 시각과 그 순간의 자막 한 줄을 적습니다.

```bash
review-kit sheet ./films -o ./sheets --jobs 4
review-kit sheet talk.mp4 -o ./sheets --at 12.5,40,01:02.5
review-kit sheet drive.mp4 -o ./sheets --every 30 --crop-note boxes.txt
review-kit sheet ./films --topic "같은 문" --pick moments.txt -o ./sheets
```

**어떤 장면을 담나.** 기본은 장면이 바뀌는 곳(FFmpeg의 scene 점수가 `--scene` 0.3 이상)입니다. 사진 사이는 `--min-gap`(2초)보다 가깝지 않고 `--max-gap`(10초)보다 벌어지지 않으며, 프레임이 있으면 영상당 최소 3장입니다. `--max-pictures`(24)를 넘으면 영상 전체에 고르게 남깁니다. `--every N`은 N초마다 한 장(역시 `--max-pictures`까지이고, 넘치면 알려 줍니다), `--at`은 지정한 시각만 담습니다. 시각은 초, `mm:ss.s`, `h:mm:ss.s`이며 재생기에 보이는 시각입니다.

**페이지.** `--grid`는 열 x 행(기본 `2x3`)입니다. 영상과 이름(확장자 제외)이 같은 `.srt`·`.vtt`가 옆에 있으면 그 순간의 자막을 씁니다(UTF-8·UTF-16, 둘 다 아니면 CP949로 읽고 그 사실을 알립니다). 자막은 최대 3줄이며 더 길면 `...`로 끝납니다. HDR 영상은 톤 매핑을 하지 않아 사진이 옅게 보일 수 있습니다.

**글자와 글꼴.** 제목·시각·자막은 그림으로 그려 넣으므로 읽는 쪽에는 글꼴이 필요 없습니다. PDF를 만드는 기기에는 글꼴 파일이 있어야 합니다.

- `--font`가 없으면 모든 글자를 가진 시스템 글꼴을 씁니다: macOS는 AppleGothic·Arial Unicode, Windows는 맑은 고딕, Linux는 나눔고딕(Debian/Ubuntu: `apt install fonts-nanum`)·DejaVu. DejaVu에는 한글이 없습니다.
- `--font FILE`을 주면, FFmpeg에 `drawtext` 필터가 있을 때 그 필터로 그립니다(Homebrew의 `ffmpeg`에는 없습니다). 필터가 없으면 TrueType 윤곽선 글꼴(`.ttf`)이어야 하고(많은 `.otf`와 Noto CJK `.ttc`는 아닙니다), 글자 모양 조합이 필요한 글(아랍어·히브리어·결합 문자)은 거부합니다.

글꼴에 없는 글자는 그 글자를 알려 주는 오류입니다. 빈칸이나 네모로 그리지 않습니다. 해당 영상은 PDF를 만들지 않고 나머지는 계속합니다.

**크기.** PDF는 `--max-mb`(십진, 기본 5)를 넘지 않습니다. 먼저 JPEG 품질을 낮추고, 그래도 넘으면 사진을 뺍니다. 어느 쪽이든 출력으로 알립니다.

**가리기.** `--crop-note FILE`에 `time x y w h`를 한 줄씩 적으면 사진을 넣기 전에 검은 상자로 가립니다. x y w h는 화면 비율입니다(`12.5 0.40 0.62 0.15 0.08`). 한 줄은 그 시각에서 0.5초 안의 사진에 적용되고, 실행한 모든 영상에 적용됩니다. 어느 사진에도 닿지 않은 줄은 경고합니다. PDF를 한 번 만들어 사진 아래 시각을 확인한 뒤 적으세요. 자동 검색은 하지 않습니다. 적지 않은 번호판과 얼굴, 같은 대상이 찍힌 다른 사진은 그대로 보입니다.

**폴더.** 영상은 있는 자리에서 읽기만 하며 고치거나 옮기지 않습니다. 쓰는 곳은 `-o`뿐이고 다른 디스크여도 됩니다. 그 폴더의 `MANIFEST.json`에는 영상별 크기·SHA256, 설정, 사진 시각이, `README.md`에는 PDF 목록이 남습니다. 다음 실행에서 PDF·영상·자막·설정이 그대로인 영상은 건너뜁니다. 읽지 못하는 영상은 못 한 것으로 적고 나머지를 계속하며 종료 코드는 1입니다. `--jobs`(기본 2)개 영상을 동시에 처리합니다.

**주제별 모음.** `--topic 제목 --pick 목록`은 여러 영상에서 고른 순간을 목록 순서대로 두 열 PDF 하나에 담고, 사진마다 영상 이름을 적습니다. 한 줄은 `영상 시각 메모`입니다.

```text
# film time note
door-a.mp4 00:12 바꾸기 전
"door b.mp4" 41.5 바꾼 뒤
```

영상은 명령줄에 준 영상의 이름(확장자는 빼도 됩니다)이거나, 목록 파일 폴더 기준의 경로입니다. 쓸 수 없는 줄이 있으면 비교가 몰래 빠지지 않도록 실행을 멈춥니다.

`review_kit.sheet.build(inputs, output, ...)`로 가져다 쓸 수도 있습니다.

### round: 의견을 모으고 수정 결과를 다시 보여 주기

사진이나 영상으로 검토를 시작하세요. 검토자에게는 각자 받을 `request-이름.md`와 `material/` 폴더를 건네고, 진행자는 `round.json`을 보관하세요. 배경 설명 없이 첫인상을 물을 때는 `blind`를 고르세요. 움직임은 `motion`, 화면은 `picture`, 소리는 `sound`, 규칙은 `rules`, 두 버전의 차이는 `compare`, 계속하고 싶은지는 `again`으로 물어볼 수 있습니다.

```bash
review-kit round new review --lang ko --title "첫 화면" --context "바뀐 메뉴를 살펴봐 주세요" \
  --material menu.png --reviewer A:blind B:picture
review-kit round add review --reviewer A a.md
review-kit round add review --reviewer B b.md
review-kit round same review 1 2
review-kit round set review 1 fix --note "글자를 더 진하게 표시" --after updated.png
review-kit round sheet review
review-kit round again review
review-kit round status review
review-kit round summary review
```

요청서의 표에 `| menu.png | 글자가 흐림 | 큼 | 글자를 더 진하게 | 확인 |`처럼 한 줄씩 적으세요. 위치는 사진 이름이나 영상 한 편의 재생 시간(예: `00:12`)으로 표시하세요. 답변은 그대로 보관하고 읽지 못한 줄은 따로 보여 줍니다. 같은 문제로 묶으면 한 번에 처리할 수 있습니다. 미루거나(`later`) 고치지 않을 때는(`no`) 이유를 적어 주세요. `sheet`를 실행하면 문제 번호와 함께 수정 전후 사진을 나란히 보여 주는 파일이 생깁니다. 이때만 FFmpeg가 필요합니다. 각 검토자에게 `again-이름.md`와 거기에 나온 사진을 건네세요. 진행을 막거나 큰 문제에 아직 결정을 내리지 않았거나 고친 뒤 사진이 빠졌으면 `status`가 1을, 모두 처리했으면 0을 반환합니다. `summary`는 터미널에 요약을 보여 줍니다. 공개해도 되는 파일 이름과 별칭을 쓰세요. 글에 나온 로컬 경로와 컴퓨터 정보는 가리며, 사진과 영상은 원본 그대로 복사합니다.

### 프로필과 저장소 설정

프로필은 `~/.config/review-kit/<프로필>.env`의 `KEY=VALUE` 형식 파일입니다. `review-kit --profile <프로필> ...` 또는 `REVIEW_KIT_PROFILE`로 선택합니다. 환경 변수로 값과 자격 증명을 지정할 수도 있습니다. `SUPABASE_ENV_FILE`과 `S3_ENV_FILE`은 기존 별도 env 파일을 읽으며 셸 명령을 실행하지 않습니다. 우선순위는 가져온 파일 < 프로필 < 프로세스 환경 변수입니다.

Supabase 프로필 예시(자리표시자):

```ini
BACKEND=supabase
SUPABASE_BUCKET=<PRIVATE_BUCKET>
SUPABASE_ENV_FILE=/path/to/existing/supabase-credentials.env
```

참조하는 파일에 `SUPABASE_URL`과 `SUPABASE_SECRET_KEY`(또는 `SUPABASE_SERVICE_KEY`)를 둡니다. 설정·자격 증명 파일은 저장소 외부에 보관하고 접근 권한을 제한하세요.

일반 S3 호환 프로필:

```ini
BACKEND=s3
S3_ENDPOINT=<HTTPS_ENDPOINT>
S3_REGION=<PROVIDER_REGION>
S3_BUCKET=<PRIVATE_BUCKET>
S3_ACCESS_KEY_ID=<ACCESS_KEY_ID>
S3_SECRET_ACCESS_KEY=<SECRET_ACCESS_KEY>
S3_ADDRESSING_STYLE=path
```

`S3_ENDPOINT`는 서비스 엔드포인트, `S3_REGION`은 SigV4 리전입니다. 주소 방식은 `path` 또는 `virtual`이며 기본값은 `path`입니다.

기존 시크릿 파일을 쓰는 Cloudflare R2 예시:

```ini
BACKEND=s3
S3_ENV_FILE=/path/to/existing/r2-credentials.env
```

참조 파일에는 일반 `S3_*` 이름 또는 Cloudflare의 `R2_*` 이름(`R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`, `R2_ENDPOINT`)을 둘 수 있습니다. `R2_*` 이름은 대응하는 `S3_*` 설정으로 변환되며, `R2_ENDPOINT`가 없거나 `https://<account_id>.r2.cloudflarestorage.com` 같은 템플릿이면 `R2_ACCOUNT_ID`로 엔드포인트를 만듭니다. R2를 가져올 때는 `S3_REGION=auto`와 path 주소 방식이 기본값입니다.

| 제공자 | 엔드포인트·리전 설정 | 주소 방식 |
|---|---|---|
| Cloudflare R2 | `S3_ENDPOINT=<R2_ACCOUNT_ENDPOINT_URL>`, 리전 `auto` | `path` 지원 |
| Oracle Cloud Infrastructure Object Storage | `S3_ENDPOINT=<OCI_S3_COMPATIBILITY_ENDPOINT>`; `S3_REGION`은 엔드포인트에 포함된 OCI 리전 식별자와 동일 | 네임스페이스 엔드포인트는 `path`; OCI의 virtual-host 호환 엔드포인트도 선택 가능 |
| NAVER Cloud Platform Object Storage | `S3_ENDPOINT=<NCP_REGIONAL_OBJECT_STORAGE_ENDPOINT>`; `S3_REGION`은 선택한 지역 코드. 현재 문서의 region name: `kr-standard`, `us-standard`, `sg-standard`, `jp-standard`, `de-standard` | 우선 `path` 사용 |

S3 클라이언트는 SigV4 요청과 서명된 GET 링크를 지원합니다. R2는 이 저장소에서 실제 왕복 확인을 합니다. OCI와 NCP는 설정을 문서화했으며 실제 연결 검증은 하지 않았습니다.

공식 엔드포인트 문서: [Cloudflare R2 S3 호환성](https://developers.cloudflare.com/r2/api/s3/api/), [OCI S3 호환성](https://docs.oracle.com/en-us/iaas/Content/Object/Tasks/s3compatibleapi.htm), [NAVER Cloud Object Storage 리전별 엔드포인트](https://api.ncloud-docs.com/docs/en/storage-objectstorage).

### Drive 우선 공유, 보관, 재서명

호출 측에서 Drive 검색을 수행하고 상대 경로와 기존 Drive URL의 매핑 JSON을 전달할 수 있습니다. `review-kit`은 Drive에 연결하지 않습니다. 매핑에 있는 파일은 업로드하지 않고 Drive URL로 연결하며, 없는 파일만 선택한 저장소로 업로드합니다. 폴더의 모든 파일이 매핑되어 있으면 `INDEX.md`만 업로드합니다. 폴더 단위 링크는 INDEX 맨 위에 선택적으로 넣을 수 있습니다.

```bash
review-kit --profile work share upload ./review-package pa-review-123 \
  --days 7 \
  --drive-manifest ./drive-manifest.json \
  --drive-folder-url "<DRIVE_FOLDER_URL>"
```

매니페스트 형식:

```json
{
  "README_review_request.md": "<DRIVE_FILE_URL>",
  "stills/screen-01.png": "<DRIVE_FILE_URL>"
}
```

`INDEX.md`에는 상대 파일 경로, 바이트 크기, 로컬 SHA256, 출처(`drive` 또는 `storage`), 링크와 만료 날짜가 들어갑니다. 명령은 INDEX의 서명된 링크를 출력합니다. 링크를 가진 사람은 유효 기간 동안 파일을 읽을 수 있으므로 지정된 검수자에게만 전달하세요. 서명 링크 유효 기간은 1~7일이며, 만료되어도 저장 파일은 자동 삭제되지 않습니다.

```bash
review-kit status                       # 저장소 사용량 및 패키지 상태
review-kit ls [prefix]                  # 원격 객체 목록
review-kit prune --dry-run              # 용량 초과 시 삭제 대상 미리보기
review-kit prune                        # high-water 초과 시 오래된 패키지 삭제
review-kit resign pa-review-123         # 파일 재업로드 없이 링크와 INDEX 갱신
review-kit done pa-review-123           # 검수 종료 후 명시적으로 삭제
```

`--backend supabase|s3|dropbox|drive`는 저장소를 조회하거나 관리하는 명령의 전역 옵션입니다. 명령 앞에 둡니다(`review-kit --backend s3 done pa-review-123`). `share upload`은 prefix 뒤에 두는 기존 위치도 지원합니다. 삭제와 재서명은 실행 전 원장의 저장소 종류를 확인합니다. 용량 정리는 선택한 저장소에 기록된 패키지만 대상으로 하며, backend 필드가 없는 기존 원장 기록은 현재 선택한 저장소로 처리합니다.

보관 기준은 링크 만료가 아니라 저장소 용량입니다. `prune`은 전체 사용량이 high-water 이하일 때는 삭제하지 않습니다. 초과하면 업로드가 가장 오래된 추적 패키지부터 low-water까지 지웁니다. 기본값은 1 GB 버킷 기준 **high 900 MB / low 700 MB**(십진 MB)입니다. 프로필의 `PRUNE_HIGH_WATER_MB`, `PRUNE_LOW_WATER_MB`로 설정하며 `prune --high-water-mb`와 `--low-water-mb`로 명령별 재정의도 가능합니다. `share upload`도 업로드 전에 같은 용량 정리를 실행합니다.

원장은 기본적으로 프로필 옆 `<프로필>.ledger.json`에 원자적으로 기록되며 `LEDGER_PATH`로 경로를 바꿀 수 있습니다. 저장소에 업로드한 정확한 객체 키와 파일 SHA256만 정리 대상으로 기록합니다. `done`과 `prune`은 Drive 파일이나 원장에 없는 버킷 객체를 삭제하지 않습니다. 보관 중인 패키지 링크가 만료되면 `resign`이 원장의 SHA256과 저장 객체 메타데이터를 비교한 뒤 새 GET 링크를 서명하고 INDEX를 갱신합니다. 파일은 다시 업로드하지 않으며 최초 업로드 날짜도 유지해 오래된 순서가 바뀌지 않습니다.

`status`는 800 MB를 넘으면 경고를 표시합니다.

### MANIFEST.json과 verify

`share upload`는 `INDEX.md` 옆에 `MANIFEST.json`도 만들어 업로드하며, `resign`은 새 링크와 만료일로 이를 갱신합니다. INDEX.md 상단에 링크가 있습니다. INDEX.md의 기계 판독용 짝입니다.

```json
{"schema": "review-kit-manifest/1", "package_id": "pa-review-123", "version": "1",
 "issue_id": "<ISSUE_ID 또는 null>", "created_utc": "...", "expires_utc": "...",
 "files": [{"relative_path": "stills/screen-01.png", "bytes": 0, "sha256": "...",
            "source": "storage", "url": "<서명 링크 또는 Drive 링크>"}]}
```

`--version`(기본 `1`)과 `--issue`(기본 `null`)는 한 줄짜리 자유 문자열입니다. 예: `review-kit share upload ./review-package pa-review-123 --issue <ISSUE_ID> --version 2`. `INDEX.md`와 `MANIFEST.json`은 자동 생성되므로 입력 폴더에 `INDEX.md`, `MANIFEST.review-kit.json`, review-kit 스키마의 `MANIFEST.json`이 있으면 안 되고, 두 파일은 목록에 들어가지 않습니다. 패키지에 다른 스키마의 자체 `MANIFEST.json`이 있으면 그대로 둡니다. 그 파일은 일반 파일로 업로드·목록에 포함되고, review-kit 매니페스트는 옆에 `MANIFEST.review-kit.json`으로 씁니다(`verify`에는 이 경로를 넘기세요).

**매니페스트는 INDEX.md와 같은 비공개 자료입니다.** 같은 서명 링크가 들어 있으므로, 가진 사람은 링크가 만료될 때까지 목록의 파일을 읽을 수 있습니다.

검수자는 파일을 폴더에 내려받은 뒤 다음으로 확인합니다.

```bash
review-kit verify ./downloaded-package ./MANIFEST.json
```

목록의 모든 파일의 크기와 SHA256을 비교하고, `MISSING`·`MISMATCH`·`EXTRA` 줄과 개수를 출력하며, 문제가 하나라도 있으면 0이 아닌 코드로 종료합니다. 폴더 안의 `INDEX.md`, `MANIFEST.json`, `MANIFEST.review-kit.json`은 extra로 세지 않습니다. 프로필이나 네트워크가 필요 없습니다.

### share: Google Drive 업로드 확인 후 공유

Drive for desktop은 복사한 파일을 바로 보여주지만, 실제 업로드는 아직 진행 중일 수 있습니다. `share`는 Drive 마운트에 복사한 뒤 macOS File Provider(`fileproviderctl evaluate`)로 모든 파일의 업로드 완료 여부를 확인합니다. 정해진 시간 안에 끝나지 않으면 다음 경로로 넘어갑니다.

```bash
review-kit --profile work share ./pa-review-123 reviews/2026-11 --wait 10m
review-kit --profile work share ./clip.mp4 reviews/2026-11 --host drive-mac   # ssh/rsync로 다른 Mac에 복사
```

각 경로는 같은 공유 코드의 저장소(backend)이며, 다음 순서로 시도합니다.

1. **drive**: `<drive_root>/<drive-dest>/<src 이름>`에 복사합니다. 이후 `--interval`(15초)마다 확인하며, 모든 파일이 `isUploaded = 1`, `isUploading = 0`이 될 때까지 최대 `--wait`(10분) 기다립니다. 성공하면 `route: drive`와 Drive 경로를 출력합니다.
2. **dropbox**: 시간 초과나 복사 실패 시 rclone(`copyto`, `link`)으로 `DROPBOX_REMOTE`에 `share upload`합니다. `route: dropbox`와 INDEX 링크를 출력합니다.
3. **supabase / s3**: Dropbox도 실패하면 스토리지 저장소에 서명 링크로 `share upload`합니다. 저장소는 전역 `--backend`, 없으면 프로필의 `BACKEND`, 없으면 `supabase`입니다. `route: supabase`(또는 `s3`)와 INDEX 링크를 출력합니다. 경로마다 한 번만 시도하므로, `BACKEND=dropbox`(또는 `drive`)이면 스토리지 단계가 없습니다.

`share`는 Drive 파일을 덮어쓰지 않습니다. `drive-dest` 아래 파일에 이미 다른 내용이 있으면 아무것도 복사하기 전에 멈추고, 다음 경로로 넘어가지도 않습니다. 다른 `drive-dest`를 고르거나 기존 파일을 옮기세요. SHA256이 같은 파일은 그대로 둡니다. 파일은 대상 옆에 새로 만든 비공개 숨김 폴더에 쓴 뒤 다 쓰면 제자리로 옮기므로, 복사가 실패해도 재시도를 막는 반쪽 파일이 남지 않습니다. Drive 루트 아래 경로 중간에 심볼릭 링크가 있어도 거부하므로, 복사본이 Drive 밖에 생기지 않습니다. Dropbox 업로드도 기존 키에 다른 내용이 있으면 같은 방식으로 거부합니다. `resign`은 `INDEX.md`와 매니페스트를 그대로 다시 씁니다.

rclone이 `path/insufficient_space`를 보고하면, note에 Dropbox 용량 부족과 `rclone about` 사용량, 그리고 `share-gc --apply`가 지울 Dropbox 패키지 목록을 출력합니다. 아무것도 삭제하지 않고 스토리지 단계로 넘어갑니다.

어느 경로든 성공하면 종료 코드는 0입니다. 다음 경로로 넘어간 이유는 stderr에 `note: ...`로 출력합니다. Dropbox·스토리지 패키지는 파일별 Drive 경로와 함께 프로필 원장에 기록됩니다. 그래서 `status`, `done`, `prune`, `resign`, `ls`를 그대로 쓸 수 있고, 모든 명령에 `--backend dropbox`(또는 `drive`)를 지정할 수 있습니다. rclone 공유 링크는 만료되지 않으므로, Dropbox의 INDEX 만료일은 검토 기간 표시일 뿐입니다. 점(.)으로 시작하는 파일(`.DS_Store` 등)과 숨김 폴더(`.git/` 등)는 공유하거나 목록에 넣지 않습니다.

#### 업로드 상태 확인

```bash
review-kit drive-status ~/Library/CloudStorage/GoogleDrive-*/My\ Drive/reviews/pa-review-123
review-kit drive-status --host drive-mac --json reviews/pa-review-123
```

파일마다 `uploaded`, `uploading`, `not-uploaded`, `unknown` 중 하나를 출력합니다. `unknown`은 파일이 없거나, `fileproviderctl`이 없거나, 호스트에 접속할 수 없는 경우 등입니다. 모든 파일이 업로드되었을 때만 종료 코드가 0입니다. 폴더는 안의 파일로 펼칩니다. 로컬 경로는 현재 디렉터리 기준이고, `--host`를 쓰면 상대 경로는 그 호스트의 `drive_root` 기준입니다.

#### 호스트 설정

호스트 이름, ssh 대상, Drive 루트는 저장소가 아니라 `~/.config/review-kit/hosts.toml`(또는 `$REVIEW_KIT_CONFIG_DIR/hosts.toml`)에서 읽습니다.

```toml
[local]                      # 이 Mac
drive_root = "~/Library/CloudStorage/GoogleDrive-<account>/My Drive"

[hosts.drive-mac]            # Drive를 마운트한 다른 Mac (ssh 접속)
ssh = "you@drive-mac.local"
drive_root = "/Users/you/Library/CloudStorage/GoogleDrive-<account>/My Drive"
# fileproviderctl = "/usr/bin/fileproviderctl"   # 선택
```

`ssh`는 `BatchMode=yes`로 실행하므로 키 인증을 먼저 설정해야 합니다. 마운트 호스트에는 `fileproviderctl`, `shasum`, `rsync`가 필요하며 모두 macOS 기본 도구입니다. 원격 `drive_root`는 `~`로 시작할 수 있으며, 원격 `$HOME`을 뜻합니다. `local`은 기본 호스트용 예약어이므로 `[hosts.local]`은 거부합니다. `--host local`(또는 `--host` 생략)은 이 컴퓨터의 `[local]`을 쓰고, 프로필에 `DRIVE_MOUNT_DIR`가 있으면 그 값을 씁니다. 그 값은 ssh 대상일 수도 있습니다(아래).

예전 `deliver` 명령처럼 `DRIVE_MOUNT_DIR`를 설정한 프로필은 `hosts.toml` 없이도 그대로 동작합니다. `--host`를 지정하지 않으면 `DRIVE_MOUNT_DIR`가 Drive 루트가 되며 `[local]`보다 우선합니다. 값은 로컬 경로이거나 ssh 대상(`[user@]host:/path`)일 수 있습니다. `drive-dest`는 생략할 수 있어서, `review-kit --profile work share ./pa-review-123`은 `deliver`처럼 `DRIVE_MOUNT_DIR/pa-review-123`에 복사합니다. `DROPBOX_REMOTE`, `BACKEND`, `SUPABASE_BUCKET`, `SUPABASE_ENV_FILE`, `MIRO_ENV_FILE`도 전과 같이 읽습니다.

#### share-gc

```bash
review-kit --profile work share-gc            # 시험 실행: 지울 대상만 출력
review-kit --profile work share-gc --apply    # 삭제하고 로그에 기록
```

`share-gc`는 패키지의 모든 파일이 Drive에 업로드되었고 SHA256이 기록과 같을 때만 그 Dropbox·Supabase/S3 패키지를 삭제합니다. Drive 파일이 아직 업로드 중이거나, 수정되었거나, 없거나, 호스트에 접속할 수 없으면 사본을 유지합니다. 그다음 용량 기준을 넘은 대체 저장소를 오래된 순서로 정리합니다(`prune` 규칙). 기준은 `PRUNE_HIGH_WATER_MB`/`PRUNE_LOW_WATER_MB`이고, Dropbox는 `DROPBOX_HIGH_WATER_MB`/`DROPBOX_LOW_WATER_MB`를 따로 지정할 수 있습니다. Drive 자체는 정리하지 않습니다. `--apply`를 쓰면 삭제할 때마다 `~/.local/state/review-kit/share-gc.log`에 JSON 한 줄을 추가합니다(`SHARE_GC_LOG`로 위치 변경). 삭제에 실패하면 종료 코드는 1입니다. 그 컴퓨터의 원장을 읽으므로 `share`를 실행한 컴퓨터에서 실행하세요.

```ini
# 프로필 추가 설정
DROPBOX_REMOTE=dropbox:review-share
# 선택: Dropbox 용량 기준(MB). 없으면 PRUNE_* 기준을 씁니다.
DROPBOX_HIGH_WATER_MB=1500
DROPBOX_LOW_WATER_MB=1200
```

`import-ledger <file.json>`은 프로필 원장으로 한 번만 실행하는 이전 도구입니다.

- 예전 dots-share 평면 원장(`{prefix: {uploaded, expires, bytes}}`): 패키지를 선택한 저장소(`--backend` 또는 `BACKEND`) 아래에서 추적합니다.
- 삭제된 `deliver` 명령의 `deliveries.json`(`~/.local/state/review-kit/deliveries.json`): 남아 있는 Dropbox 사본을 프로필의 `DROPBOX_REMOTE` 기준으로 `dropbox` 아래에서 추적합니다. 스토리지 사본은 이미 원장에 있습니다.

이 패키지들은 객체 키가 기록되지 않았으므로 `done`과 `prune`이 prefix로 목록을 조회해 처리합니다.

```bash
review-kit --profile work import-ledger ~/.local/state/review-kit/deliveries.json
```

이 기능은 예전 `deliver`, `cleanup`, `drive-visible`, `deliveries` 명령을 대체합니다. 대신 `share`, `share-gc`, `drive-status`, `status`를 쓰세요.

### board: Miro 와이어플로 배치

`review-kit board`는 캡처(Canva 내보내기, 게임 촬영, 참고 이미지)를 하나의 선언적 목록 파일로 Miro 보드에 배치하는 명령입니다. 임시 스크립트로 하던 작업의 재사용 가능한 형태이며 Miro REST API와 Python 표준 라이브러리만 사용합니다.

```ini
# 프로필 추가 설정
MIRO_ACCESS_TOKEN=<TOKEN>
# 또는 토큰을 별도 env 파일에 보관:
MIRO_ENV_FILE=/path/to/miro-credentials.env
```

토큰은 출력이나 로그에 남기지 않습니다. 레이트 리밋(HTTP 429)과 서버 오류는 `Retry-After`/지수 백오프로 재시도합니다.

```bash
review-kit --profile work board place <BOARD_ID> ./wireflow.json
review-kit --profile work board place <BOARD_ID> ./wireflow.json --dry-run
review-kit --profile work board place <BOARD_ID> ./wireflow.json --prune
review-kit --profile work board inventory <BOARD_ID> [--frame <FRAME_ID>] [--json]
review-kit --profile work board comments <BOARD_ID>
```

목록 JSON 형식:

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

- `frame.position`: `{"x": N, "y": N}`, `"auto:right"`(가장 오른쪽 프레임의 오른쪽), `"auto:below"`(가장 아래 프레임의 아래). 기존 프레임 경계를 먼저 읽어 새 프레임이 겹치지 않습니다.
- `items[].image`: 로컬 파일(PNG/JPEG/GIF/BMP/WebP — 크기를 읽어 그리드에 반영) 또는 `https://` URL(Canva 내보내기 URL 가능, 원격 크기를 알 수 없으므로 `aspect`나 `width`/`height` 지정, 기본 4:3).
- `group`은 굵은 헤더 행 아래로 항목을 묶고, `source`는 `inventory`에 표시되는 자유 태그입니다.
- 캡션은 각 이미지 아래에 표시되는 Miro 이미지 제목입니다. 생성된 위젯에는 키와 출처를 기록하는 숨은 `rk:` 태그(이미지 description / HTML 주석)도 들어갑니다.

**멱등 동작.** `place`는 각 키 → 위젯 id를 `~/.local/state/review-kit/board-<BOARD_ID>.json`에 기록하고 위젯에도 키를 심습니다. 재실행하면 복제 대신 위치·캡션·텍스트를 그대로 갱신하고, Miro에서 지워진 위젯은 다시 만듭니다(PATCH → 404 → POST). 목록에서 항목을 빼도 위젯은 남지만 `--prune`이면 빠진 키의 위젯과 커넥터를 삭제합니다.

`inventory`는 마크다운 표(키 / 위젯 id / 타입 / 캡션 / 나가는 링크 / 들어오는 링크 / 출처)를 출력해 검수자가 API 쿼터를 쓰지 않고 보드를 파악하게 합니다. 커넥터는 보드 수준 `/connectors` 엔드포인트로 읽으므로 `--frame`을 써도 프레임 안 위젯과 연결된 링크를 볼 수 있습니다.

`board comments`는 존재하지만 안내 메시지만 출력합니다. Miro REST API는 댓글을 제공하지 않습니다(REST 소개 문서의 Comment CRUD가 지원 안 됨). 검수자 댓글은 Miro MCP 댓글 도구(`comment_list_comments` 등)나 보드 UI로 모으세요. 종료 코드는 2입니다.

### site: Cloudflare Access 뒤의 검토 스냅샷 사이트

`review-kit site`는 hk·GitHub·git을 읽어 [nimbus](https://github.com/cloudflare/nimbus) 정적 검토 사이트를 만듭니다. 사이트는 **스냅샷**입니다. 한 번 읽고 모든 페이지에 읽은 시각을 표시하며 hk와 동기화하지 않습니다. 새로 보려면 다시 빌드합니다. nimbus 프로젝트는 `site/`에 있고(패키지 고정, `site/package-lock.json`), 이 저장소 체크아웃에서 실행하거나 `--site-dir` / `REVIEW_KIT_SITE_DIR`을 지정합니다. 이 기능에만 Node(`site/.nvmrc` 버전)가 필요합니다. 영상에만 FFmpeg가 필요한 것과 같고, 다른 명령은 계속 Python 표준 라이브러리만 씁니다.

```bash
npm ci --prefix site                     # 한 번, site/.nvmrc의 Node 버전으로

review-kit site build --kind fleet --out ./snap-fleet --repo <OWNER>/<REPO> --git ~/work/<REPO>
review-kit site build --kind decisions --project <PROJECT> --out ./snap-decisions --curated ./curated.json
review-kit site deploy ./snap-fleet      # site/wrangler.jsonc로 wrangler deploy
review-kit site bundle ./snap-fleet --out ./snap-fleet-md
review-kit share ./snap-fleet-md reviews/snap-fleet   # Access를 못 통과하는 독자용
```

- `fleet`: 프로젝트·상태별 열린 태스크, 열린 PR과 연결된 hk 태스크(PR 본문의 `Mergewake-Task:`)·CI, PR 없는 로컬 브랜치, 우선순위별 backlog, PR과 상태가 어긋난 태스크.
- `decisions`: 운영자를 기다리는 열린 태스크(hk 결정 요청이 열림, `kind=decide`, 제목·최신 코멘트의 `waiting: operator`)와 코멘트 타임라인, `--doc-prefix` 문서와 그 태스크가 참조한 문서(`decision/` 제외).
- 읽기 전용입니다. `handoffkeep` CLI(또는 `HANDOFFKEEP_URL`+`HANDOFFKEEP_TOKEN`의 `GET /v1/...`), `gh pr list`, 로컬 `git`(fetch 없음). `--save-data`로 입력을 저장하고 `--from-data`로 오프라인 빌드합니다. `curated.json`(요약·추가 페이지·항목별 질문/권고)은 선택입니다.
- 빌드마다 Astro 캐시(`.astro`, `node_modules/.astro`, `.vite`, `dist`)와 생성 콘텐츠를 지운 뒤 production 빌드를 돌리고, 출력에 `snapshot.json`(시각·입력·페이지 목록·건수, 토큰 없음)을 씁니다. 에이전트가 쓴 글의 MDX `{…}`·`<…>`·`import`/`export`·링크·`:::`는 모두 이스케이프됩니다.

`site deploy DIR`은 `CLOUDFLARE_API_TOKEN`과 계정 id(`CLOUDFLARE_ACCOUNT_ID` 또는 설정의 `account_id`)로 배포하고 URL과 version id를 출력합니다. `workers_dev`와 `preview_urls`가 최상위와 모든 `env.*`에서 정확히 `false`가 아니거나 custom domain 경로가 아닌 경로가 있거나, custom domain이 `site/wrangler.jsonc`가 승인한 도메인이 아니면 **배포를 거부**합니다. `*.workers.dev`·preview 주소는 Access를 우회하고, 이 도구는 다른 도메인이 Access로 보호되는지 알 수 없기 때문입니다. `--dry-run`은 토큰 없이 설정만 검사합니다.

`site bundle DIR --out OUT`은 마크다운 내보내기(`llms.txt`, `llms-full.txt`, 페이지별 `pages/**.md`, `snapshot.json`, `README.md`)를 `review-kit share`로 보낼 폴더로 만듭니다. 모든 마크다운 파일의 링크는 그 파일 기준 상대 경로로 번들 안 파일을 가리킵니다.

## 빠른 시작

```bash
python3 prep_video.py "/path/to/recording.mp4"
```

기본값은 **조각당 최대 120초**, 높이 최대 **1080px**, 영상 **5000 kb/s**, 오디오가 있으면 AAC **96 kb/s**, **30fps**, 파일당 **95,000,000바이트 미만**입니다. 원본 해상도가 작으면 확대하지 않습니다. 실제 시간 길이는 용량 예산 때문에 더 짧아질 수 있습니다. 가로·세로 방향은 유지하며, 홀수 해상도는 짝수로 내림하고 픽셀 종횡비를 정규화합니다.

출력은 원본 옆의 `recording_review_날짜_고유시각/`에 저장됩니다. 직접 지정할 수도 있습니다. **지정 폴더가 이미 있으면 빈 폴더라도 거부**합니다. 중단된 작업의 재개 기능은 없으므로 새 경로를 지정하세요.

```bash
python3 prep_video.py recording.mp4 -o ./review_run_01
```

작은 게임 HUD·자막·인벤토리를 읽을 때는 1080 옵션을 유지하고 필요하면 비트레이트를 높이세요. 720은 작은 글자가 뭉개질 수 있습니다. 원본에 없는 글자 세부 정보는 복원되지 않습니다. 세로 영상의 1080 높이는 폭이 약 608px일 수 있으므로 작은 글자를 먼저 샘플로 확인하세요. 원본이 1920 높이라면 `--height 1920`도 가능합니다.

```bash
python3 prep_video.py recording.mp4 --height 1080 --vkbps 6000 --max-seconds 60
# 기존 스타일의 인자도 그대로 허용됩니다.
python3 prep_video.py recording.mp4 --max-mb 95 --height 720 --vkbps 2500
```

## MB와 MiB

- `--max-mb 95`: 십진 MB, 1 MB = 1,000,000바이트. 기본 제한은 **95,000,000바이트 미만**입니다.
- `--max-mib 95`: 이진 MiB, 1 MiB = 1,048,576바이트. **99,614,720바이트 미만**입니다.
- 두 옵션은 동시에 사용할 수 없습니다. 소수 제한은 바이트로 내림한 후 **엄격한 `<`** 비교를 합니다.
- 기존 스크립트의 `--max-mb 95`가 `95 × 1024²`였다면 이 버전의 같은 명령은 더 보수적인 제한입니다. 기존 바이트 수를 원하면 `--max-mib 95`를 쓰세요.

초기 계획은 제한 바이트의 85%를 영상+오디오 비트레이트 예산으로 나눠 계산하고, 최대 길이와 비교해 더 짧은 쪽을 택합니다. 전체 길이를 같은 수의 구간으로 나누므로 짧은 마지막 조각이 생기지 않습니다. 예산 계산만 믿지 않고 **실제 생성 바이트를 다시 확인**합니다.

## 오디오 출처

기본 `--audio-origin unknown`은 출처 미확인입니다. 이 값은 사람이 제공하는 설명이며 자동 검증 결과가 아닙니다.

```bash
# 실제 녹음임을 사용자가 확인한 경우에만
python3 prep_video.py recording.mp4 --audio-origin actual
# 합성·재구성한 테스트 소리가 들어간 경우
python3 prep_video.py synthetic_test.mp4 --audio-origin reconstructed
```

첫 번째 오디오 스트림을 AAC로 재인코딩합니다. 오디오가 없으면 만들지 않으며 조각의 `audio_origin`을 `absent`로 기록합니다. 원본의 첫 번째 오디오 트랙 이후 추가 트랙은 포함하지 않습니다. 소리가 있는 파일이어도 실제 기기에서 출력된 소리인지, 사용자에게 들렸는지, 게임 이벤트와 일치하는지는 이 도구가 증명하지 않습니다. 이 도구는 소리를 생성하거나 복원하지 않습니다.

## 조각과 원본 시간 대응

성공 폴더에는 다음이 있습니다.

|파일|내용|
|---|---|
|`part_000.mp4`, `part_001.mp4`, …|검증 완료된 조각; 번호는 0부터|
|`manifest.json`|원본 경로·전체 ffprobe 메타데이터·원본 SHA256, 설정·도구 버전·실행 명령·재시도, 조각별 시간·해상도·바이트·SHA256·오디오 출처|
|`segments.csv`|조각별 원본 시작/끝, 로컬 시작 0, 계획 길이·실제 길이, 크기·해시·오디오 출처. UTF-8 BOM 포함|
|`REVIEW_README.md`|사람이 읽는 조각별 원본 시간표|
|`DONE.txt`|모든 단계 성공 후 마지막으로 생성하는 완료 표식|
|선택 JPEG|요청 시각을 파일명과 manifest에 기록한 썸네일|

예: `part_002.mp4`의 원본 시작이 180.5초이고 해당 조각의 로컬 시각이 12.0초라면 원본은 대략 **192.5초**입니다. 검토 요청에는 파일명과 로컬 시각을 함께 적어 주세요. 다른 조각의 같은 로컬 시각과 혼동하지 않게 합니다.

계획 구간은 `[시작, 끝)`으로 연결되며 인접 경계는 같은 수치이고 마지막 끝은 원본 영상 길이와 같습니다. 오디오보다 영상 스트림의 길이를 우선 사용합니다. 영상 스트림 길이를 알 수 없으면 컨테이너 길이를 사용하며 `duration_basis`에 기록합니다. 시간은 FFmpeg 재생 시작 기준의 상대 초이며 컨테이너의 절대 PTS나 촬영 시각이 아닙니다.

변환은 입력 탐색 후 정확한 재인코딩을 사용하지만, **30fps 변환과 경계 프레임 반올림 때문에 프레임 단위 무손실 절단은 아닙니다**. 계획 구간에 틈은 없어도 경계의 장면이 한 프레임가량 반복·제외되거나 시각이 어긋날 수 있습니다. 영상 길이는 계획 길이 대비 최대 `2/30 + 0.02`초 오차를 허용하고 초과하면 실패합니다. 한 프레임보다 짧은 원본도 최소 한 출력 프레임으로 표현할 수 있습니다. AAC 패딩 때문에 MP4 전체 길이는 계획보다 최대 150ms 길 수 있습니다. `video_duration_seconds`와 컨테이너의 `actual_duration_seconds`를 모두 남깁니다. 원본 시각은 검토 참조용이며 정밀 편집·법적 타임코드 증명용이 아닙니다.

## 타임스탬프 썸네일

별도 Python 이미지 패키지 없이 FFmpeg로 JPEG를 생성합니다. 기본은 꺼져 있습니다.

```bash
python3 prep_video.py recording.mp4 --thumbnail-every 30
```

각 조각의 0초부터 30초 간격으로 한 장씩 생성합니다. 이름에 `part`, `local`, `original` 초가 포함되고 manifest에도 대응표가 있습니다. 프레임 선택은 요청 시각과 한 프레임가량 다를 수 있습니다. 작은 썸네일은 장면 찾기용이며 HUD 판독은 MP4로 하세요. **MP4의 HUD 위에 시간을 덧씌우지 않습니다.** 조각별 10,000장을 초과하는 요청은 거부합니다. 썸네일은 업로드 파일 크기 제한 대상 MP4와 별도입니다. 썸네일/메타데이터 생성까지 실패 없이 끝나야 DONE이 생깁니다.

## 실패와 안전장치

- 입력 파일·유한 양수 인자·도구 실행·H.264/AAC 인코더·영상 스트림·길이를 확인합니다. `NaN`, 무한대, 0·음수, 지나치게 작은 제한(16,384바이트 미만)을 거부합니다.
- 인코딩은 기본 조각당 최대 **6회**입니다. 실제 크기가 제한 이상이면 영상 비트레이트를 보수적으로 낮춥니다. `--attempts`, `--min-vkbps`로 조절할 수 있으며 기본 하한은 64 kb/s입니다. 하한 미만이나 마지막 시도까지 초과하면 오류로 종료합니다. 오디오·MP4 헤더만으로 예산이 부족해도 무한 반복하지 않습니다.
- PATH에서 `ffmpeg`/`ffprobe`를 찾고(설치 경로·CPU 이름 하드코딩 없음) libx264/AAC 인코더와 `scale`(`in_range`/`out_range`), `setsar`, `fps`, `format`, `setparams` 필터를 먼저 확인합니다. 없으면 출력 전에 실패합니다. 항상 소프트웨어 libx264로 인코딩하므로 Apple Silicon·Intel Mac에서 같은 명령을 씁니다.
- **색 범위**: 출력은 항상 제한 범위(`tv`) yuv420p입니다. 원본의 색 공간·전달 특성·원색 태그는 그대로 유지하며 새로 지어내거나 덮어쓰지 않습니다. 정책은 `manifest.json`의 `color`에 기록됩니다.
  - 전체 범위(`yuvj*` 또는 `color_range=pc`, 예: iPhone 화면 녹화): 스케일러가 실제 픽셀을 0/255→16/235로 변환한 뒤 `tv`로 표시합니다. 수정 전에는 `yuvj420p`/`pc`로 출력되어 검증에 실패했습니다.
  - 제한 범위(`tv`): 이중 변환 없이 유지합니다.
  - 범위 미지정 YUV: H.264/HEVC 기본값이자 FFmpeg 스케일러의 실제 해석인 제한 범위로 처리하고, 안내(NOTE)를 출력하며 manifest에 기록합니다. RGB 입력은 제한 범위 YUV로 변환합니다.
  - 태그 충돌(예: `yuvj420p`인데 `color_range=tv`, 스트림 태그와 디코딩된 첫 프레임 불일치)은 출력 폴더 생성 전에 거부합니다.
  - **HDR**(PQ/SMPTE 2084, HLG/ARIB STD-B67, mastering display·content light·Dolby Vision 부가 데이터)은 톤 매핑을 구현하지 않았으므로 출력 폴더 생성 전에 거부합니다. SDR(BT.709)로 먼저 내보내세요.
- 크기가 맞더라도 ffprobe의 코덱·짝수 해상도·yuv420p·제한 범위·SDR 색 태그 유지·길이 및 MP4의 faststart 배치를 확인하고 **영상+오디오 전체 디코딩**으로 손상을 검사합니다. 크기 예산이 품질을 보증하지는 않습니다. 저비트레이트 재시도 결과는 설정과 시도 기록으로 확인하세요.
- 임시 `.incomplete.mp4`를 검증한 다음 같은 폴더에서 하드링크로 원자적으로 최종 이름을 확정합니다. 최종 이름이 있으면 덮어쓰지 않습니다. 보통 로컬 디스크를 사용하세요. 하드링크를 지원하지 않는 파일시스템에서는 안전하게 오류가 납니다.
- 모든 조각·메타데이터·선택 썸네일 및 원본 변경 여부 검사를 통과해야 `DONE.txt`를 씁니다. 기존 원본 해시를 마지막에 다시 비교합니다. 녹화·복사 중인 파일은 먼저 닫으세요.
- 실패 후 완료된 조각은 보존되지만 작업 전체는 `manifest.json`의 `status: failed`와 `ERROR.txt`로 표시되고 DONE은 생기지 않습니다. 검증 오류에는 실제 `codec_name`/`pix_fmt`/`width`/`height`/`color_range`와 실패 조건이 포함되며, manifest의 `diagnostics`에 실행 인자(`argv`), 마지막 FFmpeg 명령, 도구 경로, 실패 관측값이 남습니다. 강제 종료·정전·Ctrl-C 시 `running` 상태나 임시 파일이 남을 수 있습니다. **DONE이 없는 폴더는 완료본으로 취급하지 마세요.**
- `--timeout 600`은 각 외부 프로세스별 시간 제한입니다. 느린 컴퓨터에서는 더 큰 값을 쓰세요. 무한 라이브 입력은 지원하지 않습니다. 깨진 입력, 탐색 불가 파일, 메타데이터 길이가 잘못된 파일, 표지 그림이 첫 영상 스트림인 파일은 실패할 수 있습니다. 영상 시작 PTS와 컨테이너 시작 PTS가 1/30+0.02초를 초과해 다르면, 시간표 오해를 막기 위해 출력 폴더 생성 전에 명확한 오류로 거부합니다. 오디오만 늦게 시작하거나 영상보다 먼저 끝나는 일반적인 파일은 지원합니다. AAC 프라이밍 때문에 패킷 시작 PTS는 들리는 소리의 시작과 다를 수 있습니다.
- 전체 source metadata에는 경로·태그가 포함될 수 있습니다. 외부에 공유할 때 필요한 항목만 선택하세요. 이 도구 자체는 업로드하지 않습니다.

오류 예시 및 대응:

```bash
# 글자 품질을 유지하고 재시도 횟수를 줄이려면 조각 길이를 줄입니다.
python3 prep_video.py recording.mp4 --max-mb 20 --max-seconds 20 --height 1080 --vkbps 5000
# 작은 용량에서 영상이 흐리면, 낮은 비트레이트로 억지 완료하지 말고 하한을 지정합니다.
python3 prep_video.py recording.mp4 --min-vkbps 2500 --vkbps 5000
```

## 테스트

```bash
PYTHONPYCACHEPREFIX=/tmp/prep_video_pycache python3 test_prep_video.py && python3 test_review_kit.py && python3 test_series.py && python3 test_drive_share.py && python3 test_site.py
```

설치된 FFmpeg로 0.017~1.4초 합성 영상을 생성합니다. 실제 기기 녹음이 아니며 생성 오디오는 테스트에서 `reconstructed`로 표기합니다. 음성/무음·홀수 크기·세로·회전 90·전체/제한/미지정 색 범위(흑/백 픽셀 값 ±3 검사)·수정 전 전체 범위 실패 재현·HDR 거부·색 태그 충돌·필터 부재·초단편·십진/이진 바이트 제한·입력 오류·도구 부재·출력 충돌·손상/시간 초과·검증 실패·재시도 상한/복구를 검사합니다. 재시도 크기 초과·디코딩 실패·시간 초과는 결정적인 검증을 위해 일부 함수를 모의 처리하며, 정상 변환·디코딩·크기/해시 검사는 실제 도구를 사용합니다. 결과는 `test_artifacts/test_results.json`, 로그와 합성 산출물로 남습니다. 원본 실영상 전체를 인코딩하지 않습니다.

`test_review_kit.py`는 네트워크 없이 가짜 저장소를 사용합니다. Drive/스토리지 혼합 INDEX, Drive 전용 패키지, 원장 정리, 용량 기준 오래된 순서의 prune, 파일 재업로드 없는 resign, 안전한 객체 키, AWS 공개 SigV4 서명을 검사합니다.

`test_sheet.py`는 FFmpeg 시험 소스로 만든 영상과 테스트가 직접 만드는 작은 글꼴로 `sheet`를 검사하며, CI에서는 `test_review_kit.py`에 포함되어 실행됩니다. drawtext 필터가 없는 FFmpeg에서는 해당 시험을 건너뜁니다. 만든 PDF는 두 번째 판독기로도 엽니다(pypdfium2가 있으면 그것, 아니면 macOS Quartz. GitHub Actions에서는 버전을 고정한 pypdfium2를 임시 폴더에 설치합니다).

`test_site.py`는 MDX 이스케이프(악성 문자열·고정 시드 퍼즈), `fixtures/site/`의 합성 데이터로 페이지 생성, 가짜 실행기로 hk/gh/git 읽기, 가짜 Astro로 빌드 절차, 배포 가드(`workers_dev`/`preview_urls`·env 블록·custom domain·토큰), 번들을 검사합니다. `SiteBuildTest`는 실제 nimbus 빌드를 돌리며 `npm ci --prefix site`와 `REVIEW_KIT_SITE_BUILD=1`이 필요합니다(CI의 `site` 작업).

`test_drive_share.py`는 가짜 `fileproviderctl`, `ssh`, `rsync`, `rclone` 실행기를 쓰며 실제 Drive 마운트가 필요 없습니다. 업로드 상태 해석, ssh를 통한 `--host`, Drive·Dropbox 저장소, Drive → Dropbox → 스토리지 대체 순서, `share-gc`의 시험 실행·SHA256 일치·용량 정리를 검사합니다.

이 도구가 플랫폼의 영상 업로드·재생·모델의 영상 이해 능력을 보장하지는 않습니다. 짧은 조각, 원본 시간표, 선택 썸네일이 검토 근거를 추적하기 쉽게 만듭니다.

## 기존 CLI 호환성과 기본값 변경

위치 인자 `input`과 `--max-mb`, `--height`, `--vkbps`를 유지합니다. `--height 720 --vkbps 2500`을 명시하면 이전 해상도·비트레이트 선택을 재현합니다. 기본값 1080/5000은 작은 HUD 글자가 축소로 사라지는 것을 줄이고 늘어난 픽셀 수에 맞는 비트레이트를 주기 위해 선택했습니다. 원본이 더 작으면 확대하지 않습니다. 기본 길이는 120초 이하로, 용량만으로 매우 긴 조각을 만들던 동작에서 검토하기 쉬운 길이로 바뀌었습니다.

```bash
python3 prep_video.py "/path/to/input.mp4" \
  --max-mb 95 --height 1080 --vkbps 5000 --max-seconds 120 \
  --audio-origin unknown --thumbnail-every 30 -o "./review_run_01"
```

95 MB는 항상 95,000,000바이트 미만입니다. 기존 이진 단위 크기는 `--max-mib 95`로 선택합니다. 무한 재시도는 기본 최대 6회·64 kb/s 하한으로 바뀌었고, 실패하면 DONE을 만들지 않습니다. 오디오가 없는 입력은 실제 출력과 manifest에 `absent`로 기록됩니다.

## 개발·플랫폼 검증

색 범위 수정 후 로컬 테스트 통과 환경: Apple Silicon Mac(arm64), macOS 27.0.1, Python 3.14.7, FFmpeg/ffprobe 9.0.2(Homebrew). 같은 환경에서 245.7초 전체 범위(`yuvj420p`/`pc`, BT.709, 회전 90) HEVC 화면 녹화를 기존 CLI 옵션 그대로 3개 조각까지 끝까지 처리·검증했습니다. **Intel Mac(x86_64)은 색 범위 수정 후 아직 재검증하지 않았습니다.** 수정 전 코드는 Intel Mac, macOS 26.6.2, Python 3.9.6, FFmpeg/ffprobe 8.1에서 테스트를 통과했지만, Python 3.9는 더 이상 지원하지 않으므로 Intel Mac은 지원 Python에서 검증되지 않았습니다. CI의 `macos-latest`는 Apple Silicon이므로 Intel 검증이 아닙니다. CI는 ubuntu-latest·macos-latest·windows-latest × Python 3.10/3.12/3.14, 9개 잡입니다(최소 지원 버전은 3.10)(`.github/workflows/ci.yml`). Python 3.9는 2025년 10월 지원 종료(EOL) 후 제외했습니다. Python 3.9를 포함한 이전 9개 잡 매트릭스는 run [41421222876](https://github.com/mgh3326/review-kit/actions/runs/41421222876)에서 모두 통과했습니다. FFmpeg/ffprobe는 별도 외부 런타임 의존성이며 이 도구가 자동 설치하거나 프로젝트에 포함(번들)하지 않습니다. Python 외부 패키지는 필요하지 않습니다. 정상 출력은 실제 FFmpeg로 검사하고, 크기 초과·시간 초과·일부 검증 실패는 명시적으로 모의 주입합니다. 오디오 지연, 영상보다 먼저 끝나는 오디오, 한국어·공백 경로, 하한과 최종 메타데이터 실패도 검사합니다.
