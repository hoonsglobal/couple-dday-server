"""🗄️ 우리 둘 커플 서버 — Supabase 모드 점검 (PostgREST·Storage 흉내 서버)

실행:  python test_supabase.py
(flask 만 있으면 됩니다 — 표준 라이브러리 http.server 로 Supabase 를 흉내 냅니다)

이 파일은 실제 네트워크(Supabase)를 부르지 않습니다. 127.0.0.1 에 작은 HTTP 서버를
띄워 PostgREST(`/rest/v1/...`) 와 Storage(`/storage/v1/...`) 를 흉내 내고,
SUPABASE_URL · SUPABASE_SERVICE_ROLE_KEY 환경변수를 그 주소로 가리켜 app.py 를
그대로(Flask test client 로) 돌리면서 방·계정·일정·플랜·추억 사진·계정 삭제까지
확인합니다. SQLite 모드는 기존 test_app.py 가 그대로 담당합니다.
"""
import base64
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.parse
from datetime import date  # noqa: F401  (문서용)
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SERVICE_KEY = "test-service-role-key"

FAILS = []
PASSED = 0


def check(name, cond, extra=""):
    global PASSED
    if cond:
        PASSED += 1
        print("  ✅", name)
    else:
        FAILS.append(name + (" — " + str(extra) if extra else ""))
        print("  ❌", name, extra)


