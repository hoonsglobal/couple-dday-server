# 🤍 우리 둘 커플 서버 — Render에 올리고 주소 받기

`우리 둘` 앱은 두 사람이 같은 방을 보려면 **작은 서버 하나**가 필요합니다.
이 폴더를 GitHub에 올리고 Render에 연결하면 **`https://…onrender.com` 주소**가 생기고, 그 주소를 앱에 넣으면 끝입니다.
(무료 플랜으로 충분합니다. 카드 등록 없이 시작할 수 있어요.)

## 폴더에 들어 있는 것

| 파일 | 하는 일 |
| --- | --- |
| `app.py` | 서버 본체 (Flask). **Supabase 모드**(`SUPABASE_URL`+`SUPABASE_SERVICE_ROLE_KEY` 설정 시 → PostgREST DB + Storage)와 **로컬 SQLite 모드**(미설정 시) 이중 지원. 방·계정·프리미엄·추억 저장, `PORT`·`DATA_DIR` 환경변수를 따르고, 앱(APK)에서 부를 수 있게 CORS 를 열어 둡니다 |
| `supabase_schema.sql` | Supabase SQL Editor 에 **한 번만** 붙여넣으면 테이블 9개 + 비공개 스토리지 버킷 `memories` 가 만들어지는 스키마 |
| `app.html` | 앱 화면 원본 — 브라우저에서 `/app` 으로 열어 **APK 없이 미리 테스트**할 때 쓰고, `scripts/build_cd.py` 가 이 파일에 광고·결제 브리지를 붙여 APK용 `www/index.html` 을 만듭니다 |
| `requirements.txt` | 서버가 쓰는 파이썬 패키지 (Flask, gunicorn) — Supabase 호출은 표준 `urllib` 만 씁니다 |
| `render.yaml` | Render 1클릭 배포 설정 (Python 웹서비스 · `gunicorn app:app` · 무료 플랜 · 싱가포르) |
| `privacy-policy.html` | `주소/privacy-policy.html` 로 바로 열리는 개인정보처리방침 (8항에 Supabase 처리 위탁 안내) |
| `test_app.py` | 올리기 전 점검용 — 로컬 SQLite 모드·기본 동작 (서버에 올리지 않아도 됩니다) |
| `test_supabase.py` | Supabase 모드 점검용 — PostgREST·Storage 를 흉내 내는 로컬 HTTP 서버로 전체 흐름 확인 (서버에 올리지 않아도 됩니다) |
| `.gitignore` | DB 파일이 실수로 올라가지 않게 하는 목록 (숨김 파일이라 안 올라가도 괜찮음) |

## 계정 (회원가입·로그인) — 2026-12-18 추가

- 앱은 **이메일 + 비밀번호**로 가입·로그인합니다 (가입 시 닉네임 선택). 비밀번호는 원문 없이 해시로만, 토큰은 해시로만 저장합니다.
- 로그인하면 토큰을 앱에 저장해 두고 `Authorization: Bearer <토큰>` 으로 보냅니다. 토큰 유효기간은 180일이며, 쓰는 동안 남은 기간이 150일 미만이 되면 인증이 통과할 때 만료일을 지금부터 다시 180일로 늘립니다(슬라이딩 연장 · `token_extend`).
- 로그인한 계정은 방의 A/B 자리에 `acct-<번호>` 로 앉아, 다른 기기에서 로그인해도 **내 방·자리·프리미엄이 그대로 복원**됩니다.
- 예전에 코드만으로 만든 방(예: `295776`)은 로그인 계정이 **코드로 연결하기 → A/B 선택** 으로 이어받을 수 있습니다 (예전 기기 식별자가 잡고 있던 자리는 로그인 계정이 넘겨받음).
- 인앱결제(광고 제거 `ad_remove`)는 **계정에 프리미엄**으로 저장되어 재설치·기기 변경에도 남고, 같은 방의 연인에게도 적용됩니다.
- **앱 안 계정 삭제(회원탈퇴)**: 연결 탭 → 계정 삭제 → `DELETE /api/auth/me`. 계정·토큰·프리미엄 기록을 지우고, 이 방에 남은 계정이 없으면 방 데이터까지 지웁니다. 연인이 남아 있으면 방은 남기고 내 자리·이름·한마디만 지웁니다.
- **심사 제출용 테스트 계정** — 서버가 처음 뜰 때 자동으로 만듭니다.
  - 이메일 `review@hoonsglobal.com` · 비밀번호 `Review2026!` · 닉네임 `구글심사`
