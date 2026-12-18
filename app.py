"""💐 우리 둘 D-Day — 커플 디데이 · 공유 일정 · 결혼준비 백엔드.

방 하나 = 6자리 코드 하나. 두 사람이 같은 코드로 들어와 같은 방을 본다.

Render 같은 호스팅에 그대로 올릴 수 있게 맞춘 배포용 사본이다.
  - 포트는 환경변수 PORT 를 따른다 (없으면 5061).
  - SQLite 파일은 DATA_DIR 아래에 둔다 (없으면 이 파일 옆).
  - Capacitor 앱(https://localhost · capacitor://localhost)에서도 부를 수 있게
    모든 응답에 CORS 헤더를 붙이고 OPTIONS 프리플라이트에 바로 답한다.
  - /privacy-policy.html · /healthz · / (상태 화면) 을 함께 제공한다.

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

로그인한 기기는 토큰의 계정("acct-<id>")이 방의 A/B 자리 값이 되어,
다른 기기에서 로그인해도 내 방·자리·프리미엄이 그대로 복원된다.
토큰이 없는 요청은 예전처럼 X-User 헤더(또는 없음)로 동작한다.

값은 DATA_DIR 아래 SQLite 파일 하나에 둔다. 요청마다 새로 뜨는 프로세스라
파일만이 남고, WAL + BEGIN IMMEDIATE 로 겹치는 요청도 안전하다.
쓰기 라우트는 모두 {ok, room, ...} 를 돌려줘 페이지가 한 번에 다시 그린다.
"""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from datetime import date

from flask import Flask, jsonify, request, send_from_directory
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))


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
APP_UID_PREFIX = "acct-"
TOKEN_DAYS = 180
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


def auth_user(conn):
    """이 요청의 토큰이 가리키는 계정. 없거나 만료면 None."""
    tok = bearer_token()
    if not tok:
        return None
    row = conn.execute(
        "SELECT u.* FROM auth_tokens t JOIN users u ON u.id = t.user_id"
        " WHERE t.token_hash=? AND t.expires_at > ?",
        (hash_token(tok), int(time.time())),
    ).fetchone()
    return row


def caller_uid(conn=None):
    """이 요청의 사람 식별자. 로그인했으면 계정("acct-<id>"), 아니면 X-User 헤더."""
    if conn is not None:
        acct = auth_user(conn)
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


def room_premium(conn, code):
    """이 방에 프리미엄 계정이 하나라도 있으면 방 전체가 프리미엄(광고 제거)."""
    row = conn.execute(
        "SELECT 1 FROM users WHERE room_code=? AND premium=1 LIMIT 1", (code,)
    ).fetchone()
    return row is not None


def start_session(conn, user_id):
    """새 토큰을 만든다. Tx 안에서 부른다."""
    now = int(time.time())
    tok = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO auth_tokens (token_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)",
        (hash_token(tok), int(user_id), now, now + TOKEN_DAYS * 86400),
    )
    return tok


def seed_review_user(conn):
    """구글 플레이 심사용 테스트 계정을 아직 없으면 하나 만들어 둔다."""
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


# ── 저장소 ─────────────────────────────────────────────────────────────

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


def touch(conn, code):
    now = int(time.time())
    conn.execute("UPDATE rooms SET updated_at=? WHERE code=?", (now, code))


def room_row(conn, code):
    return conn.execute("SELECT * FROM rooms WHERE code=?", (code,)).fetchone()


def wedding_plan_id(conn, code):
    """결혼준비 주제의 id. 없으면 첫 주제, 그것도 없으면 0."""
    row = conn.execute(
        "SELECT id FROM plans WHERE code=?"
        " ORDER BY CASE WHEN title='결혼준비' THEN 0 ELSE 1 END, sort ASC, id ASC LIMIT 1",
        (code,),
    ).fetchone()
    return row["id"] if row else 0


