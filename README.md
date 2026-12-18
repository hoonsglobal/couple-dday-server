# 🤍 우리 둘 커플 서버 — Render에 올리고 주소 받기

`우리 둘` 앱은 두 사람이 같은 방을 보려면 **작은 서버 하나**가 필요합니다.
이 폴더를 GitHub에 올리고 Render에 연결하면 **`https://…onrender.com` 주소**가 생기고, 그 주소를 앱에 넣으면 끝입니다.
(무료 플랜으로 충분합니다. 카드 등록 없이 시작할 수 있어요.)

## 폴더에 들어 있는 것

| 파일 | 하는 일 |
| --- | --- |
| `app.py` | 서버 본체 (Flask + SQLite). 방·계정(회원가입·로그인·토큰)·프리미엄 저장, `PORT`·`DATA_DIR` 환경변수를 따르고, 앱(APK)에서 부를 수 있게 CORS 를 열어 둡니다 |
| `app.html` | 앱 화면 원본 — 브라우저에서 `/app` 으로 열어 **APK 없이 미리 테스트**할 때 쓰고, `scripts/build_cd.py` 가 이 파일에 광고·결제 브리지를 붙여 APK용 `www/index.html` 을 만듭니다 |
| `requirements.txt` | 서버가 쓰는 파이썬 패키지 (Flask, gunicorn) |
| `render.yaml` | Render 1클릭 배포 설정 (Python 웹서비스 · `gunicorn app:app` · 무료 플랜 · 싱가포르) |
| `privacy-policy.html` | `주소/privacy-policy.html` 로 바로 열리는 개인정보처리방침 |
| `test_app.py` | 올리기 전 점검용 (서버에 올리지 않아도 됩니다) |
| `.gitignore` | DB 파일이 실수로 올라가지 않게 하는 목록 (숨김 파일이라 안 올라가도 괜찮음) |

## 계정 (회원가입·로그인) — 2026-12-18 추가

- 앱은 **이메일 + 비밀번호**로 가입·로그인합니다 (가입 시 닉네임 선택). 비밀번호는 원문 없이 해시로만, 토큰은 해시로만 저장합니다.
- 로그인하면 토큰을 앱에 저장해 두고 `Authorization: Bearer <토큰>` 으로 보냅니다. 토큰 유효기간은 180일입니다.
- 로그인한 계정은 방의 A/B 자리에 `acct-<번호>` 로 앉아, 다른 기기에서 로그인해도 **내 방·자리·프리미엄이 그대로 복원**됩니다.
- 예전에 코드만으로 만든 방(예: `295776`)은 로그인 계정이 **코드로 연결하기 → A/B 선택** 으로 이어받을 수 있습니다 (예전 기기 식별자가 잡고 있던 자리는 로그인 계정이 넘겨받음).
- 인앱결제(광고 제거 `ad_remove`)는 **계정에 프리미엄**으로 저장되어 재설치·기기 변경에도 남고, 같은 방의 연인에게도 적용됩니다.
- **앱 안 계정 삭제(회원탈퇴)**: 연결 탭 → 계정 삭제 → `DELETE /api/auth/me`. 계정·토큰·프리미엄 기록을 지우고, 이 방에 남은 계정이 없으면 방 데이터까지 지웁니다. 연인이 남아 있으면 방은 남기고 내 자리·이름·한마디만 지웁니다.
- **심사 제출용 테스트 계정** — 서버가 처음 뜰 때 자동으로 만듭니다.
  - 이메일 `review@hoonsglobal.com` · 비밀번호 `Review2026!` · 닉네임 `구글심사`
- 계정 API: `POST /api/auth/signup` · `POST /api/auth/login` · `GET /api/auth/me` · `POST /api/auth/logout` · `DELETE /api/auth/me` (또는 `POST /api/auth/me/delete`) · `POST /api/premium`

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
   - 같이 올려도 되는 것: `README.md`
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
| ② 점검용 | `/healthz` | `{"ok":true,"app":"couple-dday","v":3}` |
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
2. **데이터 초기화**: 무료 플랜은 영구 디스크가 없어서 **재배포·재시작 때 방 데이터가 사라질 수 있습니다.**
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

## 참고

- `privacy-policy.html` 은 `projects/privacy-pages/couple-dday.html` 의 **사본**입니다(맨 위 앱 목록 링크만 뺌). 방침 내용을 고칠 때는 세 파일을 같이 고쳐 주세요.
- `app.html` 이 이제 **앱 화면의 원본**입니다(로그인 포함). 고친 뒤 `python3 scripts/build_cd.py` 를 실행하면 APK용 `projects/couple-dday-app/www/index.html` 이 다시 만들어집니다. (예전 `mini-apps/couple-dday/index.html` 은 로그인 없는 옛 미니앱 사본입니다.)
- 서버가 저장하는 것은 **계정(이메일·해시된 비밀번호·토큰·방 코드·프리미엄 여부)** 과 **방 데이터(이름·날짜·일정·준비 항목·한마디)** 뿐입니다. 카드·결제 수단 정보나 구매 영수증 원문은 저장하지 않습니다.
- 무료 Render 플랜은 영구 디스크가 없어 **재배포하면 계정·방 데이터가 모두 사라질 수 있습니다.** 재배포해도 테스트 계정은 저절로 다시 만들어집니다.
- Render가 HTTPS 인증서를 자동으로 붙여 주므로 **전송 중 암호화(HTTPS)** 조건을 채웁니다. (플레이 콘솔 데이터 보안에서 "예")
- 올리기 전에 내 PC에서 한 번 점검하려면: `pip install -r requirements.txt` → `python test_app.py`
  (임시 폴더에 테스트용 DB를 만들어 확인하므로 실제 데이터는 건드리지 않습니다.)