- 계정 API: `POST /api/auth/signup` · `POST /api/auth/login` · `GET /api/auth/me` · `POST /api/auth/logout` · `DELETE /api/auth/me` (또는 `POST /api/auth/me/delete`) · `POST /api/premium`

## 🗄️ Supabase 무료 플랜 보관 — 2026-12-21 추가

Render 무료 플랜은 영구 디스크가 없어 재배포·재시작 때 파일이 사라집니다. 그래서 방·계정·추억 데이터는 **Supabase 무료 플랜**
(Postgres DB 500MB + Storage 1GB, 사진 약 3,000~6,600장)에 보관하도록 이중 지원을 넣었습니다.

| 환경변수 | 어디서 | 무엇을 넣나 |
| --- | --- | --- |
| `SUPABASE_URL` | Supabase → Project Settings → API → Project URL | `https://<프로젝트>.supabase.co` |
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase → Project Settings → API → `service_role` secret | ⚠️ 서버(Render)에만. 앱(APK)·채팅·Git에 넣지 마세요 |

- **두 변수가 다 있으면 Supabase 모드**, 없으면 예전처럼 `DATA_DIR` 아래 SQLite 파일 모드(로컬·테스트)로 동작합니다.
- **준비 순서**:
  1. `https://supabase.com` → GitHub 으로 로그인 → **New Project** → 이름 `couple-dday`, **Region: Northeast Asia (Seoul)**, DB 비밀번호는 따로 보관
  2. 왼쪽 **SQL Editor** → **New query** → `supabase_schema.sql` 내용을 전부 붙여넣고 **Run**
     → 테이블 9개(`rooms`·`users`·`auth_tokens`·`events`·`plans`·`prep`·`memories`·`memory_likes`·`memory_comments`)와
       비공개 버킷 `memories` 가 한 번에 만들어집니다(여러 번 실행해도 안전).
  3. Render 서비스 → **Environment** → 위 두 변수 추가 → **Manual Deploy**
  4. `https://<서버>/healthz` 응답에 `"db":"supabase"` 가 보이면 전환 완료
- **무엇이 어디에 저장되나**:
  - 방·계정·토큰·구매 기록·일정·플랜·준비 항목·추억(메타·하트·댓글) → **Supabase 테이블**
    (한마디는 `rooms.note_a_*`/`note_b_*` 열, 구매 기록은 `users.purchases` JSONB)
  - 추억 사진 JPEG → **Storage `memories` 버킷**(비공개, `memory_id` 별 `<방코드>/<추억id>.jpg`).
    앱에는 예전처럼 `api/memories/<id>/image?k=열쇠` 주소만 주고, 서버가 `image_key` 를 확인한 뒤 대신 내려줍니다(프록시).
  - 모든 테이블·버킷은 RLS/비공개라 서버만 가진 `service_role` 키로만 읽고 씁니다.
- **7일 미사용 일시정지 방지**: `/healthz` 는 `SUPABASE_URL` 이 있으면 Supabase DB 에 **1행 조회(`LIMIT 1`)**를 함께 보냅니다.
  이미 10분마다 돌고 있는 `💓-우리-둘-서버-유지` 스케줄 핑이 그대로 Supabase 까지 깨우는 셈입니다.
  Supabase 에 닿지 않으면 `/healthz` 는 `503 {"ok":false,"reason":"supabase_unreachable"}` 로 답해 유지 스케줄이 알려 줍니다.
- **지연 생성 심사용 계정**: Supabase 모드에서는 첫 로그인 때 `review@hoonsglobal.com` 계정이 없으면 저절로 만듭니다.
- **점검**: `python test_app.py` (SQLite 모드 전체) · `python test_supabase.py` (Supabase 흉내 서버로 전체 흐름 130여개 확인)

---

## 📸 추억 타임라인 (사진첩) — 2026-12-21 추가

싸이월드 사진첩처럼 둘이 사진과 짧은 글을 날짜순 타임라인에 쌓는 **‘추억’ 탭**입니다(탭바 맨 가운데, 홈·일정 다음).