def seed_plans(conn, code, now=None, move_items=False):
    """기본 주제 셋을 심는다. move_items 면 이미 있던 항목을 첫 주제로 옮긴다(예전 방)."""
    now = int(time.time()) if now is None else now
    first_id = 0
    for i, (title, emoji, items) in enumerate(SEED_PLANS):
        cur = conn.execute(
            "INSERT INTO plans (code, title, emoji, sort, created_at) VALUES (?,?,?,?,?)",
            (code, title, emoji, i, now),
        )
        pid = cur.lastrowid
        if i == 0:
            first_id = pid
        if move_items:
            continue
        for j, (item_title, cat) in enumerate(items):
            conn.execute(
                "INSERT INTO prep (code, plan_id, title, category, owner, cost, done, sort, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (code, pid, item_title, cat, "both", 0, 0, j, now),
            )
    if move_items and first_id:
        conn.execute("UPDATE prep SET plan_id=? WHERE code=? AND plan_id=0", (first_id, code))
    conn.execute("UPDATE rooms SET plans_ready=1 WHERE code=?", (code,))


def ensure_plans(conn, code):
    """주제가 아직 없는 방(예전 데이터)에 기본 주제를 만들고, 주인 없는 항목을 붙여 준다.

    rooms.plans_ready 로 한 번만 하게 표시한다. 그래야 사용자가 주제를 다 지운 방에
    기본 주제가 다시 생기지 않는다. 잃는 항목은 없다.
    """
    row = conn.execute("SELECT plans_ready FROM rooms WHERE code=?", (code,)).fetchone()
    if row is None:
        return
    if int(row["plans_ready"] or 0):
        orphan = conn.execute(
            "SELECT COUNT(*) AS n FROM prep WHERE code=?"
            " AND plan_id NOT IN (SELECT id FROM plans WHERE code=?)",
            (code, code),
        ).fetchone()["n"]
        if not orphan:
            return
    with Tx(conn):
        row = conn.execute("SELECT plans_ready FROM rooms WHERE code=?", (code,)).fetchone()
        if row is None:
            return
        if not int(row["plans_ready"] or 0):
            seed_plans(conn, code, move_items=True)
            touch(conn, code)
            return
        pid = wedding_plan_id(conn, code)
        if not pid:
            now = int(time.time())
            cur = conn.execute(
                "INSERT INTO plans (code, title, emoji, sort, created_at) VALUES (?,?,?,?,?)",
                (code, "우리 플랜", PLAN_EMOJI_DEFAULT, 0, now),
            )
            pid = cur.lastrowid
        conn.execute(
            "UPDATE prep SET plan_id=? WHERE code=?"
            " AND plan_id NOT IN (SELECT id FROM plans WHERE code=?)",
            (pid, code, code),
        )
        touch(conn, code)


def claim_slot(conn, row, uid, prefer=None, account=False):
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
            conn.execute("UPDATE rooms SET slot_%s=? WHERE code=?" % prefer, (uid, code))
            return prefer
        if account:
            # 고른 자리를 다른 계정이 쓰고 있다 -> 다른 자리로 밀어 넣지 않고 돌려보낸다
            return None
    for s in ("A", "B"):
        if held[s] == "":
            conn.execute("UPDATE rooms SET slot_%s=? WHERE code=?" % s, (uid, code))
            return s
    return None


def vacate_slot(conn, code, uid):
    """이 방에서 이 사람의 자리를 비운다(방 데이터는 그대로)."""
    conn.execute("UPDATE rooms SET slot_a='' WHERE code=? AND slot_a=?", (code, uid))
    conn.execute("UPDATE rooms SET slot_b='' WHERE code=? AND slot_b=?", (code, uid))


def link_account(conn, user_row, code, slot):
    """계정에 방·자리를 저장한다. 전에 있던 방의 내 자리는 비운다. Tx 안에서 부른다."""
    uid = account_uid(user_row["id"])
    old = user_row["room_code"]
    if old and old != code:
        vacate_slot(conn, old, uid)
    conn.execute(
        "UPDATE users SET room_code=?, slot=?, updated_at=? WHERE id=?",
        (code, slot or "", int(time.time()), user_row["id"]),
    )
    return conn.execute("SELECT * FROM users WHERE id=?", (user_row["id"],)).fetchone()


