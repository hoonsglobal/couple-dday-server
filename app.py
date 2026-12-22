"""💐 우리 둘 D-Day — 커플 디데이 · 공유 일정 · 결혼준비 백엔드.

방 하나 = 6자리 코드 하나. 두 사람이 같은 코드로 들어와 같은 방을 본다.

Render 같은 호스팅에 그대로 올릴 수 있게 맞춘 배포용 사본이다.
  - 포트는 환경변수 PORT 를 따른다 (없으면 5061).
  - 저장소는 환경변수로 갈린다.
      · SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY 가 있으면 → Supabase 무료 플랜
        (PostgREST DB + Storage `memories` 버킷)에 방·계정·일정·플랜·추억을 저장한다.
      · 없으면 → 예전처럼 DATA_DIR 아래 SQLite 파일 하나에 저장한다(로컬·테스트용).
  - Capacitor 앱(https://localhost · capacitor://localhost)에서도 부를 수 있게
    모든 응답에 CORS 헤더를 붙이고 OPTIONS 프리플라이트에 바로 답한다.
  - /privacy-policy.html · /healthz · / (상태 화면) 을 함께 제공한다.
    /healthz 는 SUPABASE_URL 이 설정돼 있으면 Supabase DB 에 1행 조회(LIMIT 1)를
    함께 보내 무료 티어의 '7일 미사용 일시정지'를 막는다.

    GET  api/load                 페이지가 처음 열릴 때 받는 고정값
    POST api/room/create          새 방 + 초대 코드(준비 항목 기본값까지 심는다)
    POST api/room/join            코드로 들어가고 내 자리(A/B)를 받는다
    GET  api/room?code=XXXXXX     방 전체 상태
    POST api/room/settings        이름 · 사귄 날 · 결혼 예정일(선택) · 테마
    POST api/room/slot            내 자리(A/B) 정하기 · 바꾸기
    POST api/room/note            오늘의 한마디 + 기분
    POST api/room/event           일정 추가 / 체크 / 삭제
    POST api/room/prep            준비 항목(planId) 추가 / 체크 / 비용 / 삭제
    POST api/room/plan            플랜 주제 추가 / 이름·아이콘 바꾸기 / 삭제

  계정(회원가입·로그인) — 이메일 + 비밀번호, 토큰(Authorization: Bearer …) 인증
    POST   api/auth/signup        회원가입 (닉네임 선택) → 토큰
    POST   api/auth/login         로그인 → 토큰
    GET    api/auth/me            내 계정 정보 (방 코드·프리미엄 상태 포함)
    POST   api/auth/logout        이 기기의 토큰만 지우기
    DELETE api/auth/me            계정 삭제(회원탈퇴) — 방·프리미엄·토큰까지 정리
    POST   api/premium            인앱결제(ad_remove) 완료/복원 → 계정에 프리미엄 저장

  추억 타임라인(사진첩)
    GET    api/memories?code=XXXXXX      추억 목록(최신 날짜 순)
    POST   api/memories                  추억 올리기 (JPEG dataURL)
    GET    api/memories/<id>/image?k=열쇠 사진 원본
    DELETE api/memories/<id>             추억 삭제
    POST   api/memories/<id>/like        하트 토글
    POST   api/memories/<id>/comments    댓글 달기

로그인한 기기는 토큰의 계정("acct-<id>")이 방의 A/B 자리 값이 되어,
다른 기기에서 로그인해도 내 방·자리·프리미엄이 그대로 복원된다.
토큰이 없는 요청은 예전처럼 X-User 헤더(또는 없음)로 동작한다.

값은 로컬에서는 DATA_DIR 아래 SQLite 파일 하나에 둔다. 요청마다 새로 뜨는
프로세스라 파일만이 남고, WAL + BEGIN IMMEDIATE 로 겹치는 요청도 안전하다.
Supabase 모드에서는 표준 라이브러리(urllib)로 PostgREST 와 Storage 를 부른다
(추가 패키지를 설치하지 않는다).
쓰기 라우트는 모두 {ok, room, ...} 를 돌려줘 페이지가 한 번에 다시 그린다.
"""
import base64
import binascii
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

from flask import Flask, jsonify, request, send_from_directory
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
log = logging.getLogger("couple-dday")

# 사진(압축 JPEG dataURL)이 본문에 실리므로 본문 상한을 넉넉하되 정해 둔다.
MEMORY_MAX_BODY = 6 * 1024 * 1024
app.config["MAX_CONTENT_LENGTH"] = MEMORY_MAX_BODY

HERE = os.path.dirname(os.path.abspath(__file__))

# Supabase 요청 하나가 이만큼 안에 답하지 않으면 연결 실패로 본다.
SUPABASE_TIMEOUT = 15
SUPABASE_BUCKET = "memories"


# ── CORS ───────────────────────────────────────────────────────────────
# 앱(APK)은 https://localhost 또는 capacitor://localhost 에서 이 서버의 api/… 를
# 부른다. 브라우저 기준으로는 '다른 출처'라서, 허용 헤더가 없으면 요청이 막힌다.
# 쿠키·세션을 쓰지 않으므로 Access-Control-Allow-Origin: * 로 충분하다.
ALLOW_HEADERS = "Content-Type, Authorization, X-User, Accept, Origin, Cache-Control, Pragma"


@app.after_request
def add_cors_headers(resp):
    """모든 응답(오류 응답 포함)에 CORS 헤더를 붙인다."""
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = ALLOW_HEADERS
    resp.headers["Access-Control-Max-Age"] = "86400"
    return resp


@app.route("/", defaults={"path": ""}, methods=["OPTIONS"])
@app.route("/<path:path>", methods=["OPTIONS"])
def cors_preflight(path=""):
    """프리플라이트(OPTIONS)는 본문 없이 204 로 바로 답한다."""
    return ("", 204)


APP_NAME = "couple-dday"
APP_VERSION = 3

# ── 계정 ──────────────────────────────────────────────────────────────
# 토큰은 180일 동안 유효하다. 앱은 토큰을 기기에 저장해 두고 Bearer 로 보낸다.
# 슬라이딩 만료: 쓰는 동안 남은 기간이 TOKEN_RENEW_DAYS(150일) 미만이 되면
# 인증이 통과할 때 만료일을 지금부터 다시 180일로 늘린다. 남은 기간이 넉넉하면
# 아무것도 쓰지 않는다(매 요청 DB 쓰기 방지).
APP_UID_PREFIX = "acct-"
TOKEN_DAYS = 180
TOKEN_RENEW_DAYS = 150
EMAIL_MAX = 254
NICK_MAX = 20
PW_MIN = 8
PW_MAX = 72
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)+$")
APP_UID_RE = re.compile(r"^acct-\d+$")
# 프리미엄(광고 제거) 인앱 상품. 지금은 이 하나뿐이다.
PREMIUM_SKUS = ("ad_remove",)
# 구글 플레이 심사 제출용 테스트 계정. 서버가 처음 뜰 때 자동으로 만들어 둔다.
REVIEW_EMAIL = "review@hoonsglobal.com"
REVIEW_PASSWORD = "Review2026!"
REVIEW_NICKNAME = "구글심사"

THEMES = ("mint", "peach", "sky")
THEME_DEFAULT = "mint"
# 플랜 주제(우리 플랜)의 아이콘 후보. 페이지의 고르기 목록과 같다.
PLAN_EMOJIS = ("💍", "✈️", "🍽️", "🎁", "🏠", "🐾", "📸", "🎯", "🎂", "🎬", "💰", "🌱")
PLAN_EMOJI_DEFAULT = "🎯"

# 항목 분류는 주제 아이콘마다 조금씩 다르다. 저장은 어느 주제의 분류든 받아 준다(합집합).
CATS_WEDDING = ("상견례", "웨딩홀", "스드메", "본식스냅", "예물·예복", "청첩장", "신혼집", "신혼여행", "기타")
CATS_TRIP = ("항공", "숙소", "일정", "맛집", "준비물", "기타")
CATS_DATE = ("맛집", "카페", "놀이", "전시·공연", "산책", "기타")
CATS_HOME = ("가전·가구", "인테리어", "이사", "청소", "기타")
CATS_GIFT = ("선물", "이벤트", "기타")
CATS_PET = ("병원", "용품", "산책", "기타")
CATS_PHOTO = ("촬영", "의상", "장소", "기타")
CATS_MONEY = ("저축", "지출", "기타")
CATS_GENERIC = ("준비", "예약", "구매", "기타")
CATS_BY_EMOJI = {
    "💍": CATS_WEDDING,
    "✈️": CATS_TRIP,
    "🍽️": CATS_DATE,
    "🏠": CATS_HOME,
    "🎁": CATS_GIFT,
    "🐾": CATS_PET,
    "📸": CATS_PHOTO,
    "🎯": CATS_GENERIC,
    "🎂": CATS_GENERIC,
    "🎬": CATS_DATE,
    "💰": CATS_MONEY,
    "🌱": CATS_GENERIC,
}
PREP_CATS = tuple(sorted({c for cs in CATS_BY_EMOJI.values() for c in cs}))
EVENT_CATS = ("데이트", "기념일", "결혼준비", "기타")
OWNERS = ("both", "A", "B")
MOODS = ("😊", "🥰", "😌", "😴", "🥲", "😤", "✨", "🤍")
# 결혼 예정일은 선택 사항이다. 비워 두면 홈은 '함께한 지 N일'을 크게 보여 준다.
WEDDING_DEFAULT = ""
MAX_COST = 100000000
MAX_EVENTS = 400
MAX_PREP = 400
MAX_PLANS = 20
MAX_PLAN_TITLE = 16
# 추억 타임라인(사진첩) — 사진은 클라이언트가 1080px JPEG로 줄여 올린다.
MAX_MEMORIES = 300
MAX_MEMORY_TITLE = 60
MAX_MEMORY_PLACE = 40
MAX_MEMORY_COMMENT = 200
MAX_MEMORY_COMMENTS = 300
MAX_MEMORY_IMAGE_BYTES = 1500000  # 압축된 JPEG 원본 바이트 상한 (보통 1080px·q0.82 = 100~400KB)

# 새 방에 심는 기본 주제와 그 체크리스트. 첫 번째(결혼준비)가 기본으로 열린다.
SEED_PLANS = (
    ("결혼준비", "💍", (
        ("상견례 날 잡기", "상견례"),
        ("웨딩홀 투어하고 계약하기", "웨딩홀"),
        ("스드메(스튜디오·드레스·메이크업) 예약", "스드메"),
        ("본식 스냅 작가 섭외", "본식스냅"),
        ("예물 반지 맞추기", "예물·예복"),
        ("신랑·신부 예복 준비", "예물·예복"),
        ("청첩장 만들고 보내기", "청첩장"),
        ("신혼집 구하고 이사 날 잡기", "신혼집"),
        ("신혼여행 예약", "신혼여행"),
        ("혼인신고 챙기기", "기타"),
    )),
    ("여행가기", "✈️", (
        ("가고 싶은 여행지 정하기", "일정"),
        ("숙소 잡기", "숙소"),
        ("항공권 알아보기", "항공"),
    )),
    ("데이트 버킷", "🍽️", (
        ("가 보고 싶은 맛집 적어 두기", "맛집"),
        ("주말에 한 번 나들이 가기", "산책"),
    )),
)

CODE_RE = re.compile(r"^\d{6}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
UID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_CTRL = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u2028\u2029]")
_SPACES = re.compile(r"\s+")

SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms (
  code         TEXT PRIMARY KEY,
  name_a       TEXT NOT NULL DEFAULT '',
  name_b       TEXT NOT NULL DEFAULT '',
  start_date   TEXT NOT NULL DEFAULT '',
  wedding_date TEXT NOT NULL DEFAULT '',
  theme        TEXT NOT NULL DEFAULT 'mint',
  slot_a       TEXT NOT NULL DEFAULT '',
  slot_b       TEXT NOT NULL DEFAULT '',
  plans_ready  INTEGER NOT NULL DEFAULT 0,
  created_at   INTEGER NOT NULL DEFAULT 0,
  updated_at   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS notes (
  code       TEXT NOT NULL,
  slot       TEXT NOT NULL,
  text       TEXT NOT NULL DEFAULT '',
  mood       TEXT NOT NULL DEFAULT '',
  updated_at INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (code, slot)
);
CREATE TABLE IF NOT EXISTS events (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  code       TEXT NOT NULL,
  date       TEXT NOT NULL,
  time       TEXT NOT NULL DEFAULT '',
  title      TEXT NOT NULL,
  category   TEXT NOT NULL DEFAULT '데이트',
  who        TEXT NOT NULL DEFAULT 'both',
  done       INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_events_code ON events (code, date, id);
CREATE TABLE IF NOT EXISTS plans (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  code       TEXT NOT NULL,
  title      TEXT NOT NULL,
  emoji      TEXT NOT NULL DEFAULT '🎯',
  sort       INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_plans_code ON plans (code, sort, id);
CREATE TABLE IF NOT EXISTS prep (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  code       TEXT NOT NULL,
  plan_id    INTEGER NOT NULL DEFAULT 0,
  title      TEXT NOT NULL,
  category   TEXT NOT NULL DEFAULT '기타',
  owner      TEXT NOT NULL DEFAULT 'both',
  cost       INTEGER NOT NULL DEFAULT 0,
  done       INTEGER NOT NULL DEFAULT 0,
  sort       INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_prep_code ON prep (code, sort, id);
CREATE TABLE IF NOT EXISTS users (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  email      TEXT NOT NULL UNIQUE,
  pw_hash    TEXT NOT NULL,
  nickname   TEXT NOT NULL DEFAULT '',
  room_code  TEXT NOT NULL DEFAULT '',
  slot       TEXT NOT NULL DEFAULT '',
  premium    INTEGER NOT NULL DEFAULT 0,
  premium_at INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS auth_tokens (
  token_hash TEXT PRIMARY KEY,
  user_id    INTEGER NOT NULL,
  created_at INTEGER NOT NULL DEFAULT 0,
  expires_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tokens_user ON auth_tokens (user_id);
CREATE TABLE IF NOT EXISTS purchases (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id    INTEGER NOT NULL,
  sku        TEXT NOT NULL,
  source     TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS memories (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  code        TEXT NOT NULL,
  date        TEXT NOT NULL,
  title       TEXT NOT NULL DEFAULT '',
  place       TEXT NOT NULL DEFAULT '',
  image_key   TEXT NOT NULL DEFAULT '',
  author_uid  TEXT NOT NULL DEFAULT '',
  author_slot TEXT NOT NULL DEFAULT '',
  created_at  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_memories_code ON memories (code, date DESC, id DESC);
CREATE TABLE IF NOT EXISTS memory_images (
  memory_id INTEGER PRIMARY KEY,
  mime      TEXT NOT NULL DEFAULT 'image/jpeg',
  size      INTEGER NOT NULL DEFAULT 0,
  bytes     BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_likes (
  memory_id  INTEGER NOT NULL,
  uid        TEXT NOT NULL,
  created_at INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (memory_id, uid)
);
CREATE INDEX IF NOT EXISTS idx_memory_likes_uid ON memory_likes (uid);
CREATE TABLE IF NOT EXISTS memory_comments (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  memory_id  INTEGER NOT NULL,
  uid        TEXT NOT NULL DEFAULT '',
  slot       TEXT NOT NULL DEFAULT '',
  text       TEXT NOT NULL,
  created_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_memory_comments_mem ON memory_comments (memory_id, id);
"""


# ── 값 다듬기 ───────────────────────────────────────────────────────────

def s_text(raw, hi, lo=1):
    """제어문자·겹공백을 정리한 문자열. 길이가 범위를 벗어나면 None."""
    if not isinstance(raw, str):
        return None
    s = _SPACES.sub(" ", _CTRL.sub("", raw)).strip()
    if len(s) < lo or len(s) > hi:
        return None
    return s


def s_date(raw, allow_empty=False):
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return "" if allow_empty else None
    if not DATE_RE.match(s):
        return None
    try:
        y, m, d = (int(x) for x in s.split("-"))
        date(y, m, d)
    except ValueError:
        return None
    if not (1900 <= y <= 2100):
        return None
    return s


def s_time(raw):
    if raw in (None, ""):
        return ""
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return ""
    return s if TIME_RE.match(s) else None


def s_int(raw, lo, hi):
    """정수만 받는다. bool·소수·문자열은 거부. 빈 값은 0."""
    if raw in (None, ""):
        return 0
    if isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        t = raw.strip().replace(",", "")
        if not t:
            return 0
        if not re.match(r"^-?\d+$", t):
            return None
        raw = int(t)
    if not isinstance(raw, int):
        return None
    if raw < lo or raw > hi:
        return None
    return raw


def _emoji_key(s):
    """이모지 비교용 — 보이는 모양을 바꾸지 않는 표시자(FE0F, ZWJ)를 빼고 본다."""
    return s.replace("\ufe0f", "").replace("\u200d", "").strip()


def s_emoji(raw, default=""):
    """허용한 아이콘 중 하나면 그 정식 표기로 돌려준다. 아니면 None."""
    if raw in (None, ""):
        return default
    if not isinstance(raw, str):
        return None
    key = _emoji_key(raw)
    if not key:
        return default
    for e in PLAN_EMOJIS:
        if _emoji_key(e) == key:
            return e
    return None


def norm_code(raw):
    if not isinstance(raw, str):
        return None
    s = _SPACES.sub("", raw).replace("-", "")
    return s if CODE_RE.match(s) else None


def body_json():
    """JSON 본문을 읽는다. Content-Type 이 없어도 JSON 이면 받아 준다."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raw = request.get_data(cache=True) or b""
        if raw.strip():
            try:
                data = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                data = None
    return data if isinstance(data, dict) else {}


def bad(msg, status=400, reason="invalid"):
    return jsonify(ok=False, error=msg, reason=reason), status


@app.errorhandler(413)
def body_too_large(e):
    """본문 상한을 넘겼을 때도 앱이 읽을 수 있게 JSON 으로 답한다."""
    return bad("올리려는 내용이 너무 커요. 사진을 조금 작게 줄여 주세요", 413, reason="too_large")


# ── 계정·토큰 ──────────────────────────────────────────────────────────

def norm_email(raw):
    """이메일을 소문자로 다듬는다. 형식이 틀리면 None."""
    if not isinstance(raw, str):
        return None
    s = raw.strip().lower()
    if len(s) < 5 or len(s) > EMAIL_MAX or not EMAIL_RE.match(s):
        return None
    return s


def pw_problem(pw):
    """비밀번호 규칙(8~72자, 영문·숫자 각 1개 이상). 괜찮으면 None."""
    if not isinstance(pw, str) or not pw:
        return "비밀번호를 넣어 주세요"
    if len(pw) < PW_MIN or len(pw) > PW_MAX:
        return "비밀번호는 %d~%d자로 넣어 주세요" % (PW_MIN, PW_MAX)
    if _CTRL.search(pw):
        return "비밀번호에 쓸 수 없는 문자가 들어 있어요"
    if not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
        return "비밀번호에는 영문과 숫자가 각 하나 이상 들어가야 해요"
    return None


def hash_token(tok):
    """토큰은 원문을 저장하지 않고 해시만 둔다."""
    return hashlib.sha256(tok.encode("utf-8")).hexdigest()


def account_uid(user_id):
    """계정이 방의 A/B 자리에 들어갈 때 쓰는 값. 예) acct-12"""
    return "%s%d" % (APP_UID_PREFIX, int(user_id))


def is_account_uid(value):
    return bool(value) and bool(APP_UID_RE.match(value))


def bearer_token():
    h = (request.headers.get("Authorization") or "").strip()
    if h[:7].lower() == "bearer ":
        return h[7:].strip()
    return ""


def token_renew_due(expires_at, now):
    """남은 기간이 TOKEN_RENEW_DAYS 미만이면 만료 연장이 필요하다."""
    return int(expires_at or 0) - int(now) < TOKEN_RENEW_DAYS * 86400


def extend_token_if_due(store, token_hash, expires_at, now):
    """슬라이딩 만료 — 임박한 토큰만 지금부터 TOKEN_DAYS 로 다시 늘린다.

    충분히 남았으면 아무것도 쓰지 않고, 연장이 실패해도 이 요청은 그대로 통과시킨다.
    """
    if not token_renew_due(expires_at, now):
        return False
    try:
        store.token_extend(token_hash, int(now) + TOKEN_DAYS * 86400)
        return True
    except Exception as e:  # 저장소가 잠깐 막혀도 로그인/요청 자체는 깨지 않는다
        try:
            log.warning("token_extend 실패: %s", e)
        except Exception:
            pass
        return False


def auth_user(store):
    """이 요청의 토큰이 가리키는 계정. 없거나 만료면 None.

    인증이 통과하면 토큰 만료를 슬라이딩 연장한다(남은 기간 150일 미만일 때만).
    """
    tok = bearer_token()
    if not tok:
        return None
    now = int(time.time())
    token_hash = hash_token(tok)
    row = store.user_by_token(token_hash, now)
    if row is not None:
        extend_token_if_due(store, token_hash, row.get("_token_expires_at"), now)
    return row


def caller_uid(store=None):
    """이 요청의 사람 식별자. 로그인했으면 계정("acct-<id>"), 아니면 X-User 헤더."""
    if store is not None:
        acct = auth_user(store)
        if acct is not None:
            return account_uid(acct["id"])
    h = (request.headers.get("X-User") or "").strip()
    return h if UID_RE.match(h) else ""


def user_payload(row):
    """밖으로 내보내는 계정 모양. 비밀번호 해시는 절대 들어가지 않는다."""
    return {
        "id": row["id"],
        "email": row["email"],
        "nickname": row["nickname"],
        "roomCode": row["room_code"],
        "slot": row["slot"],
        "premium": bool(row["premium"]),
        "premiumAt": row["premium_at"],
        "createdAt": row["created_at"],
    }


def start_session(store, user_id):
    """새 토큰을 만든다. Tx 안에서 부른다."""
    now = int(time.time())
    tok = secrets.token_urlsafe(32)
    store.token_insert(hash_token(tok), int(user_id), now, now + TOKEN_DAYS * 86400)
    return tok


def seed_review_user(conn):
    """구글 플레이 심사용 테스트 계정을 아직 없으면 하나 만들어 둔다(SQLite)."""
    try:
        if conn.execute("SELECT 1 FROM users WHERE email=?", (REVIEW_EMAIL,)).fetchone():
            return
        now = int(time.time())
        with Tx(conn):
            if conn.execute("SELECT 1 FROM users WHERE email=?", (REVIEW_EMAIL,)).fetchone():
                return
            conn.execute(
                "INSERT INTO users (email, pw_hash, nickname, created_at, updated_at) VALUES (?,?,?,?,?)",
                (REVIEW_EMAIL, generate_password_hash(REVIEW_PASSWORD), REVIEW_NICKNAME, now, now),
            )
    except sqlite3.Error:
        pass  # 겹쳐서 먼저 만들었거나 잠깐 잠긴 것뿐이면 그냥 넘어간다


def ensure_review_user(store):
    """심사용 계정이 아직 없으면 만든다 (Supabase 모드처럼 첫 기동 시점이 없을 때)."""
    try:
        if store.user_by_email(REVIEW_EMAIL):
            return
        now = int(time.time())
        with store.tx():
            if store.user_by_email(REVIEW_EMAIL):
                return
            store.user_insert({
                "email": REVIEW_EMAIL,
                "pw_hash": generate_password_hash(REVIEW_PASSWORD),
                "nickname": REVIEW_NICKNAME,
                "created_at": now,
                "updated_at": now,
            })
    except DuplicateEmail:
        pass


# ── 저장소 (SQLite ↔ Supabase) ─────────────────────────────────────────
# 라우트는 store.xxx() 만 부르고, 환경변수(SUPABASE_URL·SUPABASE_SERVICE_ROLE_KEY)에
# 따라 아래 둘 중 하나가 열린다. 두 저장소가 같은 메서드 이름을 갖는다.

class DuplicateEmail(Exception):
    """이미 가입된 이메일."""


class SupabaseError(Exception):
    """Supabase(PostgREST·Storage) 호출 실패 → 503 JSON 으로 답한다."""


class _CodeTaken(Exception):
    """방 코드가 이미 쓰이고 있어 다른 번호로 다시 뽑는다."""


def supabase_config():
    url = (os.environ.get("SUPABASE_URL") or "").strip().rstrip("/")
    key = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    return url, key


def supabase_enabled():
    """Supabase 모드 조건 — URL 과 서비스 롤 키가 둘 다 있어야 한다."""
    url, key = supabase_config()
    return bool(url and key)


def open_store():
    """이 요청이 쓸 저장소를 연다. Supabase 가 설정돼 있으면 Supabase."""
    if supabase_enabled():
        return SupabaseStore()
    return SqliteStore()


# ── SQLite 저장소 (기본 · 로컬) ────────────────────────────────────────

def db_path():
    base = os.environ.get("DATA_DIR") or HERE
    try:
        os.makedirs(base, exist_ok=True)
    except OSError:
        # DATA_DIR 를 만들 수 없으면(권한·경로 문제) 앱 폴더에 둔다. 그래도 뜨게.
        base = HERE
    return os.path.join(base, "couple.sqlite3")


def db():
    conn = sqlite3.connect(db_path(), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    ensure_columns(conn)
    seed_review_user(conn)
    return conn


def ensure_columns(conn):
    """예전 파일에 없는 칸을 더한다. 이미 있으면 그냥 지나간다(겹쳐도 안전)."""
    for table, column, decl in (
        ("rooms", "plans_ready", "INTEGER NOT NULL DEFAULT 0"),
        ("prep", "plan_id", "INTEGER NOT NULL DEFAULT 0"),
        ("memories", "image_key", "TEXT NOT NULL DEFAULT ''"),
    ):
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(%s)" % table)}
        if column in cols:
            continue
        try:
            conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, decl))
        except sqlite3.OperationalError:
            pass  # 다른 요청이 먼저 붙였다


class Tx:
    """쓰기 한 묶음. BEGIN IMMEDIATE 로 잡아 겹쳐도 서로 덮어쓰지 않는다."""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, et, ev, tb):
        if et is None:
            self.conn.execute("COMMIT")
        else:
            self.conn.execute("ROLLBACK")
        return False


_SQLITE_ROOM_COLS = (
    "name_a", "name_b", "start_date", "wedding_date", "theme",
    "slot_a", "slot_b", "plans_ready", "created_at", "updated_at",
)
_SQLITE_USER_COLS = (
    "email", "pw_hash", "nickname", "room_code", "slot",
    "premium", "premium_at", "created_at", "updated_at",
)
_SQLITE_EVENT_COLS = ("date", "time", "title", "category", "who", "done")
_SQLITE_PLAN_COLS = ("title", "emoji", "sort")
_SQLITE_PREP_COLS = ("plan_id", "title", "category", "owner", "cost", "done", "sort")
_SQLITE_MEMORY_COLS = ("date", "title", "place", "image_key", "author_uid", "author_slot")


class SqliteStore:
    """SQLite 파일 하나에 저장하는 기본 저장소. 기존 동작 그대로."""

    is_remote = False

    def __init__(self):
        self.conn = db()
        self._tx_depth = 0

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass

    @contextlib.contextmanager
    def tx(self):
        """BEGIN IMMEDIATE 한 묶음. 이미 트랜잭션 안이면 SAVEPOINT 로 겹쳐도 안전."""
        if self._tx_depth:
            sp = "sp_%d" % self._tx_depth
            self.conn.execute("SAVEPOINT " + sp)
            self._tx_depth += 1
            try:
                yield
            except BaseException:
                self.conn.execute("ROLLBACK TO " + sp)
                self.conn.execute("RELEASE " + sp)
                raise
            else:
                self.conn.execute("RELEASE " + sp)
            finally:
                self._tx_depth -= 1
            return
        self.conn.execute("BEGIN IMMEDIATE")
        self._tx_depth = 1
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        else:
            self.conn.execute("COMMIT")
        finally:
            self._tx_depth = 0

    def _one(self, sql, args=()):
        r = self.conn.execute(sql, args).fetchone()
        return dict(r) if r is not None else None

    def _all(self, sql, args=()):
        return [dict(r) for r in self.conn.execute(sql, args)]

    # rooms
    def room_get(self, code):
        return self._one("SELECT * FROM rooms WHERE code=?", (code,))

    def room_insert(self, code, fields):
        row = {"code": code}
        for k in _SQLITE_ROOM_COLS:
            if k in fields:
                row[k] = fields[k]
        cols = list(row)
        try:
            self.conn.execute(
                "INSERT INTO rooms (%s) VALUES (%s)" % (", ".join(cols), ", ".join("?" * len(cols))),
                [row[c] for c in cols],
            )
        except sqlite3.IntegrityError:
            return False
        return True

    def room_update(self, code, fields):
        keys = [k for k in fields if k in _SQLITE_ROOM_COLS]
        if not keys:
            return
        self.conn.execute(
            "UPDATE rooms SET %s WHERE code=?" % ", ".join("%s=?" % k for k in keys),
            [fields[k] for k in keys] + [code],
        )

    def room_delete(self, code):
        self.conn.execute("DELETE FROM rooms WHERE code=?", (code,))

    # notes
    def notes_list(self, code):
        return self._all("SELECT slot, text, mood, updated_at FROM notes WHERE code=?", (code,))

    def note_upsert(self, code, slot, text, mood, updated_at):
        self.conn.execute(
            "INSERT INTO notes (code, slot, text, mood, updated_at) VALUES (?,?,?,?,?)"
            " ON CONFLICT(code, slot) DO UPDATE SET"
            " text=excluded.text, mood=excluded.mood, updated_at=excluded.updated_at",
            (code, slot, text, mood, int(updated_at)),
        )

    def note_delete(self, code, slot=None):
        if slot in ("A", "B"):
            self.conn.execute("DELETE FROM notes WHERE code=? AND slot=?", (code, slot))
        else:
            self.conn.execute("DELETE FROM notes WHERE code=?", (code,))

    # events
    def events_list(self, code):
        return self._all(
            "SELECT * FROM events WHERE code=?"
            " ORDER BY date ASC, CASE WHEN time='' THEN 0 ELSE 1 END ASC, time ASC, id ASC",
            (code,),
        )

    def event_count(self, code):
        return self.conn.execute("SELECT COUNT(*) FROM events WHERE code=?", (code,)).fetchone()[0]

    def event_insert(self, fields):
        cur = self.conn.execute(
            "INSERT INTO events (code, date, time, title, category, who, done, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (fields["code"], fields["date"], fields["time"], fields["title"],
             fields["category"], fields["who"], 1 if fields.get("done") else 0,
             int(fields.get("created_at") or 0)),
        )
        return int(cur.lastrowid)

    def event_get(self, eid, code):
        return self._one("SELECT * FROM events WHERE id=? AND code=?", (int(eid), code))

    def event_update(self, eid, fields):
        keys = [k for k in fields if k in _SQLITE_EVENT_COLS]
        if not keys:
            return
        self.conn.execute(
            "UPDATE events SET %s WHERE id=?" % ", ".join("%s=?" % k for k in keys),
            [fields[k] for k in keys] + [int(eid)],
        )

    def event_delete(self, eid):
        self.conn.execute("DELETE FROM events WHERE id=?", (int(eid),))

    def events_delete_code(self, code):
        self.conn.execute("DELETE FROM events WHERE code=?", (code,))

    # plans
    def plans_list(self, code):
        return self._all("SELECT * FROM plans WHERE code=? ORDER BY sort ASC, id ASC", (code,))

    def plan_count(self, code):
        return self.conn.execute("SELECT COUNT(*) FROM plans WHERE code=?", (code,)).fetchone()[0]

    def plan_insert(self, fields):
        cur = self.conn.execute(
            "INSERT INTO plans (code, title, emoji, sort, created_at) VALUES (?,?,?,?,?)",
            (fields["code"], fields["title"], fields["emoji"], int(fields.get("sort") or 0),
             int(fields.get("created_at") or 0)),
        )
        return int(cur.lastrowid)

    def plan_insert_many(self, rows):
        return [self.plan_insert(r) for r in rows]

    def plan_get(self, pid, code):
        return self._one("SELECT * FROM plans WHERE id=? AND code=?", (int(pid), code))

    def plan_update(self, pid, fields):
        keys = [k for k in fields if k in _SQLITE_PLAN_COLS]
        if not keys:
            return
        self.conn.execute(
            "UPDATE plans SET %s WHERE id=?" % ", ".join("%s=?" % k for k in keys),
            [fields[k] for k in keys] + [int(pid)],
        )

    def plan_delete(self, pid):
        self.conn.execute("DELETE FROM plans WHERE id=?", (int(pid),))

    def plans_delete_code(self, code):
        self.conn.execute("DELETE FROM plans WHERE code=?", (code,))

    def plan_max_sort(self, code):
        r = self.conn.execute("SELECT COALESCE(MAX(sort), -1) FROM plans WHERE code=?", (code,)).fetchone()
        return int(r[0] if r is not None else -1)

    def plan_dup(self, code, title, exclude_id=0):
        if exclude_id:
            r = self.conn.execute(
                "SELECT id FROM plans WHERE code=? AND title=? AND id<>?", (code, title, int(exclude_id))
            ).fetchone()
        else:
            r = self.conn.execute(
                "SELECT id FROM plans WHERE code=? AND title=?", (code, title)
            ).fetchone()
        return r is not None

    # prep
    def prep_list(self, code):
        return self._all("SELECT * FROM prep WHERE code=? ORDER BY sort ASC, id ASC", (code,))

    def prep_count(self, code):
        return self.conn.execute("SELECT COUNT(*) FROM prep WHERE code=?", (code,)).fetchone()[0]

    def prep_insert(self, fields):
        cur = self.conn.execute(
            "INSERT INTO prep (code, plan_id, title, category, owner, cost, done, sort, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (fields["code"], int(fields.get("plan_id") or 0), fields["title"], fields["category"],
             fields["owner"], int(fields.get("cost") or 0), 1 if fields.get("done") else 0,
             int(fields.get("sort") or 0), int(fields.get("created_at") or 0)),
        )
        return int(cur.lastrowid)

    def prep_insert_many(self, rows):
        return [self.prep_insert(r) for r in rows]

    def prep_get(self, pid, code):
        return self._one("SELECT * FROM prep WHERE id=? AND code=?", (int(pid), code))

    def prep_update(self, pid, fields):
        keys = [k for k in fields if k in _SQLITE_PREP_COLS]
        if not keys:
            return
        self.conn.execute(
            "UPDATE prep SET %s WHERE id=?" % ", ".join("%s=?" % k for k in keys),
            [fields[k] for k in keys] + [int(pid)],
        )

    def prep_delete(self, pid):
        self.conn.execute("DELETE FROM prep WHERE id=?", (int(pid),))

    def prep_delete_plan(self, code, plan_id):
        self.conn.execute("DELETE FROM prep WHERE code=? AND plan_id=?", (code, int(plan_id)))

    def prep_delete_code(self, code):
        self.conn.execute("DELETE FROM prep WHERE code=?", (code,))

    def prep_max_sort(self, code, plan_id):
        r = self.conn.execute(
            "SELECT COALESCE(MAX(sort), -1) FROM prep WHERE code=? AND plan_id=?", (code, int(plan_id))
        ).fetchone()
        return int(r[0] if r is not None else -1)

    def prep_count_orphans(self, code):
        r = self.conn.execute(
            "SELECT COUNT(*) FROM prep WHERE code=? AND plan_id NOT IN (SELECT id FROM plans WHERE code=?)",
            (code, code),
        ).fetchone()
        return int(r[0])

    def prep_move_orphans(self, code, plan_id):
        self.conn.execute(
            "UPDATE prep SET plan_id=? WHERE code=? AND plan_id NOT IN (SELECT id FROM plans WHERE code=?)",
            (int(plan_id), code, code),
        )

    def prep_move_plan_zero(self, code, plan_id):
        self.conn.execute(
            "UPDATE prep SET plan_id=? WHERE code=? AND plan_id=0", (int(plan_id), code)
        )

    # users
    def user_by_email(self, email):
        return self._one("SELECT * FROM users WHERE email=?", (email,))

    def user_by_id(self, uid):
        return self._one("SELECT * FROM users WHERE id=?", (int(uid),))

    def user_insert(self, fields):
        try:
            cur = self.conn.execute(
                "INSERT INTO users (email, pw_hash, nickname, created_at, updated_at) VALUES (?,?,?,?,?)",
                (fields["email"], fields["pw_hash"], fields.get("nickname") or "",
                 int(fields.get("created_at") or 0), int(fields.get("updated_at") or 0)),
            )
        except sqlite3.IntegrityError:
            raise DuplicateEmail()
        return int(cur.lastrowid)

    def user_update(self, uid, fields):
        keys = [k for k in fields if k in _SQLITE_USER_COLS]
        if not keys:
            return
        self.conn.execute(
            "UPDATE users SET %s WHERE id=?" % ", ".join("%s=?" % k for k in keys),
            [fields[k] for k in keys] + [int(uid)],
        )

    def user_delete(self, uid):
        self.conn.execute("DELETE FROM users WHERE id=?", (int(uid),))

    def users_count_room(self, code):
        return self.conn.execute("SELECT COUNT(*) FROM users WHERE room_code=?", (code,)).fetchone()[0]

    def room_has_premium(self, code):
        r = self.conn.execute(
            "SELECT 1 FROM users WHERE room_code=? AND premium=1 LIMIT 1", (code,)
        ).fetchone()
        return r is not None

    # tokens
    def token_insert(self, token_hash, user_id, created_at, expires_at):
        self.conn.execute(
            "INSERT INTO auth_tokens (token_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)",
            (token_hash, int(user_id), int(created_at), int(expires_at)),
        )

    def user_by_token(self, token_hash, now):
        return self._one(
            "SELECT u.*, t.expires_at AS _token_expires_at FROM auth_tokens t"
            " JOIN users u ON u.id = t.user_id"
            " WHERE t.token_hash=? AND t.expires_at > ?",
            (token_hash, int(now)),
        )

    def token_extend(self, token_hash, new_expires_at):
        """토큰 만료 시각을 늘린다(슬라이딩 연장)."""
        self.conn.execute(
            "UPDATE auth_tokens SET expires_at=? WHERE token_hash=?",
            (int(new_expires_at), token_hash),
        )

    def token_delete(self, token_hash):
        self.conn.execute("DELETE FROM auth_tokens WHERE token_hash=?", (token_hash,))

    def tokens_delete_user(self, user_id):
        self.conn.execute("DELETE FROM auth_tokens WHERE user_id=?", (int(user_id),))

    # purchases
    def purchase_add(self, user_id, sku, source, now):
        self.conn.execute(
            "INSERT INTO purchases (user_id, sku, source, created_at) VALUES (?,?,?,?)",
            (int(user_id), sku, source, int(now)),
        )

    def purchases_delete_user(self, user_id):
        self.conn.execute("DELETE FROM purchases WHERE user_id=?", (int(user_id),))

    # memories
    def memories_list(self, code):
        return self._all("SELECT * FROM memories WHERE code=? ORDER BY date DESC, id DESC", (code,))

    def memory_count(self, code):
        return self.conn.execute("SELECT COUNT(*) FROM memories WHERE code=?", (code,)).fetchone()[0]

    def memory_insert(self, fields):
        cur = self.conn.execute(
            "INSERT INTO memories (code, date, title, place, image_key, author_uid, author_slot, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (fields["code"], fields["date"], fields["title"], fields["place"],
             fields["image_key"], fields["author_uid"], fields["author_slot"],
             int(fields.get("created_at") or 0)),
        )
        return int(cur.lastrowid)

    def memory_get(self, mid):
        return self._one("SELECT * FROM memories WHERE id=?", (int(mid),))

    def memory_update(self, mid, fields):
        keys = [k for k in fields if k in _SQLITE_MEMORY_COLS]
        if not keys:
            return
        self.conn.execute(
            "UPDATE memories SET %s WHERE id=?" % ", ".join("%s=?" % k for k in keys),
            [fields[k] for k in keys] + [int(mid)],
        )

    def memory_delete(self, mid):
        self.conn.execute("DELETE FROM memories WHERE id=?", (int(mid),))

    def memories_delete_code(self, code):
        self.conn.execute("DELETE FROM memories WHERE code=?", (code,))

    def memories_clear_author(self, uid):
        self.conn.execute("UPDATE memories SET author_uid='' WHERE author_uid=?", (uid,))

    # likes
    def likes_list_by_ids(self, ids):
        ids = [int(i) for i in ids]
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        return self._all(
            "SELECT memory_id, uid, created_at FROM memory_likes WHERE memory_id IN (%s)" % marks, ids
        )

    def like_exists(self, mid, uid):
        r = self.conn.execute(
            "SELECT 1 FROM memory_likes WHERE memory_id=? AND uid=?", (int(mid), uid)
        ).fetchone()
        return r is not None

    def like_insert(self, mid, uid, created_at):
        self.conn.execute(
            "INSERT INTO memory_likes (memory_id, uid, created_at) VALUES (?,?,?)",
            (int(mid), uid, int(created_at)),
        )

    def like_delete(self, mid, uid):
        self.conn.execute("DELETE FROM memory_likes WHERE memory_id=? AND uid=?", (int(mid), uid))

    def like_count(self, mid):
        return self.conn.execute(
            "SELECT COUNT(*) FROM memory_likes WHERE memory_id=?", (int(mid),)
        ).fetchone()[0]

    def likes_delete_uid(self, uid):
        self.conn.execute("DELETE FROM memory_likes WHERE uid=?", (uid,))

    def likes_delete_ids(self, ids):
        ids = [int(i) for i in ids]
        if not ids:
            return
        marks = ",".join("?" * len(ids))
        self.conn.execute("DELETE FROM memory_likes WHERE memory_id IN (%s)" % marks, ids)

    # comments
    def comments_list_by_ids(self, ids):
        ids = [int(i) for i in ids]
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        return self._all(
            "SELECT id, memory_id, uid, slot, text, created_at FROM memory_comments"
            " WHERE memory_id IN (%s) ORDER BY id ASC" % marks,
            ids,
        )

    def comment_count(self, mid):
        return self.conn.execute(
            "SELECT COUNT(*) FROM memory_comments WHERE memory_id=?", (int(mid),)
        ).fetchone()[0]

    def comment_insert(self, fields):
        cur = self.conn.execute(
            "INSERT INTO memory_comments (memory_id, uid, slot, text, created_at) VALUES (?,?,?,?,?)",
            (int(fields["memory_id"]), fields["uid"], fields["slot"], fields["text"],
             int(fields.get("created_at") or 0)),
        )
        return int(cur.lastrowid)

    def comment_clear_uid(self, uid):
        self.conn.execute("UPDATE memory_comments SET uid='' WHERE uid=?", (uid,))

    def comments_delete_ids(self, ids):
        ids = [int(i) for i in ids]
        if not ids:
            return
        marks = ",".join("?" * len(ids))
        self.conn.execute("DELETE FROM memory_comments WHERE memory_id IN (%s)" % marks, ids)

    # images (SQLite BLOB)
    def image_put(self, mid, code, data, mime="image/jpeg"):
        self.conn.execute(
            "INSERT INTO memory_images (memory_id, mime, size, bytes) VALUES (?,?,?,?)",
            (int(mid), mime or "image/jpeg", len(data), sqlite3.Binary(bytes(data))),
        )

    def image_get(self, mid, code=None):
        r = self.conn.execute(
            "SELECT mime, bytes FROM memory_images WHERE memory_id=?", (int(mid),)
        ).fetchone()
        if r is None:
            return None
        return (r["mime"] or "image/jpeg"), bytes(r["bytes"])

    def image_remove(self, mid, code=None):
        self.conn.execute("DELETE FROM memory_images WHERE memory_id=?", (int(mid),))

    def image_remove_ids(self, pairs):
        ids = [int(mid) for mid, code in pairs]
        if not ids:
            return
        marks = ",".join("?" * len(ids))
        self.conn.execute("DELETE FROM memory_images WHERE memory_id IN (%s)" % marks, ids)

    def ping(self):
        return self.conn.execute("SELECT 1").fetchone() is not None


# ── Supabase 저장소 (PostgREST + Storage) ──────────────────────────────

def sb_query(params):
    """PostgREST 쿼리 문자열. 필터 연산자(eq.·in.(…)·is.true)와 정렬의 , . * ( ) 를 살린다."""
    return "&".join(
        "%s=%s" % (
            urllib.parse.quote(str(k), safe=""),
            urllib.parse.quote(str(v), safe="(),.*:_-"),
        )
        for k, v in params
    )


_SB_ROOM_COLS = (
    "name_a", "name_b", "start_date", "wedding_date", "theme",
    "slot_a", "slot_b", "plans_ready", "created_at", "updated_at",
    "note_a_text", "note_a_mood", "note_a_at",
    "note_b_text", "note_b_mood", "note_b_at",
)
_SB_EVENT_COLS = ("date", "time", "title", "category", "who", "done")
_SB_PLAN_COLS = ("title", "emoji", "sort")
_SB_PREP_COLS = ("plan_id", "title", "category", "owner", "cost", "done", "sort")
_SB_USER_COLS = ("email", "pw_hash", "nickname", "room_code", "slot",
                 "premium", "premium_at", "updated_at")
_SB_MEMORY_COLS = ("date", "title", "place", "image_key", "author_uid", "author_slot")


class SupabaseStore:
    """Supabase 무료 플랜 저장소 — PostgREST(테이블) + Storage(`memories` 비공개 버킷).

    표준 라이브러리 urllib 만 쓴다(requirements.txt 를 늘리지 않아 배포가 단순하다).
    테이블 구조는 supabase_schema.sql 과 같다.
    - rooms/notes 는 rooms 의 note_* 열에 함께 둔다
    - purchases 는 users.purchases(JSONB)에 쌓는다
    - 추억 사진 JPEG 는 Storage `memories` 버킷의 `<방코드>/<추억id>.jpg` 로 둔다
      (비공개 버킷 — 서버가 image_key 를 확인한 뒤 프록시로 내려준다)
    """

    is_remote = True
    BUCKET = SUPABASE_BUCKET

    def __init__(self):
        url, key = supabase_config()
        self.url = url
        self.key = key

    def close(self):
        pass

    @contextlib.contextmanager
    def tx(self):
        # PostgREST 는 요청 하나가 한 트랜잭션이다 — 여러 요청을 묶지 못한다(순서대로 실행).
        yield

    # ── 저수준 HTTP ──
    def _request(self, method, path, body=None, headers=None):
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            if isinstance(body, (bytes, bytearray)):
                data = bytes(body)
            else:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(self.url + path, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=SUPABASE_TIMEOUT) as resp:
                return resp.status, (resp.headers.get("Content-Type", "") or ""), resp.read()
        except urllib.error.HTTPError as err:
            try:
                payload = err.read() or b""
            except Exception:
                payload = b""
            ctype = (err.headers.get("Content-Type", "") if err.headers else "") or ""
            return err.code, ctype, payload
        except (urllib.error.URLError, OSError, ValueError) as err:
            raise SupabaseError("Supabase 연결 실패: %s" % err)

    def _headers(self, prefer=None, extra=None):
        h = {"apikey": self.key, "Authorization": "Bearer " + self.key, "Accept": "application/json"}
        if prefer:
            h["Prefer"] = prefer
        if extra:
            h.update(extra)
        return h

    def _rest(self, method, table, params=None, body=None, prefer=None):
        path = "/rest/v1/" + table
        if params:
            path += "?" + sb_query(params)
        status, ctype, payload = self._request(method, path, body=body, headers=self._headers(prefer=prefer))
        data = None
        if payload:
            try:
                data = json.loads(payload.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                data = None
        return status, data

    @staticmethod
    def _raise_for(status, data, what):
        if status >= 400:
            msg = ""
            if isinstance(data, dict):
                msg = str(data.get("message") or data.get("error") or data.get("msg") or "")
            raise SupabaseError("%s 실패(%s) %s" % (what, status, msg[:160]))

    def _select(self, table, params=None, cols="*", single=False):
        q = [("select", cols)] + list(params or [])
        if single:
            q.append(("limit", "1"))
        status, data = self._rest("GET", table, params=q)
        self._raise_for(status, data, "GET " + table)
        rows = data if isinstance(data, list) else ([] if data is None else [data])
        if single:
            return rows[0] if rows else None
        return rows

    @staticmethod
    def _first(data):
        if isinstance(data, list):
            return data[0] if data else None
        return data if isinstance(data, dict) else None

    def _patch(self, table, params, fields):
        if not fields:
            return None
        status, data = self._rest("PATCH", table, params=params, body=fields, prefer="return=representation")
        self._raise_for(status, data, "PATCH " + table)
        return data

    def _delete(self, table, params):
        status, data = self._rest("DELETE", table, params=params, prefer="return=minimal")
        self._raise_for(status, data, "DELETE " + table)

    # rooms
    def room_get(self, code):
        return self._select("rooms", [("code", "eq." + str(code))], single=True)

    def room_insert(self, code, fields):
        row = {"code": code}
        for k in _SB_ROOM_COLS:
            if k in fields:
                row[k] = fields[k]
        status, data = self._rest("POST", "rooms", body=row, prefer="return=representation")
        if status == 409:
            return False
        self._raise_for(status, data, "rooms insert")
        return True

    def room_update(self, code, fields):
        body = {k: v for k, v in fields.items() if k in _SB_ROOM_COLS}
        self._patch("rooms", [("code", "eq." + str(code))], body)

    def room_delete(self, code):
        self._delete("rooms", [("code", "eq." + str(code))])

    # notes — rooms 의 note_a_* / note_b_* 열에 함께 둔다
    def notes_list(self, code):
        row = self.room_get(code)
        if not row:
            return []
        out = []
        for slot, col in (("A", "a"), ("B", "b")):
            at = int(row.get("note_%s_at" % col) or 0)
            text = row.get("note_%s_text" % col) or ""
            mood = row.get("note_%s_mood" % col) or ""
            if at or text or mood:
                out.append({"slot": slot, "text": text, "mood": mood, "updated_at": at})
        return out

    def note_upsert(self, code, slot, text, mood, updated_at):
        col = "a" if slot == "A" else "b"
        self.room_update(code, {
            "note_%s_text" % col: text,
            "note_%s_mood" % col: mood,
            "note_%s_at" % col: int(updated_at),
        })

    def note_delete(self, code, slot=None):
        cols = [slot.lower()] if slot in ("A", "B") else ["a", "b"]
        fields = {}
        for col in cols:
            fields["note_%s_text" % col] = ""
            fields["note_%s_mood" % col] = ""
            fields["note_%s_at" % col] = 0
        self.room_update(code, fields)

    # events
    def events_list(self, code):
        rows = self._select("events", [("code", "eq." + str(code))])
        rows.sort(key=lambda r: (str(r.get("date") or ""),
                                 0 if not r.get("time") else 1,
                                 str(r.get("time") or ""), int(r["id"])))
        return rows

    def event_count(self, code):
        return len(self._select("events", [("code", "eq." + str(code))], cols="id"))

    def event_insert(self, fields):
        row = {
            "code": fields["code"], "date": fields["date"], "time": fields.get("time") or "",
            "title": fields["title"], "category": fields["category"], "who": fields["who"],
            "done": bool(fields.get("done")), "created_at": int(fields.get("created_at") or 0),
        }
        status, data = self._rest("POST", "events", body=row, prefer="return=representation")
        self._raise_for(status, data, "events insert")
        r = self._first(data)
        if not r or "id" not in r:
            raise SupabaseError("events insert: id 없음")
        return int(r["id"])

    def event_get(self, eid, code):
        return self._select("events", [("id", "eq.%d" % int(eid)), ("code", "eq." + str(code))], single=True)

    def event_update(self, eid, fields):
        body = {k: fields[k] for k in _SB_EVENT_COLS if k in fields}
        if "done" in body:
            body["done"] = bool(body["done"])
        self._patch("events", [("id", "eq.%d" % int(eid))], body)

    def event_delete(self, eid):
        self._delete("events", [("id", "eq.%d" % int(eid))])

    def events_delete_code(self, code):
        self._delete("events", [("code", "eq." + str(code))])

    # plans
    def plans_list(self, code):
        rows = self._select("plans", [("code", "eq." + str(code))])
        rows.sort(key=lambda r: (int(r.get("sort") or 0), int(r["id"])))
        return rows

    def plan_count(self, code):
        return len(self._select("plans", [("code", "eq." + str(code))], cols="id"))

    def plan_insert(self, fields):
        row = {
            "code": fields["code"], "title": fields["title"], "emoji": fields["emoji"],
            "sort": int(fields.get("sort") or 0), "created_at": int(fields.get("created_at") or 0),
        }
        status, data = self._rest("POST", "plans", body=row, prefer="return=representation")
        self._raise_for(status, data, "plans insert")
        r = self._first(data)
        if not r or "id" not in r:
            raise SupabaseError("plans insert: 응답 없음")
        return int(r["id"])

    def plan_insert_many(self, rows):
        if not rows:
            return []
        body = [{
            "code": r["code"], "title": r["title"], "emoji": r["emoji"],
            "sort": int(r.get("sort") or 0), "created_at": int(r.get("created_at") or 0),
        } for r in rows]
        status, data = self._rest("POST", "plans", body=body, prefer="return=representation")
        self._raise_for(status, data, "plans insert")
        got = [r for r in (data if isinstance(data, list) else [data]) if isinstance(r, dict) and "id" in r]
        got.sort(key=lambda r: int(r["id"]))
        return [int(r["id"]) for r in got]

    def plan_get(self, pid, code):
        return self._select("plans", [("id", "eq.%d" % int(pid)), ("code", "eq." + str(code))], single=True)

    def plan_update(self, pid, fields):
        body = {k: fields[k] for k in _SB_PLAN_COLS if k in fields}
        self._patch("plans", [("id", "eq.%d" % int(pid))], body)

    def plan_delete(self, pid):
        self._delete("plans", [("id", "eq.%d" % int(pid))])

    def plans_delete_code(self, code):
        self._delete("plans", [("code", "eq." + str(code))])

    def plan_max_sort(self, code):
        rows = self._select("plans", [("code", "eq." + str(code))], cols="sort")
        return max([int(r.get("sort") or 0) for r in rows], default=-1)

    def plan_dup(self, code, title, exclude_id=0):
        params = [("code", "eq." + str(code)), ("title", "eq." + str(title))]
        if exclude_id:
            params.append(("id", "neq.%d" % int(exclude_id)))
        return self._select("plans", params, cols="id", single=True) is not None

    # prep
    @staticmethod
    def _prep_row(fields):
        return {
            "code": fields["code"], "plan_id": int(fields.get("plan_id") or 0),
            "title": fields["title"], "category": fields["category"], "owner": fields["owner"],
            "cost": int(fields.get("cost") or 0), "done": bool(fields.get("done")),
            "sort": int(fields.get("sort") or 0), "created_at": int(fields.get("created_at") or 0),
        }

    def prep_list(self, code):
        rows = self._select("prep", [("code", "eq." + str(code))])
        rows.sort(key=lambda r: (int(r.get("sort") or 0), int(r["id"])))
        return rows

    def prep_count(self, code):
        return len(self._select("prep", [("code", "eq." + str(code))], cols="id"))

    def prep_insert(self, fields):
        status, data = self._rest("POST", "prep", body=self._prep_row(fields), prefer="return=representation")
        self._raise_for(status, data, "prep insert")
        r = self._first(data)
        if not r or "id" not in r:
            raise SupabaseError("prep insert: 응답 없음")
        return int(r["id"])

    def prep_insert_many(self, rows):
        if not rows:
            return []
        body = [self._prep_row(r) for r in rows]
        status, data = self._rest("POST", "prep", body=body, prefer="return=minimal")
        self._raise_for(status, data, "prep insert")
        return []

    def prep_get(self, pid, code):
        return self._select("prep", [("id", "eq.%d" % int(pid)), ("code", "eq." + str(code))], single=True)

    def prep_update(self, pid, fields):
        body = {}
        for k in _SB_PREP_COLS:
            if k in fields:
                v = fields[k]
                if k == "done":
                    v = bool(v)
                elif k in ("plan_id", "cost", "sort"):
                    v = int(v)
                body[k] = v
        self._patch("prep", [("id", "eq.%d" % int(pid))], body)

    def prep_delete(self, pid):
        self._delete("prep", [("id", "eq.%d" % int(pid))])

    def prep_delete_plan(self, code, plan_id):
        self._delete("prep", [("code", "eq." + str(code)), ("plan_id", "eq.%d" % int(plan_id))])

    def prep_delete_code(self, code):
        self._delete("prep", [("code", "eq." + str(code))])

    def prep_max_sort(self, code, plan_id):
        rows = self._select(
            "prep", [("code", "eq." + str(code)), ("plan_id", "eq.%d" % int(plan_id))], cols="sort"
        )
        return max([int(r.get("sort") or 0) for r in rows], default=-1)

    def prep_count_orphans(self, code):
        plan_ids = {int(r["id"]) for r in self._select("plans", [("code", "eq." + str(code))], cols="id")}
        rows = self._select("prep", [("code", "eq." + str(code))], cols="plan_id")
        return sum(1 for r in rows if int(r.get("plan_id") or 0) not in plan_ids)

    def prep_move_orphans(self, code, plan_id):
        plan_ids = {int(r["id"]) for r in self._select("plans", [("code", "eq." + str(code))], cols="id")}
        rows = self._select("prep", [("code", "eq." + str(code))], cols="id,plan_id")
        orphan_ids = [int(r["id"]) for r in rows if int(r.get("plan_id") or 0) not in plan_ids]
        if not orphan_ids:
            return
        self._patch(
            "prep",
            [("code", "eq." + str(code)), ("id", "in.(%s)" % ",".join(str(i) for i in orphan_ids))],
            {"plan_id": int(plan_id)},
        )

    def prep_move_plan_zero(self, code, plan_id):
        self._patch("prep", [("code", "eq." + str(code)), ("plan_id", "eq.0")], {"plan_id": int(plan_id)})

    # users
    def user_by_email(self, email):
        return self._select("users", [("email", "eq." + str(email))], single=True)

    def user_by_id(self, uid):
        return self._select("users", [("id", "eq.%d" % int(uid))], single=True)

    def user_insert(self, fields):
        row = {
            "email": fields["email"], "pw_hash": fields["pw_hash"],
            "nickname": fields.get("nickname") or "",
            "created_at": int(fields.get("created_at") or 0),
            "updated_at": int(fields.get("updated_at") or 0),
        }
        status, data = self._rest("POST", "users", body=row, prefer="return=representation")
        if status == 409:
            raise DuplicateEmail()
        self._raise_for(status, data, "users insert")
        r = self._first(data)
        if not r or "id" not in r:
            raise SupabaseError("users insert: 응답 없음")
        return int(r["id"])

    def user_update(self, uid, fields):
        body = {}
        for k in _SB_USER_COLS:
            if k in fields:
                v = fields[k]
                if k == "premium":
                    v = bool(v)
                elif k in ("premium_at", "updated_at"):
                    v = int(v)
                body[k] = v
        self._patch("users", [("id", "eq.%d" % int(uid))], body)

    def user_delete(self, uid):
        self._delete("users", [("id", "eq.%d" % int(uid))])

    def users_count_room(self, code):
        return len(self._select("users", [("room_code", "eq." + str(code))], cols="id"))

    def room_has_premium(self, code):
        return self._select(
            "users", [("room_code", "eq." + str(code)), ("premium", "is.true")], cols="id", single=True
        ) is not None

    # tokens
    def token_insert(self, token_hash, user_id, created_at, expires_at):
        row = {
            "token_hash": token_hash, "user_id": int(user_id),
            "created_at": int(created_at), "expires_at": int(expires_at),
        }
        status, data = self._rest("POST", "auth_tokens", body=row, prefer="return=minimal")
        self._raise_for(status, data, "auth_tokens insert")

    def user_by_token(self, token_hash, now):
        t = self._select(
            "auth_tokens",
            [("token_hash", "eq." + str(token_hash)), ("expires_at", "gt.%d" % int(now))],
            single=True,
        )
        if not t:
            return None
        row = self.user_by_id(int(t["user_id"]))
        if row is not None:
            row["_token_expires_at"] = int(t.get("expires_at") or 0)
        return row

    def token_extend(self, token_hash, new_expires_at):
        """토큰 만료 시각을 늘린다(슬라이딩 연장)."""
        self._patch("auth_tokens", [("token_hash", "eq." + str(token_hash))],
                    {"expires_at": int(new_expires_at)})

    def token_delete(self, token_hash):
        self._delete("auth_tokens", [("token_hash", "eq." + str(token_hash))])

    def tokens_delete_user(self, user_id):
        self._delete("auth_tokens", [("user_id", "eq.%d" % int(user_id))])

    # purchases — users.purchases(JSONB 배열)에 쌓는다
    def purchase_add(self, user_id, sku, source, now):
        u = self.user_by_id(user_id)
        arr = list((u or {}).get("purchases") or [])
        arr.append({"sku": sku, "source": source, "created_at": int(now)})
        self._patch("users", [("id", "eq.%d" % int(user_id))], {"purchases": arr})

    def purchases_delete_user(self, user_id):
        if self.user_by_id(user_id) is not None:
            self._patch("users", [("id", "eq.%d" % int(user_id))], {"purchases": []})

    # memories
    def memories_list(self, code):
        rows = self._select("memories", [("code", "eq." + str(code))])
        rows.sort(key=lambda r: (str(r.get("date") or ""), int(r["id"])), reverse=True)
        return rows

    def memory_count(self, code):
        return len(self._select("memories", [("code", "eq." + str(code))], cols="id"))

    def memory_insert(self, fields):
        row = {
            "code": fields["code"], "date": fields["date"], "title": fields.get("title") or "",
            "place": fields.get("place") or "", "image_key": fields["image_key"],
            "author_uid": fields["author_uid"], "author_slot": fields["author_slot"],
            "created_at": int(fields.get("created_at") or 0),
        }
        status, data = self._rest("POST", "memories", body=row, prefer="return=representation")
        self._raise_for(status, data, "memories insert")
        r = self._first(data)
        if not r or "id" not in r:
            raise SupabaseError("memories insert: 응답 없음")
        return int(r["id"])

    def memory_get(self, mid):
        return self._select("memories", [("id", "eq.%d" % int(mid))], single=True)

    def memory_update(self, mid, fields):
        body = {k: fields[k] for k in _SB_MEMORY_COLS if k in fields}
        self._patch("memories", [("id", "eq.%d" % int(mid))], body)

    def memory_delete(self, mid):
        self._delete("memories", [("id", "eq.%d" % int(mid))])

    def memories_delete_code(self, code):
        self._delete("memories", [("code", "eq." + str(code))])

    def memories_clear_author(self, uid):
        if not uid:
            return
        self._patch("memories", [("author_uid", "eq." + str(uid))], {"author_uid": ""})

    # likes
    def likes_list_by_ids(self, ids):
        ids = [int(i) for i in ids]
        if not ids:
            return []
        return self._select("memory_likes", [("memory_id", "in.(%s)" % ",".join(str(i) for i in ids))])

    def like_exists(self, mid, uid):
        return self._select(
            "memory_likes", [("memory_id", "eq.%d" % int(mid)), ("uid", "eq." + str(uid))], single=True
        ) is not None

    def like_insert(self, mid, uid, created_at):
        row = {"memory_id": int(mid), "uid": uid, "created_at": int(created_at)}
        status, data = self._rest(
            "POST", "memory_likes", body=row, prefer="resolution=ignore-duplicates,return=minimal"
        )
        if status == 409:
            return
        self._raise_for(status, data, "memory_likes insert")

    def like_delete(self, mid, uid):
        self._delete("memory_likes", [("memory_id", "eq.%d" % int(mid)), ("uid", "eq." + str(uid))])

    def like_count(self, mid):
        return len(self._select("memory_likes", [("memory_id", "eq.%d" % int(mid))], cols="memory_id"))

    def likes_delete_uid(self, uid):
        if not uid:
            return
        self._delete("memory_likes", [("uid", "eq." + str(uid))])

    def likes_delete_ids(self, ids):
        ids = [int(i) for i in ids]
        if not ids:
            return
        self._delete("memory_likes", [("memory_id", "in.(%s)" % ",".join(str(i) for i in ids))])

    # comments
    def comments_list_by_ids(self, ids):
        ids = [int(i) for i in ids]
        if not ids:
            return []
        rows = self._select("memory_comments", [("memory_id", "in.(%s)" % ",".join(str(i) for i in ids))])
        rows.sort(key=lambda r: int(r["id"]))
        return rows

    def comment_count(self, mid):
        return len(self._select("memory_comments", [("memory_id", "eq.%d" % int(mid))], cols="id"))

    def comment_insert(self, fields):
        row = {
            "memory_id": int(fields["memory_id"]), "uid": fields["uid"],
            "slot": fields["slot"], "text": fields["text"],
            "created_at": int(fields.get("created_at") or 0),
        }
        status, data = self._rest("POST", "memory_comments", body=row, prefer="return=representation")
        self._raise_for(status, data, "memory_comments insert")
        r = self._first(data)
        if not r or "id" not in r:
            raise SupabaseError("memory_comments insert: 응답 없음")
        return int(r["id"])

    def comment_clear_uid(self, uid):
        if not uid:
            return
        self._patch("memory_comments", [("uid", "eq." + str(uid))], {"uid": ""})

    def comments_delete_ids(self, ids):
        ids = [int(i) for i in ids]
        if not ids:
            return
        self._delete("memory_comments", [("memory_id", "in.(%s)" % ",".join(str(i) for i in ids))])

    # images — Storage `memories` 버킷(비공개), 객체 경로 `<방코드>/<추억id>.jpg`
    @staticmethod
    def _image_path(mid, code):
        return "%s/%d.jpg" % (str(code), int(mid))

    def image_put(self, mid, code, data, mime="image/jpeg"):
        path = "/storage/v1/object/%s/%s" % (self.BUCKET, self._image_path(mid, code))
        hdrs = self._headers(extra={"Content-Type": mime or "image/jpeg", "x-upsert": "true"})
        status, ctype, payload = self._request("POST", path, body=bytes(data), headers=hdrs)
        if status >= 400:
            txt = payload.decode("utf-8", "ignore")[:160]
            raise SupabaseError("사진 업로드 실패(%s) %s" % (status, txt))

    def image_get(self, mid, code=None):
        if not code:
            return None
        path = "/storage/v1/object/authenticated/%s/%s" % (self.BUCKET, self._image_path(mid, code))
        status, ctype, payload = self._request(
            "GET", path, headers=self._headers(extra={"Accept": "*/*"})
        )
        if status == 404:
            return None
        if status == 400:
            txt = payload.decode("utf-8", "ignore")
            if '"404"' in txt or "not found" in txt.lower():
                return None
            raise SupabaseError("사진 조회 실패(400) " + txt[:160])
        if status >= 400:
            raise SupabaseError("사진 조회 실패(%s)" % status)
        mime = (ctype.split(";")[0] or "").strip() or "image/jpeg"
        return mime, payload

    def image_remove(self, mid, code=None):
        if not code:
            return
        path = "/storage/v1/object/%s/%s" % (self.BUCKET, self._image_path(mid, code))
        status, ctype, payload = self._request("DELETE", path, headers=self._headers())
        if status >= 400 and status != 404:
            raise SupabaseError("사진 삭제 실패(%s)" % status)

    def image_remove_ids(self, pairs):
        items = [(int(mid), code) for mid, code in pairs if code]
        if not items:
            return
        if len(items) == 1:
            self.image_remove(items[0][0], items[0][1])
            return
        paths = [self._image_path(mid, code) for mid, code in items]
        status, ctype, payload = self._request(
            "DELETE", "/storage/v1/object/%s" % self.BUCKET,
            body={"prefixes": paths}, headers=self._headers(),
        )
        if status >= 400:
            # 한꺼번에 지우기가 막히면 하나씩 지운다.
            for mid, code in items:
                self.image_remove(mid, code)

    def ping(self):
        """가벼운 1행 조회 — 무료 티어 '7일 미사용 일시정지' 방지용."""
        status, data = self._rest("GET", "rooms", params=[("select", "code"), ("limit", "1")])
        self._raise_for(status, data, "healthz ping")
        return True


@app.errorhandler(SupabaseError)
def supabase_error(e):
    """Supabase 가 잠깐 답하지 못했을 때도 앱이 읽을 수 있게 JSON 503 으로 답한다."""
    return bad("서버 저장소에 잠깐 연결하지 못했어요. 다시 시도해 주세요", 503, reason="db_error")


# ── 저장소 공통 동작 ───────────────────────────────────────────────────

def touch(store, code):
    store.room_update(code, {"updated_at": int(time.time())})


def room_row(store, code):
    return store.room_get(code)


def wedding_plan_id(store, code):
    """결혼준비 주제의 id. 없으면 첫 주제, 그것도 없으면 0."""
    plans = store.plans_list(code)
    if not plans:
        return 0
    for p in plans:
        if p["title"] == "결혼준비":
            return int(p["id"])
    return int(plans[0]["id"])


def seed_plans(store, code, now=None, move_items=False):
    """기본 주제 셋을 심는다. move_items 면 이미 있던 항목을 첫 주제로 옮긴다(예전 방)."""
    now = int(time.time()) if now is None else now
    plan_rows = [
        {"code": code, "title": title, "emoji": emoji, "sort": i, "created_at": now}
        for i, (title, emoji, items) in enumerate(SEED_PLANS)
    ]
    pids = store.plan_insert_many(plan_rows)
    first_id = int(pids[0]) if pids else 0
    if not move_items:
        prep_rows = []
        for i, (title, emoji, items) in enumerate(SEED_PLANS):
            pid = int(pids[i]) if i < len(pids) else 0
            for j, (item_title, cat) in enumerate(items):
                prep_rows.append({
                    "code": code, "plan_id": pid, "title": item_title, "category": cat,
                    "owner": "both", "cost": 0, "done": False, "sort": j, "created_at": now,
                })
        store.prep_insert_many(prep_rows)
    if move_items and first_id:
        store.prep_move_plan_zero(code, first_id)
    store.room_update(code, {"plans_ready": True})


def ensure_plans(store, code):
    """주제가 아직 없는 방(예전 데이터)에 기본 주제를 만들고, 주인 없는 항목을 붙여 준다.

    rooms.plans_ready 로 한 번만 하게 표시한다. 그래야 사용자가 주제를 다 지운 방에
    기본 주제가 다시 생기지 않는다. 잃는 항목은 없다.
    """
    row = store.room_get(code)
    if row is None:
        return
    if bool(row.get("plans_ready")):
        if not store.prep_count_orphans(code):
            return
    with store.tx():
        row = store.room_get(code)
        if row is None:
            return
        if not bool(row.get("plans_ready")):
            seed_plans(store, code, move_items=True)
            touch(store, code)
            return
        pid = wedding_plan_id(store, code)
        if not pid:
            now = int(time.time())
            pid = store.plan_insert({
                "code": code, "title": "우리 플랜", "emoji": PLAN_EMOJI_DEFAULT, "sort": 0, "created_at": now
            })
        store.prep_move_orphans(code, pid)
        touch(store, code)


def claim_slot(store, row, uid, prefer=None, account=False):
    """이 사람의 자리를 정해 준다. 이미 있으면 그대로, 새 사람은 빈 자리로.

    account(로그인 계정)는 예전 기기 식별자(X-User)가 잡고 있던 자리를
    자기가 고른 자리인 경우에 한해 넘겨받을 수 있다(예전 방 295776 이어가기).
    다른 계정이 쓰는 자리는 넘겨받지 못한다. Tx 안에서 부른다.
    """
    if not uid:
        return None
    code = row["code"]
    if row["slot_a"] == uid:
        return "A"
    if row["slot_b"] == uid:
        return "B"
    held = {"A": row["slot_a"], "B": row["slot_b"]}

    def usable(s):
        # 빈 자리이거나, 로그인 계정이 예전 기기 식별자가 잡은 자리를 넘겨받는 경우
        return held[s] == "" or (account and not is_account_uid(held[s]))

    if prefer in ("A", "B"):
        if usable(prefer):
            store.room_update(code, {"slot_a" if prefer == "A" else "slot_b": uid})
            return prefer
        if account:
            # 고른 자리를 다른 계정이 쓰고 있다 -> 다른 자리로 밀어 넣지 않고 돌려보낸다
            return None
    for s in ("A", "B"):
        if held[s] == "":
            store.room_update(code, {"slot_a" if s == "A" else "slot_b": uid})
            return s
    return None


def vacate_slot(store, code, uid):
    """이 방에서 이 사람의 자리를 비운다(방 데이터는 그대로)."""
    row = store.room_get(code)
    if row is None:
        return
    fields = {}
    if row["slot_a"] == uid:
        fields["slot_a"] = ""
    if row["slot_b"] == uid:
        fields["slot_b"] = ""
    if fields:
        store.room_update(code, fields)


def link_account(store, user_row, code, slot):
    """계정에 방·자리를 저장한다. 전에 있던 방의 내 자리는 비운다. Tx 안에서 부른다."""
    uid = account_uid(user_row["id"])
    old = user_row["room_code"]
    if old and old != code:
        vacate_slot(store, old, uid)
    store.user_update(user_row["id"], {
        "room_code": code, "slot": slot or "", "updated_at": int(time.time()),
    })
    return store.user_by_id(user_row["id"])


def heal_account(store, row):
    """계정에 적힌 방·자리가 실제 방과 맞는지 맞춘다(지워진 방이면 비운다)."""
    code = row["room_code"]
    if not code:
        return row
    room = store.room_get(code)
    uid = account_uid(row["id"])
    slot = ""
    if room is not None:
        if room["slot_a"] == uid:
            slot = "A"
        elif room["slot_b"] == uid:
            slot = "B"
    if not slot:
        with store.tx():
            store.user_update(row["id"], {"room_code": "", "slot": "", "updated_at": int(time.time())})
        return store.user_by_id(row["id"])
    if slot != row["slot"]:
        with store.tx():
            store.user_update(row["id"], {"slot": slot, "updated_at": int(time.time())})
        return store.user_by_id(row["id"])
    return row


def room_payload(store, code, uid):
    row = store.room_get(code)
    if row is None:
        return None

    notes = {
        "A": {"text": "", "mood": "", "updatedAt": 0},
        "B": {"text": "", "mood": "", "updatedAt": 0},
    }
    for n in store.notes_list(code):
        if n["slot"] in notes:
            notes[n["slot"]] = {
                "text": n["text"], "mood": n["mood"], "updatedAt": n["updated_at"],
            }

    events = [
        {
            "id": r["id"],
            "date": r["date"],
            "time": r["time"],
            "title": r["title"],
            "category": r["category"],
            "who": r["who"],
            "done": bool(r["done"]),
        }
        for r in store.events_list(code)
    ]

    ensure_plans(store, code)

    plans = [
        {"id": r["id"], "title": r["title"], "emoji": r["emoji"]}
        for r in store.plans_list(code)
    ]

    prep = [
        {
            "id": r["id"],
            "planId": r["plan_id"],
            "title": r["title"],
            "category": r["category"],
            "owner": r["owner"],
            "cost": r["cost"],
            "done": bool(r["done"]),
        }
        for r in store.prep_list(code)
    ]

    # 주제마다 진행률·예산을 따로 잡는다.
    by_plan = {}
    for item in prep:
        by_plan.setdefault(item["planId"], []).append(item)
    for pl in plans:
        items = by_plan.get(pl["id"], [])
        p_total = sum(i["cost"] for i in items)
        p_spent = sum(i["cost"] for i in items if i["done"])
        p_done = sum(1 for i in items if i["done"])
        pl["count"] = len(items)
        pl["budget"] = {"total": p_total, "spent": p_spent,
                        "remaining": max(0, p_total - p_spent)}
        pl["progress"] = {
            "done": p_done,
            "total": len(items),
            "pct": int(round(p_done * 100.0 / len(items))) if items else 0,
        }

    total = sum(p["cost"] for p in prep)
    spent = sum(p["cost"] for p in prep if p["done"])
    done = sum(1 for p in prep if p["done"])
    pct = int(round(done * 100.0 / len(prep))) if prep else 0

    me = None
    if uid:
        if row["slot_a"] == uid:
            me = "A"
        elif row["slot_b"] == uid:
            me = "B"

    return {
        "code": row["code"],
        "names": {"a": row["name_a"], "b": row["name_b"]},
        "startDate": row["start_date"],
        "weddingDate": row["wedding_date"],
        "theme": row["theme"],
        "notes": notes,
        "events": events,
        "plans": plans,
        "prep": prep,
        "budget": {"total": total, "spent": spent, "remaining": max(0, total - spent)},
        "progress": {"done": done, "total": len(prep), "pct": pct},
        "slots": {"a": bool(row["slot_a"]), "b": bool(row["slot_b"])},
        "me": me,
        # 이 방에 프리미엄(광고 제거) 계정이 하나라도 있으면 둘 다 광고가 사라진다.
        "premium": store.room_has_premium(code),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def ok_room(store, code, uid, extra=None):
    payload = {"ok": True, "code": code, "room": room_payload(store, code, uid)}
    if extra:
        payload.update(extra)
    return jsonify(payload)


def require_room(store, data):
    """본문의 code 로 방을 찾는다. (row, code) 또는 (None, code, 응답)"""
    code = norm_code(data.get("code"))
    if not code:
        return None, None, bad("코드는 숫자 6자리예요")
    row = store.room_get(code)
    if row is None:
        return None, code, bad("그 코드의 방을 찾지 못했어요", 404, reason="not_found")
    return row, code, None


# ── 추억 타임라인 (사진첩) ────────────────────────────────────────────
# 사진은 클라이언트가 Canvas 로 최대 1080px JPEG 로 줄여 dataURL 로 보낸다.
# 서버는 JPEG 바이트만 꺼내 저장소(SQLite BLOB 또는 Supabase Storage)에 넣고,
# 목록에는 imageUrl 만 준다.

DATA_IMG_RE = re.compile(r"^data:image/(?:jpeg|jpg);base64,", re.I)


def parse_jpeg_image(raw):
    """dataURL(또는 순수 base64)을 JPEG 바이트로. (bytes, 이유) — 이유가 None 이면 정상."""
    if not isinstance(raw, str):
        return None, "invalid"
    s = raw.strip()
    if not s:
        return None, "empty"
    if s[:5].lower() == "data:":
        m = DATA_IMG_RE.match(s)
        if not m:
            return None, "type"  # JPEG dataURL 만 받는다
        b64 = s[m.end():]
    else:
        b64 = s
    b64 = re.sub(r"\s+", "", b64)
    if not b64 or not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", b64):
        return None, "base64"
    # 디코딩 전에 길이로 먼저 거른다(아주 큰 본문을 펴지 않는다)
    if len(b64) > (MAX_MEMORY_IMAGE_BYTES * 4) // 3 + 8:
        return None, "too_large"
    try:
        data = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        return None, "base64"
    if len(data) < 32 or data[:3] != b"\xff\xd8\xff":
        return None, "not_jpeg"
    if len(data) > MAX_MEMORY_IMAGE_BYTES:
        return None, "too_large"
    return data, None


def room_member_slot(room, uid):
    """이 사람이 방의 어느 자리(A/B)인지. 멤버가 아니면 None.

    자리가 하나도 안 잡힌 아주 예전 방이면 확인된 사람을 멤버로 본다.
    """
    if not uid or room is None:
        return None
    if room["slot_a"] == uid:
        return "A"
    if room["slot_b"] == uid:
        return "B"
    if not room["slot_a"] and not room["slot_b"]:
        return ""
    return None


def memory_slot_of(room, uid, fallback=""):
    """작성자·댓글 단 사람의 자리. 계정이 자리를 옮겼으면 지금 자리로 맞춘다."""
    if uid and room is not None:
        if room["slot_a"] == uid:
            return "A"
        if room["slot_b"] == uid:
            return "B"
    return fallback if fallback in ("A", "B") else ""


def memory_target(store, mid):
    m = store.memory_get(mid)
    if m is None:
        return None, None
    return m, store.room_get(m["code"])


def memories_payload(store, code, uid):
    """방 하나의 추억 목록 — 최신 날짜 순. 사진 바이트는 빼고 imageUrl 만 준다."""
    room = store.room_get(code)
    if room is None:
        return []
    rows = store.memories_list(code)
    ids = [int(r["id"]) for r in rows]
    likes = store.likes_list_by_ids(ids) if ids else []
    comments = store.comments_list_by_ids(ids) if ids else []

    like_count = {}
    liked = set()
    for l in likes:
        m_id = int(l["memory_id"])
        like_count[m_id] = like_count.get(m_id, 0) + 1
        if uid and l["uid"] == uid:
            liked.add(m_id)

    by_mem = {}
    comment_count = {}
    for c in comments:
        m_id = int(c["memory_id"])
        by_mem.setdefault(m_id, []).append(c)
        comment_count[m_id] = comment_count.get(m_id, 0) + 1

    names = {"A": room["name_a"], "B": room["name_b"]}
    out = []
    for m in rows:
        m_id = int(m["id"])
        slot = memory_slot_of(room, m["author_uid"], m["author_slot"])
        cs = []
        for c in by_mem.get(m_id, []):
            cslot = memory_slot_of(room, c["uid"], c["slot"])
            cs.append({
                "id": c["id"],
                "author": cslot,
                "authorName": names.get(cslot, "") if cslot else "",
                "text": c["text"],
                "createdAt": c["created_at"],
            })
        out.append({
            "id": m["id"],
            "date": m["date"],
            "title": m["title"],
            "place": m["place"],
            "author": slot,
            "authorName": names.get(slot, "") if slot else "",
            "mine": bool(uid and m["author_uid"] == uid),
            # 사진 주소에는 추측할 수 없는 열쇠(k)를 붙인다 — 번호만으로 남의 사진을 훑지 못하게.
            "imageUrl": "api/memories/%d/image?k=%s" % (m["id"], m["image_key"] or ""),
            "likeCount": like_count.get(m_id, 0),
            "liked": m_id in liked,
            "commentCount": comment_count.get(m_id, 0),
            "comments": cs,
            "createdAt": m["created_at"],
        })
    return out


# ── 공개 페이지 (주소창으로 바로 여는 것들) ────────────────────────────

INDEX_HTML = """<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>우리 둘 · 커플 서버</title>
<style>
  body{margin:0;background:#fafbf8;color:#26332e;font-family:"Apple SD Gothic Neo","Malgun Gothic","Noto Sans KR",sans-serif;line-height:1.75}
  .wrap{max-width:640px;margin:0 auto;padding:40px 20px 64px}
  h1{font-size:24px;margin:0 0 6px}
  .ok{display:inline-block;background:#eaf7f2;color:#2f8c74;border-radius:999px;padding:4px 12px;font-size:13px;font-weight:700;margin-bottom:20px}
  p{margin:10px 0;font-size:15px;color:#5e6e68}
  a{color:#2f8c74}
  ul{padding-left:20px;font-size:15px;color:#5e6e68}
  code{background:#f0f5f2;padding:1px 5px;border-radius:4px;font-size:13px}
  footer{margin-top:32px;padding-top:14px;border-top:1px solid #e4ede8;font-size:13px;color:#5e6e68}
</style></head><body><div class="wrap">
  <div class="ok">● 서버 정상 작동 중</div>
  <h1>🤍 우리 둘 커플 서버</h1>
  <p>이 주소가 앱의 <code>COUPLE_API_BASE</code> 에 들어갑니다. 방·계정·추억 데이터는 서버가 연결된 저장소(Supabase 또는 서버 로컬 SQLite)에 저장됩니다.</p>
  <p><a href="/app">앱 화면 미리 열어 보기 →</a> &nbsp;·&nbsp; <a href="/privacy-policy.html">개인정보처리방침 보기 →</a></p>
  <p><strong>앱이 쓰는 주소</strong></p>
  <ul>
    <li><code>/api/load</code> · <code>/api/room?code=000000</code></li>
    <li><code>/api/room/create</code> · <code>/api/room/join</code> · <code>/api/room/settings</code></li>
    <li><code>/api/room/slot</code> · <code>/api/room/note</code></li>
    <li><code>/api/room/event</code> · <code>/api/room/prep</code> · <code>/api/room/plan</code></li>
    <li>추억 타임라인: <code>/api/memories</code> · <code>/api/memories/&lt;id&gt;/image</code> · <code>/like</code> · <code>/comments</code></li>
    <li>계정: <code>/api/auth/signup</code> · <code>/api/auth/login</code> · <code>/api/auth/me</code> (DELETE = 계정 삭제)</li>
    <li><code>/api/auth/logout</code> · <code>/api/premium</code></li>
  </ul>
  <p>점검용: <a href="/healthz">/healthz</a></p>
  <footer>© 훈스글로벌 · 우리 둘</footer>
</div></body></html>"""


@app.get("/")
def index():
    """브라우저로 주소를 열었을 때 '살아 있음'을 바로 보여 주는 화면."""
    return (INDEX_HTML, 200, {"Content-Type": "text/html; charset=utf-8"})


@app.get("/healthz")
def healthz():
    """Render 상태 확인(health check)용. 아주 가볍게 답한다.

    SUPABASE_URL 이 설정돼 있으면 Supabase DB 에 1행 조회(LIMIT 1)를 함께 보내
    무료 티어의 '7일 미사용 일시정지'를 막는다(10분마다 도는 서버 유지 핑 포함).
    """
    url, key = supabase_config()
    if url:
        store = SupabaseStore()
        try:
            store.ping()
        except Exception:
            return jsonify(ok=False, app=APP_NAME, v=APP_VERSION,
                           db="supabase", reason="supabase_unreachable"), 503
        finally:
            store.close()
        return jsonify(ok=True, app=APP_NAME, v=APP_VERSION, db="supabase")
    return jsonify(ok=True, app=APP_NAME, v=APP_VERSION, db="sqlite")


@app.get("/app")
def app_page():
    """브라우저에서 앱 화면을 그대로 열어 서버 연결을 미리 확인하는 용도.

    /app (끝에 / 없이) 로 열어야 페이지의 상대 주소 api/… 가 /api/… 로 풀린다.
    """
    return send_from_directory(HERE, "app.html")


@app.get("/privacy-policy.html")
@app.get("/privacy")
def privacy_policy():
    """플레이 콘솔에 넣을 개인정보처리방침. 서버 주소/privacy-policy.html 로 바로 열린다."""
    return send_from_directory(HERE, "privacy-policy.html")


# ── API ───────────────────────────────────────────────────────────────

@app.get("/api/load")
def load():
    # 페이지가 열릴 때마다 비교되는 값이라, 매번 달라지는 것(시각·방 상태)은 넣지 않는다.
    return jsonify(ok=True, app=APP_NAME, v=APP_VERSION)


@app.post("/api/room/create")
def room_create():
    data = body_json()
    names = data.get("names") if isinstance(data.get("names"), dict) else {}

    def name_of(key, default):
        v = names.get(key)
        if v in (None, ""):
            return default
        return s_text(v, 12)

    name_a = name_of("a", "나")
    name_b = name_of("b", "상대")
    if name_a is None or name_b is None:
        return bad("이름은 12자까지 넣을 수 있어요")

    start = ""
    if data.get("startDate") not in (None, ""):
        start = s_date(data.get("startDate"), allow_empty=True)
        if start is None:
            return bad("사귄 날짜를 다시 확인해 주세요")

    # weddingDate 는 선택. 없거나 빈 값이면 빈 문자열로 두고, 값이 있을 때만 형식을 본다.
    wed = WEDDING_DEFAULT
    if data.get("weddingDate") not in (None, ""):
        wed = s_date(data.get("weddingDate"), allow_empty=True)
        if wed is None:
            return bad("결혼 예정일을 다시 확인해 주세요")

    theme = data.get("theme") or THEME_DEFAULT
    if theme not in THEMES:
        return bad("테마를 다시 골라 주세요")

    # 만든 사람이 어느 자리로 시작할지 (기본 A).
    slot = data.get("slot") if data.get("slot") in ("A", "B") else "A"
    store = open_store()
    try:
        acct = auth_user(store)
        uid = account_uid(acct["id"]) if acct is not None else caller_uid(store)
        slot_a, slot_b = (uid, "") if slot == "A" else ("", uid)
        code = None
        for _ in range(12):
            cand = "%06d" % secrets.randbelow(1000000)
            try:
                with store.tx():
                    now = int(time.time())
                    if not store.room_insert(cand, {
                        "name_a": name_a, "name_b": name_b, "start_date": start,
                        "wedding_date": wed, "theme": theme,
                        "slot_a": slot_a, "slot_b": slot_b,
                        "created_at": now, "updated_at": now,
                    }):
                        raise _CodeTaken()
                    seed_plans(store, cand, now=now)
                    if acct is not None:
                        link_account(store, acct, cand, slot)
                code = cand
                break
            except _CodeTaken:
                continue
        if not code:
            return bad("코드를 만들지 못했어요. 잠시 뒤 다시 시도해 주세요", 503, reason="busy")
        extra = None
        if acct is not None:
            extra = {"user": user_payload(store.user_by_id(acct["id"]))}
        return ok_room(store, code, uid, extra)
    finally:
        store.close()


@app.post("/api/room/join")
def room_join():
    data = body_json()
    store = open_store()
    try:
        row, code, err = require_room(store, data)
        if err is not None:
            return err
        acct = auth_user(store)
        uid = account_uid(acct["id"]) if acct is not None else caller_uid(store)
        prefer = data.get("slot") if data.get("slot") in ("A", "B") else None
        extra = None
        if uid:
            with store.tx():
                fresh = store.room_get(code)
                got = claim_slot(store, fresh, uid, prefer, account=acct is not None)
                if acct is not None and got:
                    link_account(store, acct, code, got)
                    touch(store, code)
            if acct is not None:
                extra = {"user": user_payload(store.user_by_id(acct["id"]))}
                if got:
                    extra["joined"] = got
        return ok_room(store, code, uid, extra)
    finally:
        store.close()


@app.get("/api/room")
def room_get():
    store = open_store()
    try:
        row, code, err = require_room(store, request.args.to_dict())
        if err is not None:
            return err
        return ok_room(store, code, caller_uid(store))
    finally:
        store.close()


@app.post("/api/room/slot")
def room_slot():
    data = body_json()
    store = open_store()
    try:
        row, code, err = require_room(store, data)
        if err is not None:
            return err
        acct = auth_user(store)
        uid = account_uid(acct["id"]) if acct is not None else caller_uid(store)
        if not uid:
            return bad("이 기기에서 누구인지 확인하지 못했어요", 403, reason="no_user")
        want = data.get("slot") if data.get("slot") in ("A", "B") else None
        if not want:
            return bad("자리는 A 또는 B 예요")
        held = row["slot_a"] if want == "A" else row["slot_b"]
        # 로그인 계정은 예전 기기 식별자가 잡고 있던 자리를 넘겨받을 수 있다.
        legacy_takeover = acct is not None and held and not is_account_uid(held)
        if held and held != uid and not legacy_takeover:
            return bad("그 자리는 이미 상대가 쓰고 있어요", 409, reason="taken")
        with store.tx():
            fresh = store.room_get(code)
            column = "slot_a" if want == "A" else "slot_b"
            other = "slot_b" if want == "A" else "slot_a"
            fields = {column: uid}
            if fresh[other] == uid:
                fields[other] = ""
            store.room_update(code, fields)
            if acct is not None:
                link_account(store, acct, code, want)
            touch(store, code)
        extra = None
        if acct is not None:
            extra = {"user": user_payload(store.user_by_id(acct["id"]))}
        return ok_room(store, code, uid, extra)
    finally:
        store.close()


@app.post("/api/room/settings")
def room_settings():
    data = body_json()
    store = open_store()
    try:
        row, code, err = require_room(store, data)
        if err is not None:
            return err

        fields = {}
        names = data.get("names") if isinstance(data.get("names"), dict) else {}
        if "a" in names:
            v = s_text(names.get("a"), 12, 0)
            if v is None:
                return bad("이름은 12자까지 넣을 수 있어요")
            fields["name_a"] = v
        if "b" in names:
            v = s_text(names.get("b"), 12, 0)
            if v is None:
                return bad("이름은 12자까지 넣을 수 있어요")
            fields["name_b"] = v
        if "startDate" in data:
            v = s_date(data.get("startDate"), allow_empty=True)
            if v is None:
                return bad("사귄 날짜를 다시 확인해 주세요")
            fields["start_date"] = v
        if "weddingDate" in data:
            # 빈 값은 '지우기'로 받아들인다.
            v = s_date(data.get("weddingDate"), allow_empty=True)
            if v is None:
                return bad("결혼 예정일을 다시 확인해 주세요")
            fields["wedding_date"] = v
        if "theme" in data:
            v = data.get("theme")
            if v not in THEMES:
                return bad("테마를 다시 골라 주세요")
            fields["theme"] = v
        if not fields:
            return bad("바꿀 내용이 없어요")

        with store.tx():
            store.room_update(code, fields)
            touch(store, code)
        return ok_room(store, code, caller_uid(store))
    finally:
        store.close()


@app.post("/api/room/note")
def room_note():
    data = body_json()
    store = open_store()
    try:
        row, code, err = require_room(store, data)
        if err is not None:
            return err
        uid = caller_uid(store)
        slot = data.get("slot")
        if slot not in ("A", "B"):
            return bad("자리를 확인하지 못했어요")
        # 내 자리의 한마디만 쓸 수 있다(자리를 아는 기기에서만).
        me = None
        if uid:
            me = "A" if row["slot_a"] == uid else ("B" if row["slot_b"] == uid else None)
        if me and me != slot:
            return bad("상대의 한마디는 상대만 쓸 수 있어요", 403, reason="not_mine")

        text = s_text(data.get("text"), 60, 0)
        if text is None:
            return bad("한마디는 60자까지 쓸 수 있어요")
        mood = data.get("mood") or ""
        if mood not in MOODS and mood != "":
            return bad("기분 표시를 다시 골라 주세요")

        with store.tx():
            store.note_upsert(code, slot, text, mood, int(time.time()))
            touch(store, code)
        return ok_room(store, code, uid, {"notes": room_payload(store, code, uid)["notes"]})
    finally:
        store.close()


@app.post("/api/room/event")
def room_event():
    data = body_json()
    store = open_store()
    try:
        row, code, err = require_room(store, data)
        if err is not None:
            return err
        action = data.get("action") or "add"
        now = int(time.time())

        if action == "add":
            title = s_text(data.get("title"), 40)
            if not title:
                return bad("일정 이름은 1~40자로 넣어 주세요")
            day = s_date(data.get("date"))
            if not day:
                return bad("날짜를 다시 확인해 주세요")
            tm = s_time(data.get("time"))
            if tm is None:
                return bad("시간은 09:30 처럼 넣어 주세요")
            category = data.get("category") or "데이트"
            if category not in EVENT_CATS:
                return bad("분류를 다시 골라 주세요")
            who = data.get("who") or "both"
            if who not in OWNERS:
                return bad("누구 일정인지 다시 골라 주세요")
            with store.tx():
                if store.event_count(code) >= MAX_EVENTS:
                    return bad("일정이 너무 많아요. 오래된 일정을 지워 주세요", 409, reason="full")
                new_id = store.event_insert({
                    "code": code, "date": day, "time": tm, "title": title,
                    "category": category, "who": who, "done": False, "created_at": now,
                })
                touch(store, code)
            return ok_room(store, code, caller_uid(store), {"id": new_id})

        if action in ("toggle", "delete"):
            eid = s_int(data.get("id"), 1, 2 ** 62)
            if eid is None:
                return bad("일정을 찾지 못했어요")
            target = store.event_get(eid, code)
            if target is None:
                return bad("그 일정을 찾지 못했어요", 404, reason="not_found")
            with store.tx():
                if action == "toggle":
                    store.event_update(eid, {"done": not bool(target["done"])})
                else:
                    store.event_delete(eid)
                touch(store, code)
            return ok_room(store, code, caller_uid(store), {"id": eid})

        return bad("무엇을 할지 알려 주세요")
    finally:
        store.close()


@app.post("/api/room/prep")
def room_prep():
    data = body_json()
    store = open_store()
    try:
        row, code, err = require_room(store, data)
        if err is not None:
            return err
        action = data.get("action") or "add"
        now = int(time.time())

        if action == "add":
            title = s_text(data.get("title"), 40)
            if not title:
                return bad("준비 항목은 1~40자로 넣어 주세요")
            category = data.get("category") or "기타"
            if category not in PREP_CATS:
                return bad("분류를 다시 골라 주세요")
            owner = data.get("owner") or "both"
            if owner not in OWNERS:
                return bad("담당을 다시 골라 주세요")
            cost = s_int(data.get("cost"), 0, MAX_COST)
            if cost is None:
                return bad("비용은 0원부터 1억원까지 넣을 수 있어요")
            # planId 가 없으면 첫 주제(예전 화면과의 호환).
            ensure_plans(store, code)
            plan_ids = [int(r["id"]) for r in store.plans_list(code)]
            if not plan_ids:
                return bad("먼저 플랜 주제를 만들어 주세요", 400, reason="no_plan")
            raw_plan = data.get("planId")
            if raw_plan in (None, ""):
                plan_id = plan_ids[0]
            else:
                plan_id = s_int(raw_plan, 1, 2 ** 62)
                if plan_id is None or plan_id not in plan_ids:
                    return bad("그 주제를 찾지 못했어요", 404, reason="not_found")
            with store.tx():
                if store.prep_count(code) >= MAX_PREP:
                    return bad("준비 항목이 너무 많아요", 409, reason="full")
                top = store.prep_max_sort(code, plan_id)
                new_id = store.prep_insert({
                    "code": code, "plan_id": plan_id, "title": title, "category": category,
                    "owner": owner, "cost": cost, "done": False, "sort": top + 1, "created_at": now,
                })
                touch(store, code)
            return ok_room(store, code, caller_uid(store), {"id": new_id, "planId": plan_id})

        if action in ("toggle", "cost", "delete"):
            pid = s_int(data.get("id"), 1, 2 ** 62)
            if pid is None:
                return bad("준비 항목을 찾지 못했어요")
            target = store.prep_get(pid, code)
            if target is None:
                return bad("그 준비 항목을 찾지 못했어요", 404, reason="not_found")
            with store.tx():
                if action == "toggle":
                    store.prep_update(pid, {"done": not bool(target["done"])})
                elif action == "cost":
                    cost = s_int(data.get("cost"), 0, MAX_COST)
                    if cost is None:
                        return bad("비용은 0원부터 1억원까지 넣을 수 있어요")
                    store.prep_update(pid, {"cost": cost})
                else:
                    store.prep_delete(pid)
                touch(store, code)
            return ok_room(store, code, caller_uid(store), {"id": pid})

        return bad("무엇을 할지 알려 주세요")
    finally:
        store.close()


@app.post("/api/room/plan")
def room_plan():
    """플랜 주제(우리 플랜) 추가 · 이름/아이콘 바꾸기 · 삭제."""
    data = body_json()
    store = open_store()
    try:
        row, code, err = require_room(store, data)
        if err is not None:
            return err
        ensure_plans(store, code)
        action = data.get("action") or "add"
        now = int(time.time())

        if action == "add":
            title = s_text(data.get("title"), MAX_PLAN_TITLE)
            if not title:
                return bad("주제 이름은 1~16자로 넣어 주세요")
            emoji = s_emoji(data.get("emoji"), PLAN_EMOJI_DEFAULT)
            if emoji is None:
                return bad("주제 아이콘을 다시 골라 주세요")
            with store.tx():
                if store.plan_count(code) >= MAX_PLANS:
                    return bad("주제가 너무 많아요. 쓰지 않는 주제를 지워 주세요", 409, reason="full")
                if store.plan_dup(code, title):
                    return bad("같은 이름의 주제가 이미 있어요", 409, reason="dup")
                top = store.plan_max_sort(code)
                new_pid = store.plan_insert({
                    "code": code, "title": title, "emoji": emoji, "sort": top + 1, "created_at": now,
                })
                touch(store, code)
            return ok_room(store, code, caller_uid(store), {"planId": new_pid})

        if action in ("rename", "delete"):
            pid = s_int(data.get("planId"), 1, 2 ** 62)
            if pid is None:
                return bad("주제를 찾지 못했어요")
            target = store.plan_get(pid, code)
            if target is None:
                return bad("그 주제를 찾지 못했어요", 404, reason="not_found")

            if action == "delete":
                # 주제를 지우면 그 안의 항목도 같이 지운다(다른 주제는 그대로).
                with store.tx():
                    store.prep_delete_plan(code, pid)
                    store.plan_delete(pid)
                    touch(store, code)
                return ok_room(store, code, caller_uid(store), {"planId": pid, "deleted": True})

            fields = {}
            title = None
            if data.get("title") not in (None, ""):
                title = s_text(data.get("title"), MAX_PLAN_TITLE)
                if not title:
                    return bad("주제 이름은 1~16자로 넣어 주세요")
                fields["title"] = title
            if data.get("emoji") not in (None, ""):
                emoji = s_emoji(data.get("emoji"))
                if emoji is None:
                    return bad("주제 아이콘을 다시 골라 주세요")
                fields["emoji"] = emoji
            if not fields:
                return bad("바꿀 내용이 없어요")
            if title is not None and store.plan_dup(code, title, exclude_id=pid):
                return bad("같은 이름의 주제가 이미 있어요", 409, reason="dup")
            with store.tx():
                store.plan_update(pid, fields)
                touch(store, code)
            return ok_room(store, code, caller_uid(store), {"planId": pid})

        return bad("무엇을 할지 알려 주세요")
    finally:
        store.close()


# ── 추억 타임라인 API ──────────────────────────────────────────────

@app.get("/api/memories")
def memories_list():
    """방 하나의 추억 목록(최신 날짜 순) + 하트·댓글 요약."""
    store = open_store()
    try:
        row, code, err = require_room(store, request.args.to_dict())
        if err is not None:
            return err
        uid = caller_uid(store)
        return jsonify(ok=True, code=code, memories=memories_payload(store, code, uid))
    finally:
        store.close()


@app.post("/api/memories")
def memory_create():
    """추억 사진 한 장 올리기 — 날짜, 제목/한 줄, 위치(선택), 압축 JPEG(dataURL)."""
    data = body_json()
    store = open_store()
    try:
        row, code, err = require_room(store, data)
        if err is not None:
            return err
        uid = caller_uid(store)
        if not uid:
            return bad("누구인지 확인하지 못했어요. 다시 로그인해 주세요", 403, reason="no_user")
        slot = room_member_slot(row, uid)
        if slot is None:
            return bad("이 방에 속한 사람만 추억을 올릴 수 있어요", 403, reason="not_member")
        day = s_date(data.get("date"))
        if not day:
            return bad("추억 날짜를 다시 확인해 주세요")
        title = "" if data.get("title") in (None, "") else s_text(data.get("title"), MAX_MEMORY_TITLE, 0)
        if title is None:
            return bad("제목은 %d자까지 쓸 수 있어요" % MAX_MEMORY_TITLE)
        place = "" if data.get("place") in (None, "") else s_text(data.get("place"), MAX_MEMORY_PLACE, 0)
        if place is None:
            return bad("장소는 %d자까지 쓸 수 있어요" % MAX_MEMORY_PLACE)
        raw_img = data.get("image")
        if raw_img in (None, ""):
            return bad("사진을 골라 주세요", 400, reason="no_image")
        img, why = parse_jpeg_image(raw_img)
        if img is None:
            if why == "too_large":
                return bad("사진이 너무 커요. %.1fMB 이하로 줄여 주세요" % (MAX_MEMORY_IMAGE_BYTES / 1000000.0),
                           413, reason="too_large")
            if why == "type":
                return bad("사진은 JPEG 형식으로 올려 주세요", 400, reason="invalid_image")
            return bad("사진을 읽지 못했어요. 다시 골라 주세요", 400, reason="invalid_image")
        now = int(time.time())
        mid = None
        try:
            with store.tx():
                if store.memory_count(code) >= MAX_MEMORIES:
                    return bad("추억이 너무 많아요. 오래된 추억을 지워 주세요", 409, reason="full")
                mid = store.memory_insert({
                    "code": code, "date": day, "title": title, "place": place,
                    "image_key": secrets.token_urlsafe(12), "author_uid": uid,
                    "author_slot": slot, "created_at": now,
                })
                store.image_put(mid, code, img, "image/jpeg")
                touch(store, code)
        except Exception:
            # 사진 저장이 실패하면 방금 만든 추억 행을 지워 반쪽 상태를 남기지 않는다.
            if mid is not None:
                try:
                    store.memory_delete(mid)
                except Exception:
                    pass
            raise
        mem = [m for m in memories_payload(store, code, uid) if m["id"] == mid]
        return jsonify(ok=True, code=code, id=mid, memory=mem[0] if mem else None)
    finally:
        store.close()


@app.get("/api/memories/<int:mid>/image")
def memory_image(mid):
    """추억 사진 원본(JPEG 바이트)."""
    store = open_store()
    try:
        m = store.memory_get(mid)
        if m is None:
            return bad("그 추억 사진을 찾지 못했어요", 404, reason="not_found")
        # 번호만으로 남의 사진을 찾지 못하게 메모리에 붙은 열쇠를 확인한다(틀리면 404).
        if m["image_key"] and request.args.get("k", "") != m["image_key"]:
            return bad("그 추억 사진을 찾지 못했어요", 404, reason="not_found")
        got = store.image_get(mid, m["code"])
        if not got:
            return bad("그 추억 사진을 찾지 못했어요", 404, reason="not_found")
        mime, img_bytes = got
        resp = app.response_class(bytes(img_bytes), mimetype=mime or "image/jpeg")
        resp.headers["Cache-Control"] = "private, max-age=86400"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp
    finally:
        store.close()


@app.delete("/api/memories/<int:mid>")
def memory_delete(mid):
    """추억 삭제 — 올린 본인 또는 같은 방 사람."""
    store = open_store()
    try:
        m, room = memory_target(store, mid)
        if m is None:
            return bad("그 추억을 찾지 못했어요", 404, reason="not_found")
        uid = caller_uid(store)
        if not uid:
            return bad("누구인지 확인하지 못했어요. 다시 로그인해 주세요", 403, reason="no_user")
        if m["author_uid"] != uid and room_member_slot(room, uid) is None:
            return bad("이 방의 추억만 지울 수 있어요", 403, reason="not_member")
        code = m["code"]
        with store.tx():
            store.image_remove(mid, code)
            store.likes_delete_ids([mid])
            store.comments_delete_ids([mid])
            store.memory_delete(mid)
            touch(store, code)
        return jsonify(ok=True, id=mid, deleted=True, code=code)
    finally:
        store.close()


@app.post("/api/memories/<int:mid>/like")
def memory_like(mid):
    """하트 토글 — 누른 적 있으면 취소, 없으면 누르기."""
    store = open_store()
    try:
        m, room = memory_target(store, mid)
        if m is None:
            return bad("그 추억을 찾지 못했어요", 404, reason="not_found")
        uid = caller_uid(store)
        if not uid:
            return bad("누구인지 확인하지 못했어요. 다시 로그인해 주세요", 403, reason="no_user")
        if m["author_uid"] != uid and room_member_slot(room, uid) is None:
            return bad("이 방 사람만 하트를 누를 수 있어요", 403, reason="not_member")
        with store.tx():
            if store.like_exists(mid, uid):
                store.like_delete(mid, uid)
                liked = False
            else:
                store.like_insert(mid, uid, int(time.time()))
                liked = True
            touch(store, m["code"])
            count = store.like_count(mid)
        return jsonify(ok=True, id=mid, liked=liked, likeCount=count)
    finally:
        store.close()


@app.post("/api/memories/<int:mid>/comments")
def memory_comment_add(mid):
    """추억에 댓글 달기 (1~200자)."""
    data = body_json()
    store = open_store()
    try:
        m, room = memory_target(store, mid)
        if m is None:
            return bad("그 추억을 찾지 못했어요", 404, reason="not_found")
        uid = caller_uid(store)
        if not uid:
            return bad("누구인지 확인하지 못했어요. 다시 로그인해 주세요", 403, reason="no_user")
        slot = room_member_slot(room, uid)
        if m["author_uid"] != uid and slot is None:
            return bad("이 방 사람만 댓글을 달 수 있어요", 403, reason="not_member")
        slot = slot or memory_slot_of(room, uid, m["author_slot"])
        text = s_text(data.get("text"), MAX_MEMORY_COMMENT)
        if not text:
            return bad("댓글은 1~%d자로 넣어 주세요" % MAX_MEMORY_COMMENT)
        with store.tx():
            if store.comment_count(mid) >= MAX_MEMORY_COMMENTS:
                return bad("댓글이 너무 많아요", 409, reason="full")
            cid = store.comment_insert({
                "memory_id": mid, "uid": uid, "slot": slot or "",
                "text": text, "created_at": int(time.time()),
            })
            touch(store, m["code"])
        mem = [x for x in memories_payload(store, m["code"], uid) if x["id"] == mid]
        return jsonify(
            ok=True, id=mid, commentId=cid,
            comments=(mem[0]["comments"] if mem else []),
            commentCount=(mem[0]["commentCount"] if mem else 0),
        )
    finally:
        store.close()


# ── 계정 (회원가입 · 로그인 · 계정 삭제) ──────────────────────────

@app.post("/api/auth/signup")
def auth_signup():
    data = body_json()
    email = norm_email(data.get("email"))
    if not email:
        return bad("이메일을 다시 확인해 주세요", 400, reason="invalid_email")
    pw = data.get("password")
    problem = pw_problem(pw)
    if problem:
        return bad(problem, 400, reason="weak_password")
    nick_raw = data.get("nickname")
    if nick_raw in (None, ""):
        nick = email.split("@")[0][:NICK_MAX]
    else:
        nick = s_text(nick_raw, NICK_MAX, 1)
        if nick is None:
            return bad("닉네임은 1~%d자로 넣어 주세요" % NICK_MAX, 400, reason="invalid_nickname")

    store = open_store()
    try:
        now = int(time.time())
        pw_hash = generate_password_hash(pw)
        try:
            with store.tx():
                user_id = store.user_insert({
                    "email": email, "pw_hash": pw_hash, "nickname": nick,
                    "created_at": now, "updated_at": now,
                })
                tok = start_session(store, user_id)
        except DuplicateEmail:
            return bad("이미 가입된 이메일이에요. 로그인해 주세요", 409, reason="email_exists")
        row = store.user_by_id(user_id)
        return jsonify(ok=True, token=tok, user=user_payload(row))
    finally:
        store.close()


@app.post("/api/auth/login")
def auth_login():
    data = body_json()
    email = norm_email(data.get("email"))
    pw = data.get("password")
    if not email or not isinstance(pw, str) or not pw:
        return bad("이메일과 비밀번호를 넣어 주세요", 400, reason="invalid")
    store = open_store()
    try:
        row = store.user_by_email(email)
        # Supabase 처럼 첫 기동 시점이 없는 저장소에서는 심사용 계정을 로그인 때 지연 생성한다.
        if row is None and email == REVIEW_EMAIL and store.is_remote:
            ensure_review_user(store)
            row = store.user_by_email(email)
        # 이메일이 없는 경우와 비밀번호가 틀린 경우를 같은 응답으로(가입 여부가 드러나지 않게)
        if row is None or not check_password_hash(row["pw_hash"], pw):
            return bad("이메일 또는 비밀번호가 맞지 않아요", 401, reason="bad_credentials")
        with store.tx():
            tok = start_session(store, row["id"])
            store.user_update(row["id"], {"updated_at": int(time.time())})
        return jsonify(ok=True, token=tok, user=user_payload(row))
    finally:
        store.close()


@app.get("/api/auth/me")
def auth_me():
    store = open_store()
    try:
        row = auth_user(store)
        if row is None:
            return bad("로그인이 필요해요", 401, reason="unauthorized")
        row = heal_account(store, row)
        return jsonify(ok=True, user=user_payload(row))
    finally:
        store.close()


@app.post("/api/auth/logout")
def auth_logout():
    tok = bearer_token()
    if not tok:
        return bad("로그인이 필요해요", 401, reason="unauthorized")
    store = open_store()
    try:
        with store.tx():
            store.token_delete(hash_token(tok))
        return jsonify(ok=True)
    finally:
        store.close()


@app.delete("/api/auth/me")
@app.post("/api/auth/me/delete")
def auth_delete():
    """계정 삭제(회원탈퇴). 계정·토큰·프리미엄 기록을 지우고, 커플 방도 정리한다.

    - 이 방에 남은 계정이 없으면 방 데이터(일정·준비·주제·한마디·추억 사진)까지 모두 지운다.
    - 연인의 계정이 아직 방에 있으면 방은 남기고, 나의 자리·이름·한마디만 지운다.
    """
    store = open_store()
    try:
        row = auth_user(store)
        if row is None:
            return bad("로그인이 필요해요", 401, reason="unauthorized")
        user_id = row["id"]
        uid = account_uid(user_id)
        code = row["room_code"]
        with store.tx():
            store.tokens_delete_user(user_id)
            store.purchases_delete_user(user_id)
            store.user_delete(user_id)
            # 추억: 내가 누른 하트는 지우고, 내가 올린 추억·댓글은 사진·내용을 남기되 계정 연결을 끊는다.
            store.likes_delete_uid(uid)
            store.memories_clear_author(uid)
            store.comment_clear_uid(uid)
            if code:
                room = store.room_get(code)
                if room is not None:
                    others = store.users_count_room(code)
                    slot = ""
                    if room["slot_a"] == uid:
                        slot = "a"
                    elif room["slot_b"] == uid:
                        slot = "b"
                    if others:
                        if slot:
                            store.room_update(code, {"slot_%s" % slot: "", "name_%s" % slot: ""})
                            store.note_delete(code, slot.upper())
                        touch(store, code)
                    else:
                        store.note_delete(code)
                        store.events_delete_code(code)
                        store.prep_delete_code(code)
                        store.plans_delete_code(code)
                        mids = [int(m["id"]) for m in store.memories_list(code)]
                        store.image_remove_ids([(mid, code) for mid in mids])
                        store.likes_delete_ids(mids)
                        store.comments_delete_ids(mids)
                        store.memories_delete_code(code)
                        store.room_delete(code)
        return jsonify(ok=True, deleted=True)
    finally:
        store.close()


@app.post("/api/premium")
def premium_grant():
    """인앱결제(광고 제거) 완료/복원을 계정에 저장한다. 이 방에 있으면 연인과 함께 적용된다."""
    data = body_json()
    action = data.get("action") or "purchase"
    if action not in ("purchase", "restore"):
        return bad("무엇을 할지 알려 주세요", 400, reason="invalid")
    sku = data.get("sku") or "ad_remove"
    if sku not in PREMIUM_SKUS:
        return bad("그 상품은 없어요", 404, reason="not_found")
    store = open_store()
    try:
        row = auth_user(store)
        if row is None:
            return bad("로그인이 필요해요", 401, reason="unauthorized")
        now = int(time.time())
        with store.tx():
            if not bool(row["premium"]):
                store.user_update(row["id"], {"premium": True, "premium_at": now, "updated_at": now})
                store.purchase_add(row["id"], sku, action, now)
        row = store.user_by_id(row["id"])
        out = {"ok": True, "premium": True, "sku": sku, "user": user_payload(row)}
        if row["room_code"]:
            room = store.room_get(row["room_code"])
            if room is not None:
                out["room"] = room_payload(store, row["room_code"], account_uid(row["id"]))
        return jsonify(out)
    finally:
        store.close()


if __name__ == "__main__":
    # 로컬에서는 python app.py, 호스팅에서는 gunicorn app:app
    port = int(os.environ.get("PORT", "5061"))
    debug = os.environ.get("FLASK_DEBUG", "") == "1"
    app.run(host="0.0.0.0", port=port, debug=debug)