- **앱 화면**: 연도·월 구분선 아래 사진 한 장 + 날짜 배지 + 장소 + 제목 + 작성자 + 하트 + 댓글. 방 멤버가 올리고, 올린 본인이거나 같은 방 사람이면 삭제할 수 있습니다.
- **사진 업로드**: 브라우저 Canvas 로 긴 변을 **최대 1080px 로 줄이고 JPEG(품질 0.82, 필요하면 더 낮춤)** 로 압축해 dataURL 로 보냅니다. 서버는 JPEG 바이트만 꺼내 저장소에 넣습니다 — SQLite 모드는 같은 파일의 `memory_images` 테이블(BLOB), **Supabase 모드는 Storage `memories` 버킷(비공개)**.
- **제한**: 사진 1장 원본 바이트 최대 **1.5MB**, 요청 본문 최대 **6MB**, 방당 추억 **300장**, 제목 60자 · 장소 40자 · 댓글 200자.
- **저장 위치**: 추억·사진·하트·댓글 모두 다른 방 데이터와 같은 저장소에 들어갑니다(Supabase 모드: `memories`·`memory_likes`·`memory_comments` 표 + Storage `memories` 버킷 / SQLite 모드: `couple.sqlite3`). 사진은 목록 응답에 싣지 않고 `api/memories/<id>/image` 로 따로 내려줍니다(목록에는 `imageUrl` 만).

| 주소 | 하는 일 |
| --- | --- |
| `GET /api/memories?code=XXXXXX` | 그 방 추억 목록(최신 날짜 순) + 하트 수·내가 눌렀는지·댓글 |
| `POST /api/memories` | 추억 올리기 — `{code, date, title, place, image}` (`image` = JPEG dataURL). 로그인·방 멤버 필요 |
| `GET /api/memories/<id>/image?k=열쇠` | 사진 원본(JPEG). `imageUrl` 에 들어 있는 추측 불가능한 열쇠가 맞을 때만 내줍니다(번호만으로 남의 사진을 훑지 못하게) |
| `DELETE /api/memories/<id>` | 추억 삭제(올린 본인 또는 방 멤버) |
| `POST /api/memories/<id>/like` | 하트 토글 → `{liked, likeCount}` |
| `POST /api/memories/<id>/comments` | 댓글 달기 — `{text}` → `{commentId, comments, commentCount}` |

- **계정 삭제 시**: 내가 누른 하트는 지우고, 내가 올린 추억·댓글은 방에 남기되 계정 연결만 끊습니다. 같은 방에 남은 계정이 없으면 방과 함께 추억·사진·하트·댓글까지 모두 지워집니다.

### ✅ 2026-12-21 — Supabase 무료 플랜 연결로 영구 보관 (Render 무료 유지)

- 위 경고는 **환경변수가 없을 때(로컬 SQLite 모드)** 기준입니다. Render 에 `SUPABASE_URL`·`SUPABASE_SERVICE_ROLE_KEY` 를 넣으면
  계정·방·추억 사진이 **Supabase 무료 플랜**에 남아 재배포·재시작에도 사라지지 않습니다(위 “🗄️ Supabase 무료 플랜 보관” 참고).
- 아래 유료 디스크 방법은 Supabase 로 충분하지 않을 때의 대안으로 남겨 둡니다.

- 지금 저장은 **서버 안 SQLite 파일 하나(`couple.sqlite3`, BLOB)** 뿐이고, Render 무료 플랜은 **영구 디스크가 없어 재배포·재시작 때 서버 파일이 통째로 초기화**됩니다. 추억 사진도 예외가 아닙니다.
- **당분간 테스트·초기 사용에는 충분**하지만, 실제 커플이 사진을 오래 보관하려면 아래 중 하나가 필요합니다.
  1. **(가장 간단) 유료 플랜 + 디스크**: Render `Starter`(월 $7 정도) + Disk 1GB를 `/var/data` 에 붙이고 `DATA_DIR=/var/data` — 1080px 압축 사진(장당 보통 100~400KB)이면 1GB에 **수천 장**이 들어갑니다. 이 경우 별도 외부 스토리지 없이 지금 구조 그대로 영구 보관됩니다.
  2. **(확장용) 외부 스토리지 + 외부 DB**: 사진은 Cloudflare R2 · AWS S3 · Supabase Storage 같은 오브젝트 스토리지에, 목록·하트·댓글은 Supabase/Neon(Postgres)로 옮기는 방법. 무료 한도가 있지만(예: R2 10GB) 계정·설정이 늘어납니다.
- 이번 변경은 **로컬 코드에만 반영**했고 GitHub/Render 배포와 `downloads/*.zip` 교체는 아직 하지 않았습니다. 배포 전에 `privacy-policy.html`(서버 방침의 저장 정보 목록)에도 **추억 사진·제목·장소·댓글**을 추가하고, 플레이 콘솔 데이터 보안의 사진·동영상 항목을 확인해야 합니다.

---

## 0) 준비 (한 번만, 5분)