def heal_account(conn, row):
    """계정에 적힌 방·자리가 실제 방과 맞는지 맞춘다(지워진 방이면 비운다)."""
    code = row["room_code"]
    if not code:
        return row
    room = room_row(conn, code)
    uid = account_uid(row["id"])
    slot = ""
    if room is not None:
        if room["slot_a"] == uid:
            slot = "A"
        elif room["slot_b"] == uid:
            slot = "B"
    if not slot:
        with Tx(conn):
            conn.execute(
                "UPDATE users SET room_code='', slot='', updated_at=? WHERE id=?",
                (int(time.time()), row["id"]),
            )
        return conn.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
    if slot != row["slot"]:
        with Tx(conn):
            conn.execute(
                "UPDATE users SET slot=?, updated_at=? WHERE id=?",
                (slot, int(time.time()), row["id"]),
            )
        return conn.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
    return row


def room_payload(conn, code, uid):
    row = room_row(conn, code)
    if row is None:
        return None

    notes = {
        "A": {"text": "", "mood": "", "updatedAt": 0},
        "B": {"text": "", "mood": "", "updatedAt": 0},
    }
    for n in conn.execute("SELECT * FROM notes WHERE code=?", (code,)):
        if n["slot"] in notes:
            notes[n["slot"]] = {"text": n["text"], "mood": n["mood"], "updatedAt": n["updated_at"]}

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
        for r in conn.execute(
            "SELECT * FROM events WHERE code=?"
            " ORDER BY date ASC, CASE WHEN time='' THEN 0 ELSE 1 END ASC, time ASC, id ASC",
            (code,),
        )
    ]

    ensure_plans(conn, code)

    plans = [
        {"id": r["id"], "title": r["title"], "emoji": r["emoji"]}
        for r in conn.execute(
            "SELECT * FROM plans WHERE code=? ORDER BY sort ASC, id ASC", (code,)
        )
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
        for r in conn.execute(
            "SELECT * FROM prep WHERE code=? ORDER BY sort ASC, id ASC", (code,)
        )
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
        "premium": room_premium(conn, code),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def ok_room(conn, code, uid, extra=None):
    payload = {"ok": True, "code": code, "room": room_payload(conn, code, uid)}
    if extra:
        payload.update(extra)
    return jsonify(payload)


def require_room(conn, data):
    """본문의 code 로 방을 찾는다. (row, code) 또는 (None, 응답)"""
    code = norm_code(data.get("code"))
    if not code:
        return None, None, bad("코드는 숫자 6자리예요")
    row = room_row(conn, code)
    if row is None:
        return None, code, bad("그 코드의 방을 찾지 못했어요", 404, reason="not_found")
    return row, code, None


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
  <p>이 주소가 앱의 <code>COUPLE_API_BASE</code> 에 들어갑니다. 방 데이터는 이 서버의 SQLite 파일에 저장됩니다.</p>
  <p><a href="/app">앱 화면 미리 열어 보기 →</a> &nbsp;·&nbsp; <a href="/privacy-policy.html">개인정보처리방침 보기 →</a></p>
  <p><strong>앱이 쓰는 주소</strong></p>
  <ul>
    <li><code>/api/load</code> · <code>/api/room?code=000000</code></li>
    <li><code>/api/room/create</code> · <code>/api/room/join</code> · <code>/api/room/settings</code></li>
    <li><code>/api/room/slot</code> · <code>/api/room/note</code></li>
    <li><code>/api/room/event</code> · <code>/api/room/prep</code> · <code>/api/room/plan</code></li>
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
    """Render 상태 확인(health check)용. 아주 가볍게 답한다."""
    return jsonify(ok=True, app=APP_NAME, v=APP_VERSION)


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
    conn = db()
    try:
        acct = auth_user(conn)
        uid = account_uid(acct["id"]) if acct is not None else caller_uid(conn)
        slot_a, slot_b = (uid, "") if slot == "A" else ("", uid)
        code = None
        for _ in range(12):
            cand = "%06d" % secrets.randbelow(1000000)
            try:
                with Tx(conn):
                    now = int(time.time())
                    conn.execute(
                        "INSERT INTO rooms (code, name_a, name_b, start_date, wedding_date, theme,"
                        " slot_a, slot_b, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (cand, name_a, name_b, start, wed, theme, slot_a, slot_b, now, now),
                    )
                    seed_plans(conn, cand, now=now)
                    if acct is not None:
                        link_account(conn, acct, cand, slot)
                code = cand
                break
            except sqlite3.IntegrityError:
                continue
        if not code:
            return bad("코드를 만들지 못했어요. 잠시 뒤 다시 시도해 주세요", 503, reason="busy")
        extra = None
        if acct is not None:
            extra = {"user": user_payload(conn.execute("SELECT * FROM users WHERE id=?", (acct["id"],)).fetchone())}
        return ok_room(conn, code, uid, extra)
    finally:
        conn.close()


@app.post("/api/room/join")
def room_join():
    data = body_json()
    conn = db()
    try:
        row, code, err = require_room(conn, data)
        if err is not None:
            return err
        acct = auth_user(conn)
        uid = account_uid(acct["id"]) if acct is not None else caller_uid(conn)
        prefer = data.get("slot") if data.get("slot") in ("A", "B") else None
        extra = None
        if uid:
            with Tx(conn):
                fresh = room_row(conn, code)
                got = claim_slot(conn, fresh, uid, prefer, account=acct is not None)
                if acct is not None and got:
                    link_account(conn, acct, code, got)
                    touch(conn, code)
            if acct is not None:
                extra = {"user": user_payload(conn.execute("SELECT * FROM users WHERE id=?", (acct["id"],)).fetchone())}
                if got:
                    extra["joined"] = got
        return ok_room(conn, code, uid, extra)
    finally:
        conn.close()


@app.get("/api/room")
def room_get():
    conn = db()
    try:
        row, code, err = require_room(conn, request.args.to_dict())
        if err is not None:
            return err
        return ok_room(conn, code, caller_uid(conn))
    finally:
        conn.close()


@app.post("/api/room/slot")
def room_slot():
    data = body_json()
    conn = db()
    try:
        row, code, err = require_room(conn, data)
        if err is not None:
            return err
        acct = auth_user(conn)
        uid = account_uid(acct["id"]) if acct is not None else caller_uid(conn)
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
        with Tx(conn):
            column = "slot_a" if want == "A" else "slot_b"
            other = "slot_b" if want == "A" else "slot_a"
            conn.execute("UPDATE rooms SET %s=? WHERE code=?" % column, (uid, code))
            conn.execute("UPDATE rooms SET %s='' WHERE code=? AND %s=?" % (other, other), (code, uid))
            if acct is not None:
                link_account(conn, acct, code, want)
            touch(conn, code)
        extra = None
        if acct is not None:
            extra = {"user": user_payload(conn.execute("SELECT * FROM users WHERE id=?", (acct["id"],)).fetchone())}
        return ok_room(conn, code, uid, extra)
    finally:
        conn.close()


@app.post("/api/room/settings")
def room_settings():
    data = body_json()
    conn = db()
    try:
        row, code, err = require_room(conn, data)
        if err is not None:
            return err

        sets, args = [], []
        names = data.get("names") if isinstance(data.get("names"), dict) else {}
        if "a" in names:
            v = s_text(names.get("a"), 12, 0)
            if v is None:
                return bad("이름은 12자까지 넣을 수 있어요")
            sets.append("name_a=?")
            args.append(v)
        if "b" in names:
            v = s_text(names.get("b"), 12, 0)
            if v is None:
                return bad("이름은 12자까지 넣을 수 있어요")
            sets.append("name_b=?")
            args.append(v)
        if "startDate" in data:
            v = s_date(data.get("startDate"), allow_empty=True)
            if v is None:
                return bad("사귄 날짜를 다시 확인해 주세요")
            sets.append("start_date=?")
            args.append(v)
        if "weddingDate" in data:
            # 빈 값은 '지우기'로 받아들인다.
            v = s_date(data.get("weddingDate"), allow_empty=True)
            if v is None:
                return bad("결혼 예정일을 다시 확인해 주세요")
            sets.append("wedding_date=?")
            args.append(v)
        if "theme" in data:
            v = data.get("theme")
            if v not in THEMES:
                return bad("테마를 다시 골라 주세요")
            sets.append("theme=?")
            args.append(v)
        if not sets:
            return bad("바꿀 내용이 없어요")

        with Tx(conn):
            args.append(code)
            conn.execute("UPDATE rooms SET %s WHERE code=?" % ", ".join(sets), tuple(args))
            touch(conn, code)
        return ok_room(conn, code, caller_uid(conn))
    finally:
        conn.close()


@app.post("/api/room/note")
def room_note():
    data = body_json()
    conn = db()
    try:
        row, code, err = require_room(conn, data)
        if err is not None:
            return err
        uid = caller_uid(conn)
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

        with Tx(conn):
            conn.execute(
                "INSERT INTO notes (code, slot, text, mood, updated_at) VALUES (?,?,?,?,?)"
                " ON CONFLICT(code, slot) DO UPDATE SET"
                " text=excluded.text, mood=excluded.mood, updated_at=excluded.updated_at",
                (code, slot, text, mood, int(time.time())),
            )
            touch(conn, code)
        return ok_room(conn, code, uid, {"notes": room_payload(conn, code, uid)["notes"]})
    finally:
        conn.close()


@app.post("/api/room/event")
def room_event():
    data = body_json()
    conn = db()
    try:
        row, code, err = require_room(conn, data)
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
            with Tx(conn):
                n = conn.execute("SELECT COUNT(*) FROM events WHERE code=?", (code,)).fetchone()[0]
                if n >= MAX_EVENTS:
                    return bad("일정이 너무 많아요. 오래된 일정을 지워 주세요", 409, reason="full")
                cur = conn.execute(
                    "INSERT INTO events (code, date, time, title, category, who, done, created_at)"
                    " VALUES (?,?,?,?,?,?,0,?)",
                    (code, day, tm, title, category, who, now),
                )
                new_id = cur.lastrowid
                touch(conn, code)
            return ok_room(conn, code, caller_uid(conn), {"id": new_id})

        if action in ("toggle", "delete"):
            eid = s_int(data.get("id"), 1, 2 ** 62)
            if eid is None:
                return bad("일정을 찾지 못했어요")
            target = conn.execute(
                "SELECT * FROM events WHERE id=? AND code=?", (eid, code)
            ).fetchone()
            if target is None:
                return bad("그 일정을 찾지 못했어요", 404, reason="not_found")
            with Tx(conn):
                if action == "toggle":
                    conn.execute("UPDATE events SET done=? WHERE id=?", (0 if target["done"] else 1, eid))
                else:
                    conn.execute("DELETE FROM events WHERE id=?", (eid,))
                touch(conn, code)
            return ok_room(conn, code, caller_uid(conn), {"id": eid})

        return bad("무엇을 할지 알려 주세요")
    finally:
        conn.close()


@app.post("/api/room/prep")
def room_prep():
    data = body_json()
    conn = db()
    try:
        row, code, err = require_room(conn, data)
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
            ensure_plans(conn, code)
            plan_ids = [
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM plans WHERE code=? ORDER BY sort ASC, id ASC", (code,)
                )
            ]
            if not plan_ids:
                return bad("먼저 플랜 주제를 만들어 주세요", 400, reason="no_plan")
            raw_plan = data.get("planId")
            if raw_plan in (None, ""):
                plan_id = plan_ids[0]
            else:
                plan_id = s_int(raw_plan, 1, 2 ** 62)
                if plan_id is None or plan_id not in plan_ids:
                    return bad("그 주제를 찾지 못했어요", 404, reason="not_found")
            with Tx(conn):
                n = conn.execute("SELECT COUNT(*) FROM prep WHERE code=?", (code,)).fetchone()[0]
                if n >= MAX_PREP:
                    return bad("준비 항목이 너무 많아요", 409, reason="full")
                top = conn.execute(
                    "SELECT COALESCE(MAX(sort), -1) FROM prep WHERE code=? AND plan_id=?",
                    (code, plan_id),
                ).fetchone()[0]
                cur = conn.execute(
                    "INSERT INTO prep (code, plan_id, title, category, owner, cost, done, sort, created_at)"
                    " VALUES (?,?,?,?,?,?,0,?,?)",
                    (code, plan_id, title, category, owner, cost, top + 1, now),
                )
                new_id = cur.lastrowid
                touch(conn, code)
            return ok_room(conn, code, caller_uid(conn), {"id": new_id, "planId": plan_id})

        if action in ("toggle", "cost", "delete"):
            pid = s_int(data.get("id"), 1, 2 ** 62)
            if pid is None:
                return bad("준비 항목을 찾지 못했어요")
            target = conn.execute(
                "SELECT * FROM prep WHERE id=? AND code=?", (pid, code)
            ).fetchone()
            if target is None:
                return bad("그 준비 항목을 찾지 못했어요", 404, reason="not_found")
            with Tx(conn):
                if action == "toggle":
                    conn.execute("UPDATE prep SET done=? WHERE id=?", (0 if target["done"] else 1, pid))
                elif action == "cost":
                    cost = s_int(data.get("cost"), 0, MAX_COST)
                    if cost is None:
                        return bad("비용은 0원부터 1억원까지 넣을 수 있어요")
                    conn.execute("UPDATE prep SET cost=? WHERE id=?", (cost, pid))
                else:
                    conn.execute("DELETE FROM prep WHERE id=?", (pid,))
                touch(conn, code)
            return ok_room(conn, code, caller_uid(conn), {"id": pid})

        return bad("무엇을 할지 알려 주세요")
    finally:
        conn.close()