# ── Supabase 흉내 ──────────────────────────────────────────────────────
class MockSupabase:
    """메모리 안의 표(테이블)와 스토리지 버킷. PostgREST·Storage 의 쓰는 부분만 구현."""

    ID_TABLES = ("users", "events", "plans", "prep", "memories", "memory_comments")
    TABLES = ("rooms", "users", "auth_tokens", "events", "plans", "prep",
              "memories", "memory_likes", "memory_comments")
    UNIQUE = {
        "rooms": ("code",),
        "users": ("email",),
        "auth_tokens": ("token_hash",),
        "memory_likes": ("memory_id", "uid"),
    }
    DEFAULTS = {
        "rooms": {
            "name_a": "", "name_b": "", "start_date": "", "wedding_date": "", "theme": "mint",
            "slot_a": "", "slot_b": "", "plans_ready": False,
            "note_a_text": "", "note_a_mood": "", "note_a_at": 0,
            "note_b_text": "", "note_b_mood": "", "note_b_at": 0,
            "created_at": 0, "updated_at": 0,
        },
        "users": {
            "nickname": "", "room_code": "", "slot": "", "premium": False, "premium_at": 0,
            "purchases": [], "created_at": 0, "updated_at": 0,
        },
        "auth_tokens": {"created_at": 0, "expires_at": 0},
        "events": {"time": "", "category": "데이트", "who": "both", "done": False, "created_at": 0},
        "plans": {"emoji": "🎯", "sort": 0, "created_at": 0},
        "prep": {"plan_id": 0, "category": "기타", "owner": "both", "cost": 0,
                 "done": False, "sort": 0, "created_at": 0},
        "memories": {"title": "", "place": "", "image_key": "", "author_uid": "",
                     "author_slot": "", "created_at": 0},
        "memory_likes": {"created_at": 0},
        "memory_comments": {"uid": "", "slot": "", "created_at": 0},
    }

    def __init__(self):
        self.key = SERVICE_KEY
        self.tables = {t: [] for t in self.TABLES}
        self.seq = {}
        self.storage = {}       # "memories/<code>/<id>.jpg" -> (bytes, content_type)
        self.requests = []      # (method, path+query)
        self.bad_auth = 0
        self.fail = False          # 모든 요청 503
        self.fail_storage = False  # Storage 업로드만 500
        self.lock = threading.Lock()

    # ── 표 동작 ──
    def _defaults(self, table, row):
        out = dict(self.DEFAULTS.get(table, {}))
        out.update(row)
        if "purchases" in out and isinstance(out["purchases"], list):
            out["purchases"] = json.loads(json.dumps(out["purchases"]))
        if table in self.ID_TABLES and not out.get("id"):
            self.seq[table] = self.seq.get(table, 0) + 1
            out["id"] = self.seq[table]
        return out

    def _conflict(self, table, row):
        keys = self.UNIQUE.get(table)
        if not keys:
            return False
        for ex in self.tables[table]:
            if all(ex.get(k) == row.get(k) for k in keys):
                return True
        return False

    @staticmethod
    def _val_str(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if v is None:
            return ""
        return str(v)

    def _match(self, row, key, expr):
        if expr.startswith("eq."):
            return self._val_str(row.get(key)) == expr[3:]
        if expr.startswith("neq."):
            return self._val_str(row.get(key)) != expr[4:]
        if expr.startswith("gt."):
            try:
                return float(row.get(key) or 0) > float(expr[3:])
            except ValueError:
                return False
        if expr.startswith("is."):
            want = expr[3:].lower()
            if want == "true":
                return row.get(key) is True
            if want == "false":
                return row.get(key) is False
            if want == "null":
                return row.get(key) is None
            return False
        if expr.startswith("in.(") and expr.endswith(")"):
            vals = [v.strip().strip('"') for v in expr[4:-1].split(",") if v != ""]
            return self._val_str(row.get(key)) in vals
        raise ValueError("mock: 모르는 필터 " + expr)

    def _filtered(self, table, pairs):
        rows = self.tables[table]
        for key, expr in pairs:
            rows = [r for r in rows if self._match(r, key, expr)]
        return rows

    def get(self, table, pairs):
        limit = None
        filters = []
        for k, v in pairs:
            if k in ("select", "order"):
                continue
            if k == "limit":
                limit = int(v)
                continue
            filters.append((k, v))
        rows = [json.loads(json.dumps(r)) for r in self._filtered(table, filters)]
        if limit is not None:
            rows = rows[:limit]
        return 200, rows

    def insert(self, table, body, prefer):
        rows = body if isinstance(body, list) else [body]
        ignore = "resolution=ignore-duplicates" in (prefer or "")
        rep = "return=representation" in (prefer or "")
        inserted = []
        for raw in rows:
            row = self._defaults(table, raw)
            if self._conflict(table, row):
                if ignore:
                    continue
                return 409, {"code": "23505", "message": "duplicate key value violates unique constraint"}
            self.tables[table].append(row)
            inserted.append(json.loads(json.dumps(row)))
        return 201, (inserted if rep else None)

    def patch(self, table, body, pairs, prefer):
        rep = "return=representation" in (prefer or "")
        rows = self._filtered(table, pairs)
        for r in rows:
            r.update(body)
        return 200, ([json.loads(json.dumps(r)) for r in rows] if rep else None)

    def delete_rows(self, table, pairs):
        rows = self._filtered(table, pairs)
        for r in rows:
            self.tables[table].remove(r)
        return 204, None


def start_mock(mr):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _send(self, status, body=None, ctype="application/json"):
            if body is None:
                data = b""
            elif isinstance(body, (bytes, bytearray)):
                data = bytes(body)
            else:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            if ctype:
                self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if data:
                self.wfile.write(data)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(n) if n else b""

        def _enter(self):
            with mr.lock:
                mr.requests.append((self.command, self.path))
            if self.headers.get("apikey") != mr.key or \
                    self.headers.get("Authorization") != "Bearer " + mr.key:
                with mr.lock:
                    mr.bad_auth += 1
                self._send(401, {"message": "Invalid API key"})
                return False
            if mr.fail:
                self._send(503, {"message": "mock supabase down"})
                return False
            return True

        def _parsed(self):
            u = urllib.parse.urlparse(self.path)
            pairs = urllib.parse.parse_qsl(u.query, keep_blank_values=True)
            return u.path, pairs

        # GET ── PostgREST 조회 · Storage 다운로드
        def do_GET(self):
            if not self._enter():
                return
            path, pairs = self._parsed()
            with mr.lock:
                if path.startswith("/rest/v1/"):
                    table = path[len("/rest/v1/"):]
                    if table not in mr.tables:
                        self._send(404, {"message": "relation does not exist"})
                        return
                    status, data = mr.get(table, pairs)
                    self._send(status, data)
                    return
                if path.startswith("/storage/v1/object/authenticated/"):
                    key = path[len("/storage/v1/object/authenticated/"):]
                    obj = mr.storage.get(key)
                    if obj is None:
                        self._send(400, {"statusCode": "404", "error": "not_found",
                                         "message": "Object not found"})
                        return
                    self._send(200, obj[0], obj[1])
                    return
            self._send(404, {"message": "not found"})

        # POST ── PostgREST 추가 · Storage 업로드
        def do_POST(self):
            if not self._enter():
                return
            path, pairs = self._parsed()
            raw = self._body()
            with mr.lock:
                if path.startswith("/rest/v1/"):
                    table = path[len("/rest/v1/"):]
                    if table not in mr.tables:
                        self._send(404, {"message": "relation does not exist"})
                        return
                    body = json.loads(raw.decode("utf-8"))
                    status, data = mr.insert(table, body, self.headers.get("Prefer"))
                    self._send(status, data)
                    return
                if path.startswith("/storage/v1/object/"):
                    if mr.fail_storage:
                        self._send(500, {"statusCode": "500", "message": "storage down"})
                        return
                    key = path[len("/storage/v1/object/"):]
                    bucket, _, obj_path = key.partition("/")
                    if bucket != "memories" or not obj_path:
                        self._send(400, {"message": "bucket not found"})
                        return
                    ctype = self.headers.get("Content-Type") or "application/octet-stream"
                    mr.storage[bucket + "/" + obj_path] = (bytes(raw), ctype)
                    self._send(200, {"Key": bucket + "/" + obj_path})
                    return
            self._send(404, {"message": "not found"})

        # PATCH ── PostgREST 수정
        def do_PATCH(self):
            if not self._enter():
                return
            path, pairs = self._parsed()
            raw = self._body()
            with mr.lock:
                if path.startswith("/rest/v1/"):
                    table = path[len("/rest/v1/"):]
                    if table not in mr.tables:
                        self._send(404, {"message": "relation does not exist"})
                        return
                    body = json.loads(raw.decode("utf-8"))
                    filters = [(k, v) for k, v in pairs if k not in ("select", "order", "limit")]
                    status, data = mr.patch(table, body, filters, self.headers.get("Prefer"))
                    self._send(status, data)
                    return
            self._send(404, {"message": "not found"})

        # DELETE ── PostgREST 삭제 · Storage 삭제(하나 / prefixes 여러 개)
        def do_DELETE(self):
            if not self._enter():
                return
            path, pairs = self._parsed()
            raw = self._body()
            with mr.lock:
                if path.startswith("/rest/v1/"):
                    table = path[len("/rest/v1/"):]
                    if table not in mr.tables:
                        self._send(404, {"message": "relation does not exist"})
                        return
                    filters = [(k, v) for k, v in pairs if k not in ("select", "order", "limit")]
                    status, data = mr.delete_rows(table, filters)
                    self._send(status, data)
                    return
                if path.startswith("/storage/v1/object/"):
                    rest = path[len("/storage/v1/object/"):]
                    bucket, _, obj_path = rest.partition("/")
                    if bucket != "memories":
                        self._send(400, {"message": "bucket not found"})
                        return
                    if obj_path:
                        key = "memories/" + obj_path
                        if key in mr.storage:
                            del mr.storage[key]
                            self._send(200, {"message": "Successfully deleted"})
                        else:
                            self._send(404, {"statusCode": "404", "message": "Object not found"})
                        return
                    # 여러 개 한꺼번에: {"prefixes": ["1/2.jpg", ...]}
                    try:
                        body = json.loads((raw or b"{}").decode("utf-8"))
                    except ValueError:
                        body = {}
                    for p in body.get("prefixes") or []:
                        mr.storage.pop("memories/" + p, None)
                    self._send(200, [{"name": p} for p in (body.get("prefixes") or [])])
                    return
            self._send(404, {"message": "not found"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# ── 공통 도우미 ───────────────────────────────────────────────────────
def jpeg_data_url(n=240):
    raw = b"\xff\xd8\xff\xe0" + b"\x00" * max(0, n - 6) + b"\xff\xd9"
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii"), raw


def H(token=None, **extra):
    h = dict(extra)
    if token:
        h["Authorization"] = "Bearer " + token
    return h


def main():
    mr = MockSupabase()
    srv = start_mock(mr)
    port = srv.server_address[1]

    data_dir = tempfile.mkdtemp(prefix="couple-sb-test-")
    os.environ["DATA_DIR"] = data_dir
    os.environ["SUPABASE_URL"] = "http://127.0.0.1:%d" % port
    os.environ["SUPABASE_SERVICE_ROLE_KEY"] = SERVICE_KEY

    import app as server  # noqa: E402  (환경변수를 먼저 정해야 해서 아래에서 import)

    c = server.app.test_client()
    try:
        run_all(server, c, mr)

        print()
        if FAILS:
            print("실패 %d개:" % len(FAILS))
            for f in FAILS:
                print(" -", f)
            return 1
        print("Supabase 모드 모두 통과 ✅ (%d개 확인)" % PASSED)
        return 0
    finally:
        srv.shutdown()


def run_all(server, c, mr):
    print("· 설정 · /healthz (Supabase 1행 조회로 일시정지 방지)")
    check("SUPABASE_URL + 키가 있으면 Supabase 모드", server.supabase_enabled() is True)
    st = server.open_store()
    check("open_store() 가 SupabaseStore 를 연다", isinstance(st, server.SupabaseStore))
    st.close()
    check("Supabase 모드에서는 SQLite 파일을 만들지 않는다", not os.path.exists(server.db_path()))

    r = c.get("/healthz")
    d = r.get_json() or {}
    check("GET /healthz → 200 · ok · app · db=supabase",
          r.status_code == 200 and d.get("ok") is True and d.get("app") == "couple-dday"
          and d.get("db") == "supabase", str(d))
    pings = [p for m, p in mr.requests if m == "GET" and p.startswith("/rest/v1/rooms?")]
    check("/healthz 가 Supabase DB 에 1행 조회(LIMIT 1)를 보낸다",
          any("select=code" in p and "limit=1" in p for p in pings), str(pings[:3]))

    print("· 방 · 계정 없이 (X-User) 기본 동작")
    r = c.post("/api/room/create", json={
        "names": {"a": "성훈", "b": "하연"}, "startDate": "2024-02-14",
        "weddingDate": "2027-04-24", "theme": "sky",
    }, headers={"X-User": "u1"})
    d = r.get_json() or {}
    code = d.get("code") or ""
    room = d.get("room") or {}
    check("POST /api/room/create → 200 · 6자리 코드",
          r.status_code == 200 and bool(re.fullmatch(r"\d{6}", str(code))), str(d)[:200])
    check("새 방에 기본 주제 3개(결혼준비·여행가기·데이트 버킷)",
          [p.get("title") for p in room.get("plans") or []] == ["결혼준비", "여행가기", "데이트 버킷"],
          str(room.get("plans"))[:200])
    check("새 방에 준비 항목 15개 · 주제마다 progress",
          len(room.get("prep") or []) == 15
          and all(isinstance(p.get("progress"), dict) for p in room.get("plans") or []))
    check("만든 사람은 A · 테마 sky · 결혼 예정일", room.get("me") == "A"
          and room.get("theme") == "sky" and room.get("weddingDate") == "2027-04-24")
    saved = [x for x in mr.tables["rooms"] if x["code"] == code]
    check("rooms 표에 plans_ready=true 저장",
          len(saved) == 1 and saved[0].get("plans_ready") is True, str(saved)[:200])
    check("plans · prep 표에 방 코드로 저장됨",
          sum(1 for x in mr.tables["plans"] if x["code"] == code) == 3
          and sum(1 for x in mr.tables["prep"] if x["code"] == code) == 15)

    # 같은 코드로 한 번 더 넣으면 room_insert 가 False (409 unique) → 새 번호로 재시도할 수 있게
    st = server.open_store()
    try:
        check("이미 있는 방 코드는 room_insert 가 False (409)",
              st.room_insert(code, {"name_a": "x", "name_b": "y", "created_at": 1, "updated_at": 1}) is False)
    finally:
        st.close()

    r = c.get("/api/room?code=" + code)
    d = r.get_json() or {}
    check("GET /api/room → 200 · 이름·주제 그대로",
          r.status_code == 200 and (d.get("room") or {}).get("names") == {"a": "성훈", "b": "하연"}
          and len((d.get("room") or {}).get("plans") or []) == 3)
    r = c.get("/api/room?code=000001")
    check("없는 코드는 404", r.status_code == 404 and (r.get_json() or {}).get("reason") == "not_found")
    r = c.get("/api/room?code=12ab")
    check("잘못된 코드는 400", r.status_code == 400)

    r = c.post("/api/room/settings", json={"code": code, "weddingDate": "", "theme": "peach",
                                           "names": {"b": "하연2"}}, headers={"X-User": "u1"})
    d = r.get_json() or {}
    check("POST /api/room/settings → 반영",
          r.status_code == 200 and (d.get("room") or {}).get("theme") == "peach"
          and (d.get("room") or {}).get("weddingDate") == ""
          and (d.get("room") or {}).get("names", {}).get("b") == "하연2")

    r = c.post("/api/room/note", json={"code": code, "slot": "A", "text": "오늘도 고마워", "mood": "🥰"},
               headers={"X-User": "u1"})
    d = r.get_json() or {}
    check("POST /api/room/note → 한마디 저장",
          r.status_code == 200 and (d.get("room") or {}).get("notes", {}).get("A", {}).get("text") == "오늘도 고마워"
          and (d.get("room") or {}).get("notes", {}).get("A", {}).get("mood") == "🥰")
    check("한마디가 rooms 의 note_a_* 열에 저장됨",
          [x for x in mr.tables["rooms"] if x["code"] == code][0].get("note_a_text") == "오늘도 고마워")
    r = c.post("/api/room/note", json={"code": code, "slot": "B", "text": "상대 글"}, headers={"X-User": "u1"})
    check("상대 자리(B) 한마디는 403 not_mine",
          r.status_code == 403 and (r.get_json() or {}).get("reason") == "not_mine")
    r = c.post("/api/room/note", json={"code": code, "slot": "B", "text": "고마워", "mood": ""},
               headers={"X-User": "u2"})
    check("u2 의 B 한마디 저장",
          r.status_code == 200 and ((r.get_json() or {}).get("room") or {}).get("notes", {}).get("B", {}).get("text") == "고마워")

    # 일정 — 시간 있는 것과 없는 것의 정렬(빈 시간이 먼저)
    r = c.post("/api/room/event", json={"code": code, "action": "add", "title": "웨딩홀 투어",
                                        "date": "2026-12-24", "time": "14:00"}, headers={"X-User": "u1"})
    e1 = (r.get_json() or {}).get("id")
    check("POST /api/room/event 추가 → id", r.status_code == 200 and bool(e1), str(r.get_json())[:160])
    r = c.post("/api/room/event", json={"code": code, "action": "add", "title": "종일 준비",
                                        "date": "2026-12-24", "time": ""}, headers={"X-User": "u1"})
    e2 = (r.get_json() or {}).get("id")
    r = c.post("/api/room/event", json={"code": code, "action": "add", "title": "이른 약속",
                                        "date": "2026-12-24", "time": "09:00"}, headers={"X-User": "u1"})
    e3 = (r.get_json() or {}).get("id")
    r = c.get("/api/room?code=" + code)
    evs = (r.get_json() or {}).get("room", {}).get("events") or []
    check("일정 정렬: 빈 시간 → 09:00 → 14:00",
          [e["title"] for e in evs] == ["종일 준비", "이른 약속", "웨딩홀 투어"], str(evs)[:200])
    r = c.post("/api/room/event", json={"code": code, "action": "toggle", "id": e1}, headers={"X-User": "u1"})
    ev1 = [e for e in ((r.get_json() or {}).get("room") or {}).get("events") or [] if e["id"] == e1][0]
    check("일정 toggle → done=True", ev1.get("done") is True)
    r = c.post("/api/room/event", json={"code": code, "action": "delete", "id": e2}, headers={"X-User": "u1"})
    check("일정 delete", r.status_code == 200 and len(((r.get_json() or {}).get("room") or {}).get("events") or []) == 2)
    r = c.post("/api/room/event", json={"code": code, "action": "delete", "id": 999999}, headers={"X-User": "u1"})
    check("없는 일정 삭제는 404", r.status_code == 404)
    r = c.post("/api/room/event", json={"code": code, "action": "add", "title": "x", "date": "2026-01-01", "time": "25:00"},
               headers={"X-User": "u1"})
    check("잘못된 시간은 400", r.status_code == 400)

    # 플랜 주제 · 준비 항목
    r = c.get("/api/room?code=" + code)
    plans = (r.get_json() or {}).get("room", {}).get("plans") or []
    trip = [p for p in plans if p["title"] == "여행가기"][0]
    r = c.post("/api/room/prep", json={"code": code, "action": "add", "planId": trip["id"],
                                       "title": "오사카 호텔", "category": "숙소", "cost": 400000},
               headers={"X-User": "u1"})
    d = r.get_json() or {}
    pid = d.get("id")
    check("POST /api/room/prep 추가(여행가기) → id·planId",
          r.status_code == 200 and bool(pid) and d.get("planId") == trip["id"], str(d)[:160])
    room = d.get("room") or {}
    trip2 = [p for p in room.get("plans") or [] if p["id"] == trip["id"]][0]
    check("그 주제 예산 total 400000 · count 4", trip2.get("budget", {}).get("total") == 400000
          and trip2.get("count") == 4, str(trip2)[:200])
    r = c.post("/api/room/prep", json={"code": code, "action": "toggle", "id": pid}, headers={"X-User": "u1"})
    room = (r.get_json() or {}).get("room") or {}
    trip2 = [p for p in room.get("plans") or [] if p["id"] == trip["id"]][0]
    check("준비 항목 toggle → spent 400000 · 진행률 25%",
          trip2.get("budget", {}).get("spent") == 400000 and trip2.get("progress", {}).get("pct") == 25)
    r = c.post("/api/room/prep", json={"code": code, "action": "cost", "id": pid, "cost": 350000},
               headers={"X-User": "u1"})
    room = (r.get_json() or {}).get("room") or {}
    check("준비 항목 비용 변경 → 350000", room.get("budget", {}).get("total") == 350000)
    r = c.post("/api/room/prep", json={"code": code, "action": "add", "planId": 999999, "title": "x"},
               headers={"X-User": "u1"})
    check("없는 주제로 항목 추가는 404", r.status_code == 404)

    r = c.post("/api/room/plan", json={"code": code, "action": "add", "title": "반려동물", "emoji": "🐾"},
               headers={"X-User": "u1"})
    pet_id = (r.get_json() or {}).get("planId")
    check("POST /api/room/plan 주제 추가 → planId", r.status_code == 200 and bool(pet_id), str(r.get_json())[:160])
    r = c.post("/api/room/plan", json={"code": code, "action": "add", "title": "반려동물", "emoji": "🐾"},
               headers={"X-User": "u1"})
    check("같은 이름 주제는 409 dup", r.status_code == 409 and (r.get_json() or {}).get("reason") == "dup")
    r = c.post("/api/room/prep", json={"code": code, "action": "add", "planId": pet_id,
                                       "title": "동물병원 예약", "category": "병원"}, headers={"X-User": "u1"})
    pet_prep = (r.get_json() or {}).get("id")
    r = c.post("/api/room/plan", json={"code": code, "action": "rename", "planId": pet_id,
                                       "title": "우리 강아지", "emoji": "🌱"}, headers={"X-User": "u1"})
    room = (r.get_json() or {}).get("room") or {}
    check("주제 이름·아이콘 변경",
          r.status_code == 200
          and [p for p in room.get("plans") or [] if p["id"] == pet_id][0].get("title") == "우리 강아지")
    r = c.post("/api/room/plan", json={"code": code, "action": "delete", "planId": pet_id}, headers={"X-User": "u1"})
    room = (r.get_json() or {}).get("room") or {}
    check("주제 삭제 → 그 안의 항목도 함께 삭제",
          r.status_code == 200 and pet_prep not in [x["id"] for x in room.get("prep") or []]
          and pet_id not in [p["id"] for p in room.get("plans") or []])

    # ── 계정 (회원가입·로그인·방 연결·프리미엄) ──
    print("· 계정 · 로그인 · 방 연결 · 프리미엄")
    r = c.post("/api/auth/signup", json={"email": "not-an-email", "password": "abc12345"})
    check("잘못된 이메일은 400 invalid_email",
          r.status_code == 400 and (r.get_json() or {}).get("reason") == "invalid_email")
    r = c.post("/api/auth/signup", json={"email": "Seonghun@Test.com", "password": "HonS2026!", "nickname": "성훈"})
    d = r.get_json() or {}
    tok_a = d.get("token") or ""
    user_a = d.get("user") or {}
    check("회원가입 → 200 · 토큰 · 이메일 소문자",
          r.status_code == 200 and bool(tok_a) and user_a.get("email") == "seonghun@test.com"
          and user_a.get("nickname") == "성훈", str(d)[:200])
    check("응답에 비밀번호·해시가 없다",
          "pw_hash" not in json.dumps(d) and "password" not in json.dumps(d))
    r = c.post("/api/auth/signup", json={"email": "seonghun@test.com", "password": "Another2026!"})
    check("같은 이메일 재가입은 409 email_exists",
          r.status_code == 409 and (r.get_json() or {}).get("reason") == "email_exists")
    r = c.post("/api/auth/login", json={"email": "seonghun@test.com", "password": "WrongPass1"})
    check("틀린 비밀번호 401 bad_credentials",
          r.status_code == 401 and (r.get_json() or {}).get("reason") == "bad_credentials")
    r = c.post("/api/auth/login", json={"email": "nobody@test.com", "password": "HonS2026!"})
    check("없는 이메일도 같은 401", r.status_code == 401)

    # 심사용 계정 — Supabase 에서는 첫 로그인 때 지연 생성
    check("심사용 계정은 아직 없다", not [u for u in mr.tables["users"] if u["email"] == server.REVIEW_EMAIL])
    r = c.post("/api/auth/login", json={"email": server.REVIEW_EMAIL, "password": server.REVIEW_PASSWORD})
    d = r.get_json() or {}
    check("심사용 계정으로 첫 로그인 → 자동 생성 뒤 200 · 닉네임 구글심사",
          r.status_code == 200 and bool(d.get("token"))
          and (d.get("user") or {}).get("nickname") == server.REVIEW_NICKNAME, str(d)[:160])

    r = c.get("/api/auth/me", headers=H(tok_a))
    check("GET /api/auth/me → 내 계정", r.status_code == 200 and (r.get_json() or {}).get("user", {}).get("email") == "seonghun@test.com")
    r = c.get("/api/auth/me")
    check("토큰 없이 /api/auth/me → 401", r.status_code == 401)

    # ── 토큰 슬라이딩 만료 ──
    print("· 토큰 슬라이딩 만료 (Supabase)")
    r = c.post("/api/auth/signup", json={"email": "slide@test.com", "password": "SlidePw2026!"})
    tok_slide = (r.get_json() or {}).get("token") or ""
    th_slide = server.hash_token(tok_slide)
    srows = [t for t in mr.tables["auth_tokens"] if t["token_hash"] == th_slide]
    check("슬라이딩 확인용 가입 → 토큰 1개 · 만료는 약 180일 뒤",
          r.status_code == 200 and len(srows) == 1
          and abs(int(srows[0]["expires_at"]) - (int(time.time()) + server.TOKEN_DAYS * 86400)) < 120,
          str(srows[:1])[:120])

    def token_patches():
        return [p for m, p in mr.requests if m == "PATCH" and p.startswith("/rest/v1/auth_tokens?")]

    n_patch0 = len(token_patches())
    exp0_sb = int(srows[0]["expires_at"])
    r = c.get("/api/auth/me", headers=H(tok_slide))
    check("넉넉히 남은 토큰은 /api/auth/me 200 · auth_tokens PATCH 없음",
          r.status_code == 200 and len(token_patches()) == n_patch0, str(token_patches()[n_patch0:]))
    check("충분한 토큰의 만료 시각은 그대로", int(srows[0]["expires_at"]) == exp0_sb)

    # 임박한 토큰(10일 남음) → 인증 통과와 함께 지금부터 180일로 연장
    srows[0]["expires_at"] = int(time.time()) + 10 * 86400
    before = int(time.time())
    r = c.get("/api/auth/me", headers=H(tok_slide))
    after = int(time.time())
    check("임박한 토큰은 /api/auth/me 통과와 함께 자동 연장",
          r.status_code == 200 and len(token_patches()) == n_patch0 + 1
          and before + server.TOKEN_DAYS * 86400 <= int(srows[0]["expires_at"]) <= after + server.TOKEN_DAYS * 86400,
          "status=%s patches=%s 남은일=%.1f" % (r.status_code, len(token_patches()) - n_patch0,
                                              (int(srows[0]["expires_at"]) - time.time()) / 86400.0))
    r = c.get("/api/room?code=000000", headers=H(tok_slide))
    check("연장 직후 일반 API 에서는 추가 PATCH 없음",
          r.status_code == 404 and len(token_patches()) == n_patch0 + 1,
          "status=%s patches=%s" % (r.status_code, len(token_patches()) - n_patch0))

    r = c.post("/api/room/create", json={"names": {"a": "슬", "b": "라이드"}}, headers=H(tok_slide))
    slide_code = (r.get_json() or {}).get("code") or ""
    check("슬라이딩 확인용 방 생성 → 6자리 코드", r.status_code == 200 and len(slide_code) == 6)
    srows[0]["expires_at"] = int(time.time()) + 149 * 86400
    r = c.get("/api/room?code=" + slide_code, headers=H(tok_slide))
    check("일반 인증 API 통과 시에도 슬라이딩 연장",
          r.status_code == 200 and len(token_patches()) == n_patch0 + 2,
          "status=%s patches=%s" % (r.status_code, len(token_patches()) - n_patch0))

    # 만료된 토큰 → 401 유지, 연장 없음
    expired_at = int(time.time()) - 10
    srows[0]["expires_at"] = expired_at
    n_patch1 = len(token_patches())
    r = c.get("/api/auth/me", headers=H(tok_slide))
    check("만료된 토큰은 401 · 연장하지 않음",
          r.status_code == 401 and len(token_patches()) == n_patch1 and int(srows[0]["expires_at"]) == expired_at,
          "status=%s" % r.status_code)

    # 연장 실패 → 요청은 그대로 통과
    srows[0]["expires_at"] = int(time.time()) + 5 * 86400
    keep_exp = int(srows[0]["expires_at"])
    orig_extend = server.SupabaseStore.token_extend

    def boom_extend(self, token_hash, new_expires_at):
        raise server.SupabaseError("mock extend fail")

    server.SupabaseStore.token_extend = boom_extend
    try:
        r = c.get("/api/auth/me", headers=H(tok_slide))
    finally:
        server.SupabaseStore.token_extend = orig_extend
    check("연장이 실패해도 /api/auth/me 는 200",
          r.status_code == 200 and (r.get_json() or {}).get("ok") is True, "status=%s" % r.status_code)
    check("연장 실패 시 만료 시각은 그대로", int(srows[0]["expires_at"]) == keep_exp)
    c.delete("/api/auth/me", headers=H(tok_slide))

    # 로그인한 채 방 만들기 → A · 계정에 방 코드 저장
    r = c.post("/api/room/create", json={"names": {"a": "성훈", "b": "하연"}, "startDate": "2021-03-11",
                                         "weddingDate": "2027-04-24"}, headers=H(tok_a))
    d = r.get_json() or {}
    room_code = d.get("code") or ""
    room = d.get("room") or {}
    check("로그인한 채 방 만들기 → 내 자리 A · 계정에 방 코드",
          r.status_code == 200 and room.get("me") == "A"
          and (d.get("user") or {}).get("roomCode") == room_code
          and (d.get("user") or {}).get("slot") == "A", str(d.get("user")))
    check("새 방은 프리미엄 아님", room.get("premium") is False)

    # 다른 기기에서 같은 계정 로그인 → 방·자리 복원
    r = c.post("/api/auth/login", json={"email": "seonghun@test.com", "password": "HonS2026!"})
    tok_a2 = (r.get_json() or {}).get("token") or ""
    check("다른 기기 로그인 → 계정에 방 코드 그대로", (r.get_json() or {}).get("user", {}).get("roomCode") == room_code)
    r = c.get("/api/room?code=" + room_code, headers=H(tok_a2))
    check("다른 기기에서도 내 자리 A 복원", (r.get_json() or {}).get("room", {}).get("me") == "A")

    # 연인 가입 → 코드로 B 연결
    r = c.post("/api/auth/signup", json={"email": "hayeon@test.com", "password": "HayE2026!", "nickname": "하연"})
    tok_b = (r.get_json() or {}).get("token") or ""
    r = c.post("/api/room/join", json={"code": room_code, "slot": "B"}, headers=H(tok_b))
    d = r.get_json() or {}
    check("초대 코드로 B 연결",
          r.status_code == 200 and (d.get("room") or {}).get("me") == "B"
          and (d.get("user") or {}).get("roomCode") == room_code
          and (d.get("room") or {}).get("names") == {"a": "성훈", "b": "하연"}, str(d.get("user")))

    # 세 번째 계정 — 꽉 찬 방
    r = c.post("/api/auth/signup", json={"email": "third@test.com", "password": "Third2026!"})
    tok_c = (r.get_json() or {}).get("token") or ""
    r = c.post("/api/room/join", json={"code": room_code, "slot": "A"}, headers=H(tok_c))
    check("꽉 찬 방에 다른 계정 → 자리 없음(me None)",
          r.status_code == 200 and (r.get_json() or {}).get("room", {}).get("me") is None)
    r = c.get("/api/auth/me", headers=H(tok_c))
    check("자리를 못 받으면 계정에 방이 저장되지 않는다", (r.get_json() or {}).get("user", {}).get("roomCode") == "")
    r = c.post("/api/room/slot", json={"code": room_code, "slot": "B"}, headers=H(tok_c))
    check("남의 자리로 슬롯 변경 409 taken",
          r.status_code == 409 and (r.get_json() or {}).get("reason") == "taken")

    # 프리미엄
    r = c.post("/api/premium", json={"sku": "ad_remove", "action": "purchase"}, headers=H(tok_a))
    d = r.get_json() or {}
    check("결제 완료 → 계정·방 프리미엄",
          r.status_code == 200 and (d.get("user") or {}).get("premium") is True
          and (d.get("room") or {}).get("premium") is True, str(d)[:160])
    ua = [u for u in mr.tables["users"] if u["email"] == "seonghun@test.com"][0]
    check("구매 기록이 users.purchases(JSONB)에 남는다",
          isinstance(ua.get("purchases"), list) and len(ua["purchases"]) == 1
          and ua["purchases"][0].get("sku") == "ad_remove" and ua["purchases"][0].get("source") == "purchase")
    r = c.get("/api/room?code=" + room_code, headers=H(tok_b))
    check("같은 방 연인에게도 프리미엄", (r.get_json() or {}).get("room", {}).get("premium") is True)
    r = c.post("/api/premium", json={"sku": "ad_remove", "action": "restore"}, headers=H(tok_a2))
    ua = [u for u in mr.tables["users"] if u["email"] == "seonghun@test.com"][0]
    check("복원 요청 200 · 구매 기록은 늘지 않음", r.status_code == 200 and len(ua.get("purchases") or []) == 1)
    r = c.post("/api/premium", json={"sku": "other_sku"}, headers=H(tok_a))
    check("모르는 상품 404", r.status_code == 404)
    r = c.post("/api/premium", json={"sku": "ad_remove"})
    check("로그인 없이 프리미엄 401", r.status_code == 401)

    # 예전 기기(X-User) 방 이어가기
    r = c.post("/api/room/create", json={"names": {"a": "성훈", "b": "하연"}}, headers={"X-User": "legacy-device-0001"})
    legacy = (r.get_json() or {}).get("code") or ""
    r = c.post("/api/auth/signup", json={"email": "legacy-owner@test.com", "password": "LegAcy2026!", "nickname": "주인"})
    tok_owner = (r.get_json() or {}).get("token") or ""
    r = c.post("/api/room/join", json={"code": legacy, "slot": "A"}, headers=H(tok_owner))
    check("로그인 계정이 예전 기기 자리(A)를 넘겨받는다", (r.get_json() or {}).get("room", {}).get("me") == "A")
    r = c.get("/api/room?code=" + legacy, headers={"X-User": "legacy-device-0001"})
    check("자리를 넘겨준 예전 기기는 보기만(me 없음)", (r.get_json() or {}).get("room", {}).get("me") is None)

    # 로그아웃
    r = c.post("/api/auth/logout", headers=H(tok_a2))
    r2 = c.get("/api/auth/me", headers=H(tok_a2))
    check("로그아웃한 토큰만 무효(다른 기기 토큰은 유효)",
          r.status_code == 200 and r2.status_code == 401
          and c.get("/api/auth/me", headers=H(tok_a)).status_code == 200)

    # 방이 사라진 계정은 heal_account 가 방 연결을 비운다
    r = c.post("/api/auth/signup", json={"email": "heal@test.com", "password": "HealPw2026!"})
    tok_heal = (r.get_json() or {}).get("token") or ""
    r = c.post("/api/room/create", json={"names": {"a": "힐", "b": "링"}}, headers=H(tok_heal))
    heal_code = (r.get_json() or {}).get("code") or ""
    for t in ("prep", "plans", "events", "rooms"):
        mr.tables[t] = [x for x in mr.tables[t] if x.get("code") != heal_code]
    r = c.get("/api/auth/me", headers=H(tok_heal))
    hu = (r.get_json() or {}).get("user") or {}
    check("방이 지워진 계정은 /api/auth/me 에서 roomCode·slot 이 비워진다",
          r.status_code == 200 and hu.get("roomCode") == "" and hu.get("slot") == "", str(hu))
    c.delete("/api/auth/me", headers=H(tok_heal))

    # ── 추억 타임라인 ──
    print("· 추억 타임라인 — 사진은 Storage `memories` 버킷, 메타는 memories 표")
    url_j, raw_j = jpeg_data_url()
    r = c.get("/api/memories?code=" + room_code, headers=H(tok_a))
    check("GET /api/memories 빈 방 → []", r.status_code == 200 and (r.get_json() or {}).get("memories") == [])
    r = c.post("/api/memories", json={"code": room_code, "date": "2026-12-20", "title": "첫 벚꽃",
                                      "place": "석촌호수", "image": url_j})
    check("로그인 없이 올리기 403 no_user",
          r.status_code == 403 and (r.get_json() or {}).get("reason") == "no_user")
    r = c.post("/api/memories", json={"code": room_code, "date": "2026-12-20", "title": "첫 벚꽃",
                                      "place": "석촌호수", "image": url_j}, headers=H(tok_c))
    check("방 멤버가 아니면 올리기 403 not_member",
          r.status_code == 403 and (r.get_json() or {}).get("reason") == "not_member")
    r = c.post("/api/memories", json={"code": room_code, "date": "2026-13-40", "image": url_j}, headers=H(tok_a))
    check("이상한 날짜 400", r.status_code == 400)
    r = c.post("/api/memories", json={"code": room_code, "date": "2026-12-20", "image": ""}, headers=H(tok_a))
    check("사진 없이 400 no_image",
          r.status_code == 400 and (r.get_json() or {}).get("reason") == "no_image")
    r = c.post("/api/memories", json={"code": room_code, "date": "2026-12-20",
                                      "image": "data:image/png;base64,iVBORw0KGgo="}, headers=H(tok_a))
    check("JPEG 가 아닌 사진 400 invalid_image",
          r.status_code == 400 and (r.get_json() or {}).get("reason") == "invalid_image")
    r = c.post("/api/memories", json={"code": room_code, "date": "2026-12-20",
                                      "title": "가" * 61, "image": url_j}, headers=H(tok_a))
    check("제목 60자 초과 400", r.status_code == 400)
    big_url, _ = jpeg_data_url(server.MAX_MEMORY_IMAGE_BYTES + 64)
    r = c.post("/api/memories", json={"code": room_code, "date": "2026-12-20", "image": big_url}, headers=H(tok_a))
    check("사진 1.5MB 초과 413 too_large",
          r.status_code == 413 and (r.get_json() or {}).get("reason") == "too_large")

    r = c.post("/api/memories", json={"code": room_code, "date": "2026-12-20", "title": "첫 벚꽃",
                                      "place": "석촌호수", "image": url_j}, headers=H(tok_a))
    d = r.get_json() or {}
    mid1 = d.get("id")
    mem = d.get("memory") or {}
    check("POST /api/memories → 200 · id · 작성자 A 성훈",
          r.status_code == 200 and bool(mid1) and mem.get("author") == "A"
          and mem.get("authorName") == "성훈" and mem.get("mine") is True, str(d)[:200])
    check("imageUrl 은 api/memories/<id>/image?k=열쇠",
          (mem.get("imageUrl") or "").startswith("api/memories/%s/image?k=" % mid1)
          and len((mem.get("imageUrl") or "").split("?k=")[-1]) >= 10)
    check("목록 응답에 사진 바이트가 없다", "base64" not in json.dumps(mem) and "bytes" not in json.dumps(mem))
    obj_key = "memories/%s/%s.jpg" % (room_code, mid1)
    check("사진이 Storage `memories` 버킷의 <방코드>/<id>.jpg 로 올라갔다",
          obj_key in mr.storage and mr.storage[obj_key][0] == raw_j
          and mr.storage[obj_key][1] == "image/jpeg")
    check("memories 표에는 image_key·author_uid·author_slot 저장(사진 바이트 없음)",
          all("bytes" not in k for k in [x for x in mr.tables["memories"] if x["id"] == mid1][0].keys()))

    img_url = mem.get("imageUrl") or ""
    r = c.get("/" + img_url)
    check("GET 사진(열쇠 맞음) → 200 image/jpeg · 바이트 그대로",
          r.status_code == 200 and r.mimetype == "image/jpeg" and r.get_data() == raw_j,
          "status=%s type=%s" % (r.status_code, r.mimetype))
    r = c.get("/api/memories/%s/image" % mid1)
    check("열쇠 없이 사진 요청 → 404", r.status_code == 404)
    r = c.get("/api/memories/%s/image?k=wrong-key" % mid1)
    check("틀린 열쇠로 사진 요청 → 404", r.status_code == 404)
    r = c.get("/api/memories/999999/image")
    check("없는 사진 → 404", r.status_code == 404)

    r = c.post("/api/memories", json={"code": room_code, "date": "2026-11-03", "title": "가을 산책",
                                      "place": "", "image": url_j}, headers=H(tok_b))
    d = r.get_json() or {}
    mid2 = d.get("id")
    check("상대 B 도 올린다(작성자 B 하연)",
          r.status_code == 200 and (d.get("memory") or {}).get("author") == "B"
          and (d.get("memory") or {}).get("authorName") == "하연")
    r = c.get("/api/memories?code=" + room_code, headers=H(tok_a))
    d = r.get_json() or {}
    check("목록은 날짜 최신순 [12/20, 11/03]",
          [m["id"] for m in d.get("memories") or []] == [mid1, mid2])
    m2 = [m for m in d["memories"] if m["id"] == mid2][0]
    check("A 화면에서 B 글은 mine=false", m2.get("mine") is False)

    # 하트
    r = c.post("/api/memories/%s/like" % mid1, json={}, headers=H(tok_b))
    d = r.get_json() or {}
    check("B 하트 → liked true · 1개", r.status_code == 200 and d.get("liked") is True and d.get("likeCount") == 1)
    r = c.get("/api/memories?code=" + room_code, headers=H(tok_b))
    m1 = [m for m in (r.get_json() or {}).get("memories", []) if m["id"] == mid1][0]
    check("B 목록에서 liked=true · 1개", m1.get("liked") is True and m1.get("likeCount") == 1)
    r = c.get("/api/memories?code=" + room_code, headers=H(tok_a))
    m1 = [m for m in (r.get_json() or {}).get("memories", []) if m["id"] == mid1][0]
    check("A 목록에서는 liked=false · 1개", m1.get("liked") is False and m1.get("likeCount") == 1)
    r = c.post("/api/memories/%s/like" % mid1, json={}, headers=H(tok_b))
    check("한 번 더 누르면 취소 → 0", (r.get_json() or {}).get("liked") is False and (r.get_json() or {}).get("likeCount") == 0)
    r = c.post("/api/memories/%s/like" % mid1, json={})
    check("로그인 없이 하트 403", r.status_code == 403)
    r = c.post("/api/memories/%s/like" % mid1, json={}, headers=H(tok_c))
    check("방 멤버 아닌 사람 하트 403", r.status_code == 403)
    r = c.post("/api/memories/999999/like", json={}, headers=H(tok_a))
    check("없는 추억 하트 404", r.status_code == 404)

    # 댓글
    r = c.post("/api/memories/%s/comments" % mid1, json={"text": "너무 예뻐"}, headers=H(tok_b))
    d = r.get_json() or {}
    cs = d.get("comments") or []
    check("B 댓글 → 1개 · 이름 하연", r.status_code == 200 and d.get("commentCount") == 1
          and len(cs) == 1 and cs[0].get("authorName") == "하연" and cs[0].get("text") == "너무 예뻐", str(d)[:200])
    r = c.post("/api/memories/%s/comments" % mid1, json={"text": "고마워"}, headers=H(tok_a))
    d = r.get_json() or {}
    check("A 댓글 → 2개 순서대로",
          r.status_code == 200 and d.get("commentCount") == 2
          and [(x.get("authorName"), x.get("text")) for x in d.get("comments", [])] == [("하연", "너무 예뻐"), ("성훈", "고마워")])
    r = c.post("/api/memories/%s/comments" % mid1, json={"text": "   "}, headers=H(tok_a))
    check("빈 댓글 400", r.status_code == 400)
    r = c.post("/api/memories/%s/comments" % mid1, json={"text": "가" * 201}, headers=H(tok_a))
    check("댓글 200자 초과 400", r.status_code == 400)
    r = c.post("/api/memories/%s/comments" % mid1, json={"text": "해킹"}, headers=H(tok_c))
    check("방 멤버 아닌 사람 댓글 403", r.status_code == 403)

    # 사진 업로드 실패 → 반쪽 추억이 남지 않는다
    mr.fail_storage = True
    before = len([x for x in mr.tables["memories"] if x["code"] == room_code])
    r = c.post("/api/memories", json={"code": room_code, "date": "2026-12-21", "title": "실패할 추억",
                                      "image": url_j}, headers=H(tok_a))
    mr.fail_storage = False
    after = len([x for x in mr.tables["memories"] if x["code"] == room_code])
    check("사진 저장 실패 → 503 JSON db_error · 추억 행도 되돌림",
          r.status_code == 503 and (r.get_json() or {}).get("reason") == "db_error" and before == after,
          "status=%s before=%s after=%s" % (r.status_code, before, after))

    # 삭제 — 방 멤버(B)도 지울 수 있고, Storage 사진도 함께 지워진다
    r = c.delete("/api/memories/%s" % mid1, headers=H(tok_b))
    check("방 멤버 B 가 A 의 추억 삭제 → 200", r.status_code == 200 and (r.get_json() or {}).get("deleted") is True)
    check("Storage 사진도 삭제됨", obj_key not in mr.storage)
    r = c.get("/api/memories/%s/image?k=%s" % (mid1, img_url.split("?k=")[-1]))
    check("삭제한 사진은 404", r.status_code == 404)
    r = c.delete("/api/memories/%s" % mid1, headers=H(tok_b))
    check("이미 지운 추억 다시 삭제 404", r.status_code == 404)
    r = c.get("/api/memories?code=" + room_code, headers=H(tok_a))
    check("삭제 후 목록에는 mid2 만", [m["id"] for m in (r.get_json() or {}).get("memories", [])] == [mid2])
    r = c.delete("/api/memories/%s" % mid2, headers=H(tok_c))
    check("방 멤버 아닌 사람 삭제 403", r.status_code == 403)

    # 개수 상한
    old_max = server.MAX_MEMORIES
    try:
        server.MAX_MEMORIES = 1
        r = c.post("/api/memories", json={"code": room_code, "date": "2026-12-21", "image": url_j}, headers=H(tok_a))
        check("방당 추억 상한 초과 409 full",
              r.status_code == 409 and (r.get_json() or {}).get("reason") == "full")
    finally:
        server.MAX_MEMORIES = old_max

    # ── 계정 삭제 ──
    print("· 계정 삭제(회원탈퇴) — 방 정리 · 추억 보존 · Storage 사진 삭제")
    # mid2 (B 가 올림) 에 A·B 둘 다 하트, A 가 댓글
    c.post("/api/memories/%s/like" % mid2, json={}, headers=H(tok_a))
    c.post("/api/memories/%s/like" % mid2, json={}, headers=H(tok_b))
    c.post("/api/memories/%s/comments" % mid2, json={"text": "좋았던 날"}, headers=H(tok_a))
    r = c.get("/api/memories?code=" + room_code, headers=H(tok_a))
    m2 = (r.get_json() or {}).get("memories", [{}])[0]
    check("삭제 전 mid2 하트 2개 · 댓글 1개", m2.get("likeCount") == 2 and m2.get("commentCount") == 1)
    # B 의 한마디·자리 확인
    r = c.post("/api/room/note", json={"code": room_code, "slot": "B", "text": "B 한마디"}, headers=H(tok_b))
    check("삭제 전 B 한마디", r.status_code == 200)

    r = c.delete("/api/auth/me", headers=H(tok_b))
    check("B 계정 삭제 200 deleted", r.status_code == 200 and (r.get_json() or {}).get("deleted") is True)
    r = c.post("/api/auth/login", json={"email": "hayeon@test.com", "password": "HayE2026!"})
    check("삭제한 계정은 로그인 안 됨", r.status_code == 401)
    r = c.get("/api/auth/me", headers=H(tok_b))
    check("삭제한 계정의 토큰 무효", r.status_code == 401)
    r = c.get("/api/room?code=" + room_code, headers=H(tok_a))
    room = (r.get_json() or {}).get("room") or {}
    check("연인(A)의 방은 그대로 남는다", r.status_code == 200 and room.get("code") == room_code)
    check("나간 B 의 자리·이름·한마디는 지워진다",
          room.get("slots", {}).get("b") is False and room.get("names", {}).get("b") == ""
          and room.get("notes", {}).get("B", {}).get("text") == "", str(room.get("notes")))
    r = c.get("/api/memories?code=" + room_code, headers=H(tok_a))
    m2 = (r.get_json() or {}).get("memories", [{}])[0]
    check("B 가 올린 추억은 사진·내용 그대로 남는다", m2.get("id") == mid2)
    check("B 가 누른 하트만 정리된다(2 → 1)", m2.get("likeCount") == 1, str(m2.get("likeCount")))
    check("B 사진은 Storage 에 그대로 있다",
          "memories/%s/%s.jpg" % (room_code, mid2) in mr.storage)
    b_uid = "acct-%d" % [u for u in mr.tables["users"] if u["email"] == "hayeon@test.com"][0]["id"] if \
        [u for u in mr.tables["users"] if u["email"] == "hayeon@test.com"] else ""
    check("B 계정 행·토큰이 지워졌다",
          not [u for u in mr.tables["users"] if u["email"] == "hayeon@test.com"]
          and not [t for t in mr.tables["auth_tokens"] if t["token_hash"] == server.hash_token(tok_b)])

    # A 도 계정 삭제 → 방·추억·사진·일정·플랜까지 모두 정리
    r = c.delete("/api/auth/me", headers=H(tok_a))
    check("A 계정 삭제 200", r.status_code == 200)
    r = c.get("/api/memories?code=" + room_code, headers=H(tok_a))
    check("방이 지워지면 추억 목록 404", r.status_code == 404)
    check("방이 지워지면 Storage 사진도 삭제",
          not [k for k in mr.storage if k.startswith("memories/%s/" % room_code)], str(list(mr.storage))[:200])
    check("방·계정·토큰·일정·플랜·준비·추억·하트·댓글이 모두 비었다",
          not [x for x in mr.tables["rooms"] if x["code"] == room_code]
          and not [x for x in mr.tables["users"] if x["email"] in ("seonghun@test.com",)]
          and not [x for x in mr.tables["events"] if x["code"] == room_code]
          and not [x for x in mr.tables["plans"] if x["code"] == room_code]
          and not [x for x in mr.tables["prep"] if x["code"] == room_code]
          and not [x for x in mr.tables["memories"] if x["code"] == room_code])
    r = c.post("/api/auth/login", json={"email": "seonghun@test.com", "password": "HonS2026!"})
    check("삭제한 A 계정 로그인 불가", r.status_code == 401)

    # 혼자 쓰던 방도 계정 삭제로 정리
    r = c.post("/api/auth/signup", json={"email": "solo@test.com", "password": "SoloPw2026!"})
    tok_solo = (r.get_json() or {}).get("token") or ""
    r = c.post("/api/room/create", json={"names": {"a": "혼자", "b": "둘"}}, headers=H(tok_solo))
    solo = (r.get_json() or {}).get("code") or ""
    r = c.post("/api/memories", json={"code": solo, "date": "2026-12-21", "image": url_j}, headers=H(tok_solo))
    solo_mid = (r.get_json() or {}).get("id")
    r = c.post("/api/auth/me/delete", headers=H(tok_solo))
    check("POST /api/auth/me/delete → 삭제 · 혼자 방·사진 정리",
          r.status_code == 200 and c.get("/api/room?code=" + solo).status_code == 404
          and not [k for k in mr.storage if k.startswith("memories/%s/" % solo)]
          and not [m for m in mr.tables["memories"] if m["id"] == solo_mid])

    # ── 장애 처리 ──
    print("· Supabase 장애 시 JSON 503 · 복구")
    mr.fail = True
    r = c.get("/api/room?code=" + legacy)
    check("Supabase 다운 → API 503 JSON db_error",
          r.status_code == 503 and (r.get_json() or {}).get("ok") is False
          and (r.get_json() or {}).get("reason") == "db_error", "status=%s %s" % (r.status_code, r.get_data(as_text=True)[:120]))
    r = c.get("/healthz")
    d = r.get_json() or {}
    check("Supabase 다운 → /healthz 503 ok=false supabase_unreachable",
          r.status_code == 503 and d.get("ok") is False and d.get("reason") == "supabase_unreachable", str(d))
    mr.fail = False
    r = c.get("/healthz")
    check("복구되면 /healthz 200 ok=true", r.status_code == 200 and (r.get_json() or {}).get("ok") is True)

    # ── 설정 게이트 ──
    print("· 환경변수 게이트")
    url = os.environ.pop("SUPABASE_SERVICE_ROLE_KEY")
    check("키가 없으면 Supabase 모드가 아니다(로컬 SQLite 로 폴백)", server.supabase_enabled() is False)
    st = server.open_store()
    check("open_store() 가 SqliteStore", isinstance(st, server.SqliteStore))
    st.close()
    os.environ["SUPABASE_SERVICE_ROLE_KEY"] = url
    check("키를 다시 넣으면 Supabase 모드", server.supabase_enabled() is True)

    # ── 스키마 파일 ──
    print("· supabase_schema.sql")
    schema_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "supabase_schema.sql")
    sql_raw = open(schema_path, encoding="utf-8").read().lower()
    sql = re.sub(r"\s+", " ", sql_raw)
    missing = [t for t in MockSupabase.TABLES if ("create table if not exists public.%s" % t) not in sql]
    check("9개 표가 모두 CREATE TABLE IF NOT EXISTS 로 들어 있다", not missing, str(missing))
    check("모든 표에 RLS 를 켠다",
          all(("alter table public.%s enable row level security" % t) in sql for t in MockSupabase.TABLES))
    check("Storage 버킷 memories 를 비공개(false)·JPEG 전용·1.5MB 상한으로 만든다",
          "insert into storage.buckets" in sql and "'memories'" in sql
          and "false" in sql and "1572864" in sql and "image/jpeg" in sql)
    missing_cols = []
    for t in MockSupabase.TABLES:
        for col in MockSupabase.DEFAULTS[t]:
            if t == "rooms" and col in ("people",):
                continue
            if col not in sql:
                missing_cols.append("%s.%s" % (t, col))
    check("스키마에 코드가 쓰는 열 이름이 모두 있다", not missing_cols, str(missing_cols)[:200])
    check("방 코드 기본키 · 이메일 UNIQUE · 추억 하트 PK(memory_id, uid)",
          "code text primary key" in sql and "email text not null unique" in sql
          and "primary key (memory_id, uid)" in sql)
    check("SupabaseStore 가 쓰는 경로/버킷이 스키마와 같다", server.SUPABASE_BUCKET == "memories")


if __name__ == "__main__":
    sys.exit(main())