1. **GitHub 계정** — 없으면 `https://github.com` 에서 무료 가입 (자세한 순서는 `projects/privacy-pages/README.md` 참고)
2. **Render 계정** — `https://render.com` → 오른쪽 위 **Get Started** → **GitHub** 로 계속 → 권한 허용(**Authorize**)
   - 카드 등록 없이 무료로 시작합니다.

## 1) GitHub에 저장소 만들고 파일 올리기

1. GitHub 오른쪽 위 **+** → **New repository**
2. **Repository name**: `couple-dday-server` → **Public** 선택 → **Create repository**
3. **Add file → Upload files** → 이 폴더의 파일을 끌어다 놓습니다
   - 꼭 올릴 것: `app.py`, `app.html`, `requirements.txt`, `render.yaml`, `privacy-policy.html`
   - 같이 올려도 되는 것: `README.md`, `supabase_schema.sql` (Supabase SQL Editor 에 붙여넣을 때 쓰는 스키마)
   - ⚠️ **폴더째 끌지 말고 안의 파일들**을 올려 주세요. 저장소 첫 화면에 `app.py` 가 바로 보여야 정상입니다.
4. 아래 **Commit changes** 클릭

## 2) Render에 연결 (버튼 4~5번)

**방법 A — Blueprint (추천, 설정을 자동으로 읽습니다)**

1. `https://dashboard.render.com` → 위쪽 **New +** → **Blueprint**
2. 목록에서 방금 만든 `couple-dday-server` 저장소 → **Connect**
3. 이름·플랜(`free`)이 채워진 화면이 나오면 **Apply**
4. 상태가 **In progress → Live** 가 될 때까지 2~5분 기다립니다

**방법 B — 직접 만들기 (A가 안 될 때)**

1. **New +** → **Web Service** → `couple-dday-server` 저장소 → **Connect**
2. 아래처럼 채웁니다
   - **Name**: `couple-dday-server`
   - **Region**: `Singapore` (한국에서 가장 빠름)
   - **Branch**: `main`
   - **Runtime**: `Python 3`
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `gunicorn app:app --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 60`
   - **Instance Type**: `Free`
3. **Deploy Web Service** → **Environment** 탭 → **Add Environment Variable** → `PYTHON_VERSION` / `3.12.6` → 저장 후 재배포

## 3) 주소 확인 (3가지)

서비스 화면 위쪽에 주소가 나옵니다. 예: `https://couple-dday-server-abcd.onrender.com`

| 확인 | 주소 뒤에 | 정상이면 |
| --- | --- | --- |
| ① 서버 살아 있음 | `/` | **● 서버 정상 작동 중** 화면 |
| ② 점검용 | `/healthz` | `{"ok":true,"app":"couple-dday","v":3,"db":"supabase"}` (Supabase 모드) 또는 `"db":"sqlite"` (로컬) |
| ③ 방이 실제로 열리는지 | `/app` | 앱 화면(로그인)이 뜸 → 테스트 계정 `review@hoonsglobal.com` / `Review2026!` 로 로그인 → **방 만들기** → 다른 탭/폰에서 **회원가입·코드로 참여** → 두 화면이 같이 바뀌면 성공 |
| ④ 방침 | `/privacy-policy.html` | 우리 둘 개인정보처리방침 |

> ③은 APK를 만들기 전에 서버가 제대로 도는지 확인하는 화면입니다. 폰 두 대로 열어 보면 실제 사용과 거의 같습니다.
> `/app` 은 **끝에 `/` 를 붙이지 마세요** (`/app/` 은 열리지 않습니다).

## 4) 앱에 서버 주소 넣기

1. `projects/couple-dday-app/www/index.html` 을 열고 이 한 줄을 찾습니다
   ```js
   var COUPLE_API_BASE = '';   /* 커플 방 서버 주소 (예: https://couple.hoonsglobal.com) */
   ```
2. 따옴표 안에 3번에서 받은 주소를 넣습니다 (**끝에 `/` 없이, `http` 가 아니라 `https`**)
   ```js
   var COUPLE_API_BASE = 'https://couple-dday-server-abcd.onrender.com';
   ```
3. 그다음 평소처럼 빌드합니다
   ```bash
   npx cap sync android
   ```
4. 폰 2대(또는 폰 + PC의 `/app`)로 방을 만들어 보고, **이름·일정·한마디가 서로 보이면 완료**입니다.

## 무료 플랜에서 꼭 알아 둘 3가지

1. **잠들기**: 15분 동안 아무도 안 쓰면 서버가 잠들어, 다음 첫 접속이 **10~50초** 걸릴 수 있습니다.
   (앱은 그동안 "연결이 잠깐 끊겼어요 · 다시 시도" 로 조용히 기다립니다.)