@app.post("/api/room/plan")
def room_plan():
    """플랜 주제(우리 플랜) 추가 · 이름/아이콘 바꾸기 · 삭제."""
    data = body_json()
    conn = db()
    try:
        row, code, err = require_room(conn, data)
        if err is not None:
            return err
        ensure_plans(conn, code)
        action = data.get("action") or "add"
        now = int(time.time())

        if action == "add":
            title = s_text(data.get("title"), MAX_PLAN_TITLE)
            if not title:
                return bad("주제 이름은 1~16자로 넣어 주세요")
            emoji = s_emoji(data.get("emoji"), PLAN_EMOJI_DEFAULT)
            if emoji is None:
                return bad("주제 아이콘을 다시 골라 주세요")
            with Tx(conn):
                n = conn.execute("SELECT COUNT(*) FROM plans WHERE code=?", (code,)).fetchone()[0]
                if n >= MAX_PLANS:
                    return bad("주제가 너무 많아요. 쓰지 않는 주제를 지워 주세요", 409, reason="full")
                dup = conn.execute(
                    "SELECT id FROM plans WHERE code=? AND title=?", (code, title)
                ).fetchone()
                if dup is not None:
                    return bad("같은 이름의 주제가 이미 있어요", 409, reason="dup")
                top = conn.execute(
                    "SELECT COALESCE(MAX(sort), -1) FROM plans WHERE code=?", (code,)
                ).fetchone()[0]
                cur = conn.execute(
                    "INSERT INTO plans (code, title, emoji, sort, created_at) VALUES (?,?,?,?,?)",
                    (code, title, emoji, top + 1, now),
                )
                new_pid = cur.lastrowid
                touch(conn, code)
            return ok_room(conn, code, caller_uid(conn), {"planId": new_pid})

        if action in ("rename", "delete"):
            pid = s_int(data.get("planId"), 1, 2 ** 62)
            if pid is None:
                return bad("주제를 찾지 못했어요")
            target = conn.execute(
                "SELECT * FROM plans WHERE id=? AND code=?", (pid, code)
            ).fetchone()
            if target is None:
                return bad("그 주제를 찾지 못했어요", 404, reason="not_found")

            if action == "delete":
                # 주제를 지우면 그 안의 항목도 같이 지운다(다른 주제는 그대로).
                with Tx(conn):
                    conn.execute("DELETE FROM prep WHERE code=? AND plan_id=?", (code, pid))
                    conn.execute("DELETE FROM plans WHERE id=?", (pid,))
                    touch(conn, code)
                return ok_room(conn, code, caller_uid(conn), {"planId": pid, "deleted": True})

            sets, args = [], []
            title = None
            if data.get("title") not in (None, ""):
                title = s_text(data.get("title"), MAX_PLAN_TITLE)
                if not title:
                    return bad("주제 이름은 1~16자로 넣어 주세요")
                sets.append("title=?")
                args.append(title)
            if data.get("emoji") not in (None, ""):
                emoji = s_emoji(data.get("emoji"))
                if emoji is None:
                    return bad("주제 아이콘을 다시 골라 주세요")
                sets.append("emoji=?")
                args.append(emoji)
            if not sets:
                return bad("바꿀 내용이 없어요")
            if title is not None:
                dup = conn.execute(
                    "SELECT id FROM plans WHERE code=? AND title=? AND id<>?", (code, title, pid)
                ).fetchone()
                if dup is not None:
                    return bad("같은 이름의 주제가 이미 있어요", 409, reason="dup")
            with Tx(conn):
                args.append(pid)
                conn.execute("UPDATE plans SET %s WHERE id=?" % ", ".join(sets), tuple(args))
                touch(conn, code)
            return ok_room(conn, code, caller_uid(conn), {"planId": pid})

        return bad("무엇을 할지 알려 주세요")
    finally:
        conn.close()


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

    conn = db()
    try:
        now = int(time.time())
        pw_hash = generate_password_hash(pw)
        try:
            with Tx(conn):
                cur = conn.execute(
                    "INSERT INTO users (email, pw_hash, nickname, created_at, updated_at) VALUES (?,?,?,?,?)",
                    (email, pw_hash, nick, now, now),
                )
                user_id = cur.lastrowid
                tok = start_session(conn, user_id)
        except sqlite3.IntegrityError:
            return bad("이미 가입된 이메일이에요. 로그인해 주세요", 409, reason="email_exists")
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        return jsonify(ok=True, token=tok, user=user_payload(row))
    finally:
        conn.close()


@app.post("/api/auth/login")
def auth_login():
    data = body_json()
    email = norm_email(data.get("email"))
    pw = data.get("password")
    if not email or not isinstance(pw, str) or not pw:
        return bad("이메일과 비밀번호를 넣어 주세요", 400, reason="invalid")
    conn = db()
    try:
        row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        # 이메일이 없는 경우와 비밀번호가 틀린 경우를 같은 응답으로(가입 여부가 드러나지 않게)
        if row is None or not check_password_hash(row["pw_hash"], pw):
            return bad("이메일 또는 비밀번호가 맞지 않아요", 401, reason="bad_credentials")
        with Tx(conn):
            tok = start_session(conn, row["id"])
            conn.execute("UPDATE users SET updated_at=? WHERE id=?", (int(time.time()), row["id"]))
        return jsonify(ok=True, token=tok, user=user_payload(row))
    finally:
        conn.close()


@app.get("/api/auth/me")
def auth_me():
    conn = db()
    try:
        row = auth_user(conn)
        if row is None:
            return bad("로그인이 필요해요", 401, reason="unauthorized")
        row = heal_account(conn, row)
        return jsonify(ok=True, user=user_payload(row))
    finally:
        conn.close()


@app.post("/api/auth/logout")
def auth_logout():
    tok = bearer_token()
    if not tok:
        return bad("로그인이 필요해요", 401, reason="unauthorized")
    conn = db()
    try:
        with Tx(conn):
            conn.execute("DELETE FROM auth_tokens WHERE token_hash=?", (hash_token(tok),))
        return jsonify(ok=True)
    finally:
        conn.close()