2. **데이터 초기화**: 무료 플랜은 영구 디스크가 없어서 **재배포·재시작 때 서버 파일이 사라질 수 있습니다.**
   → **Supabase 환경변수를 넣으면 계정·방·추억 데이터는 Supabase 에 남아 재배포에도 보존됩니다.** (SQLite 는 로컬 개발용으로 남는 모드입니다)
   → 심사 통과와 초기 테스트까지는 무료로 충분하고, 실제 사용자가 붙기 시작하면 아래처럼 올리면 됩니다.
3. **무료 사용 시간**: 웹서비스 1개면 한 달 750시간 안에서 계속 켜 둘 수 있습니다.

### 데이터를 영구 보관하려면 (유료 · 월 $7 정도)

1. Render 서비스 → **Settings** → **Instance Type** → `Starter` 로 변경
2. 같은 화면 **Disks** → **Add Disk** → Name `data`, **Mount Path** `/var/data`, Size `1 GB`
3. **Environment** → `DATA_DIR` = `/var/data` 추가 → 저장(재배포)
4. 이제 방 데이터가 재시작해도 남습니다. (`render.yaml` 의 주석 처리된 `DATA_DIR` 부분을 풀어도 됩니다)

## 잘 안 될 때

| 증상 | 확인할 것 |
| --- | --- |
| 빌드 실패 (Build failed) | Logs 탭. `requirements.txt` 가 저장소 **첫 화면**에 있는지, 파일명 오타 없는지 |
| `502` / 한참 안 뜸 | 무료 서버가 깨어나는 중입니다. 30초 뒤 새로고침 |
| 앱에서 "연결이 잠깐 끊겼어요" | ①서버 주소 오타 ②`https` 인지 ③주소 끝 `/` ④서버가 잠들었는지(`/` 열어 보기) |
| `/app` 이 404 | 주소 끝에 `/` 를 붙였는지 |
| 방이 안 보임 | 두 기기가 **같은 6자리 코드**인지. 서버 주소를 바꿨다면 APK를 다시 빌드해야 합니다 |
| `/healthz` 가 `503` (`supabase_unreachable`) · 로그에 `permission denied for table rooms` | Supabase SQL Editor 에서 `supabase_schema.sql` 맨 아래 `service_role` 권한(`grant all privileges on all tables/sequences in schema public to service_role`)을 한 번 실행. 2026-12-21 에 만든 프로젝트에서 표 권한이 자동으로 안 붙어 실제로 필요했던 단계입니다 |

## 참고

- `privacy-policy.html` 은 `projects/privacy-pages/couple-dday.html` 의 **사본**입니다(맨 위 앱 목록 링크만 뺌). 방침 내용을 고칠 때는 세 파일을 같이 고쳐 주세요.
- `app.html` 이 이제 **앱 화면의 원본**입니다(로그인 포함). 고친 뒤 `python3 scripts/build_cd.py` 를 실행하면 APK용 `projects/couple-dday-app/www/index.html` 이 다시 만들어집니다. (예전 `mini-apps/couple-dday/index.html` 은 로그인 없는 옛 미니앱 사본입니다.)
- 무료 Render 플랜은 영구 디스크가 없어서 **재배포하면 서버 파일이 초기화**됩니다. — Supabase 환경변수를 넣으면 계정·방·추억 데이터는 Supabase 에 남습니다. 심사용 테스트 계정도 필요할 때 저절로 다시 만들어집니다.
- Supabase 에 보관하는 정보는 **계정(이메일·해시된 비밀번호·토큰 해시·방 코드·자리·프리미엄 여부·구매 기록)** 과 **방 데이터(이름·날짜·일정·준비 항목·한마디)** 그리고 **추억 타임라인(사진 JPEG·날짜·제목·장소·하트·댓글)** 입니다. 카드·결제 수단 정보나 구매 영수증 원문은 저장하지 않습니다.
- Render·Supabase 모두 HTTPS 이며, 앱과 서버의 통신은 **전송 중 암호화(HTTPS)** 조건을 채웁니다. (플레이 콘솔 데이터 보안에서 "예")
- 올리기 전에 내 PC에서 한 번 점검하려면: `pip install -r requirements.txt` → `python test_app.py` · `python test_supabase.py`
  (임시 폴더에 테스트용 DB를 만들고, Supabase 점검은 로컬 흉내 서버로 확인하므로 실제 데이터는 건드리지 않습니다.)