@app.delete("/api/auth/me")
@app.post("/api/auth/me/delete")
def auth_delete():
    """계정 삭제(회원탈퇴). 계정·토큰·프리미엄 기록을 지우고, 커플 방도 정리한다.

    - 이 방에 남은 계정이 없으면 방 데이터(일정·준비·주제·한마디)까지 모두 지운다.
    - 연인의 계정이 아직 방에 있으면 방은 남기고, 나의 자리·이름·한마디만 지운다.
    """
    conn = db()
    try:
        row = auth_user(conn)
        if row is None:
            return bad("로그인이 필요해요", 401, reason="unauthorized")
        user_id = row["id"]
        uid = account_uid(user_id)
        code = row["room_code"]
        now = int(time.time())
        with Tx(conn):
            conn.execute("DELETE FROM auth_tokens WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM purchases WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM users WHERE id=?", (user_id,))
            if code:
                room = room_row(conn, code)
                if room is not None:
                    others = conn.execute(
                        "SELECT COUNT(*) AS n FROM users WHERE room_code=?", (code,)
                    ).fetchone()["n"]
                    slot = ""
                    if room["slot_a"] == uid:
                        slot = "a"
                    elif room["slot_b"] == uid:
                        slot = "b"
                    if others:
                        if slot:
                            conn.execute("UPDATE rooms SET slot_%s='' WHERE code=?" % slot, (code,))
                            conn.execute("UPDATE rooms SET name_%s='' WHERE code=?" % slot, (code,))
                            conn.execute("DELETE FROM notes WHERE code=? AND slot=?", (code, slot.upper()))
                        touch(conn, code)
                    else:
                        conn.execute("DELETE FROM notes WHERE code=?", (code,))
                        conn.execute("DELETE FROM events WHERE code=?", (code,))
                        conn.execute("DELETE FROM prep WHERE code=?", (code,))
                        conn.execute("DELETE FROM plans WHERE code=?", (code,))
                        conn.execute("DELETE FROM rooms WHERE code=?", (code,))
        return jsonify(ok=True, deleted=True)
    finally:
        conn.close()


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
    conn = db()
    try:
        row = auth_user(conn)
        if row is None:
            return bad("로그인이 필요해요", 401, reason="unauthorized")
        now = int(time.time())
        with Tx(conn):
            if not row["premium"]:
                conn.execute(
                    "UPDATE users SET premium=1, premium_at=?, updated_at=? WHERE id=?",
                    (now, now, row["id"]),
                )
                conn.execute(
                    "INSERT INTO purchases (user_id, sku, source, created_at) VALUES (?,?,?,?)",
                    (row["id"], sku, action, now),
                )
        row = conn.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
        out = {"ok": True, "premium": True, "sku": sku, "user": user_payload(row)}
        if row["room_code"]:
            room = room_row(conn, row["room_code"])
            if room is not None:
                out["room"] = room_payload(conn, row["room_code"], account_uid(row["id"]))
        return jsonify(out)
    finally:
        conn.close()


if __name__ == "__main__":
    # 로컬에서는 python app.py, 호스팅에서는 gunicorn app:app
    port = int(os.environ.get("PORT", "5061"))
    debug = os.environ.get("FLASK_DEBUG", "") == "1"
    app.run(host="0.0.0.0", port=port, debug=debug)
