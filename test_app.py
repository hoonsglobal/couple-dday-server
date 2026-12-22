"""우리 둘 커플 서버 — 배포 전 자체 점검.

실행:  python test_app.py
(파이썬이 있고 flask 가 설치돼 있으면 됩니다. pip install -r requirements.txt)

임시 폴더에 SQLite 파일을 만들어 테스트하므로 실제 데이터는 건드리지 않습니다.
"""
import base64
import json
import os
import re
import sys
import tempfile
import time

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="couple-test-"))

import app as server  # noqa: E402  (DATA_DIR 를 먼저 정해야 해서 아래에서 import)

FAILS = []


def check(name, cond, extra=""):
    if cond:
        print("  ✅", name)
    else:
        FAILS.append(name + (" — " + extra if extra else ""))
        print("  ❌", name, extra)


def main():
    c = server.app.test_client()
    print("· 기본 동작")

    r = c.get("/api/load")
    d = r.get_json() or {}
    check("GET /api/load → 200 ok", r.status_code == 200 and d.get("ok") is True, str(d))

    r = c.post("/api/room/create", json={
        "names": {"a": "성훈", "b": "하연"},
        "startDate": "2024-02-14",
    })
    d = r.get_json() or {}
    code = (d.get("room") or {}).get("code") or d.get("code") or ""
    check("POST /api/room/create → 방 생성(6자리 코드)",
          r.status_code == 200 and bool(re.fullmatch(r"\d{6}", str(code))), str(d)[:200])
    check("새 방에 결혼준비 기본 항목이 들어감",
          len(((d.get("room") or {}).get("prep") or [])) >= 10)

    r = c.get("/api/room?code=" + str(code))
    d = r.get_json() or {}
    room = d.get("room") or {}
    check("GET /api/room → 이름이 그대로",
          r.status_code == 200 and room.get("names", {}).get("a") == "성훈"
          and room.get("names", {}).get("b") == "하연")

    r = c.post("/api/room/event", json={"code": code, "action": "add",
                                        "title": "웨딩홀 투어", "date": "2026-12-24", "time": "14:00"})
    d = r.get_json() or {}
    check("POST /api/room/event 추가", r.status_code == 200 and d.get("id"))

    plan_id = ((d.get("room") or {}).get("plans") or [{}])[0].get("id")
    r = c.post("/api/room/prep", json={"code": code, "action": "add", "planId": plan_id,
                                       "title": "청첩장 시안 고르기", "category": "청첩장", "cost": 120000})
    d = r.get_json() or {}
    check("POST /api/room/prep 추가", r.status_code == 200 and d.get("id"), str(d)[:160])

    r = c.post("/api/room/note", json={"code": code, "slot": "A", "text": "오늘도 고마워", "mood": "🥰"})
    d = r.get_json() or {}
    check("POST /api/room/note 한마디 저장",
          r.status_code == 200 and (d.get("room") or {}).get("notes", {}).get("A", {}).get("text") == "오늘도 고마워")

    r = c.post("/api/room/join", json={"code": code, "slot": "B"})
    check("POST /api/room/join 코드로 들어가기", r.status_code == 200)

    r = c.post("/api/room/settings", json={"code": code, "weddingDate": "2027-04-18", "theme": "peach"})
    d = r.get_json() or {}
    check("POST /api/room/settings 결혼 예정일·테마",
          r.status_code == 200 and (d.get("room") or {}).get("weddingDate") == "2027-04-18")

    r = c.get("/api/room?code=000001")
    check("없는 코드는 404 로 조용히 실패", r.status_code == 404)

    print("· 공개 페이지")
    r = c.get("/")
    check("GET / → 상태 화면", r.status_code == 200 and "커플 서버" in r.get_data(as_text=True))

    r = c.get("/healthz")
    d = r.get_json() or {}
    check("GET /healthz → ok", r.status_code == 200 and d.get("ok") is True)

    r = c.get("/privacy-policy.html")
    body = r.get_data(as_text=True)
    check("GET /privacy-policy.html → 우리 둘 방침",
          r.status_code == 200 and "우리 둘 개인정보처리방침" in body, "status=%s" % r.status_code)
    check("방침 8항에 Supabase Inc. 처리 위탁 안내가 있다",
          "Supabase Inc." in body and "처리 위탁" in body)
    check("옛 표현 '개발자가 직접 운영하는 서버' 가 남아 있지 않다",
          "개발자가 직접 운영하는 서버" not in body)

    r = c.get("/privacy")
    check("GET /privacy 짧은 주소도 열림", r.status_code == 200)

    r = c.get("/app")
    check("GET /app → 앱 화면(브라우저 미리보기)",
          r.status_code == 200 and "<!DOCTYPE html" in r.get_data(as_text=True)[:200])

    print("· CORS (Capacitor 앱에서 부를 때)")
    r = c.options("/api/room/create", headers={
        "Origin": "https://localhost",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })
    h = r.headers
    check("OPTIONS 프리플라이트 → 204", r.status_code in (200, 204), "status=%s" % r.status_code)
    check("프리플라이트 Allow-Origin: *", h.get("Access-Control-Allow-Origin") == "*", str(h.get("Access-Control-Allow-Origin")))
    check("프리플라이트 Allow-Methods 에 POST", "POST" in (h.get("Access-Control-Allow-Methods") or ""), str(h.get("Access-Control-Allow-Methods")))
    check("프리플라이트 Allow-Headers 에 Content-Type",
          "content-type" in (h.get("Access-Control-Allow-Headers") or "").lower())

    for origin in ("https://localhost", "capacitor://localhost", "http://localhost"):
        r = c.get("/api/room?code=" + str(code), headers={"Origin": origin})
        check("GET /api/room (Origin %s) → Allow-Origin 붙음" % origin,
              r.status_code == 200 and r.headers.get("Access-Control-Allow-Origin") == "*")

    r = c.get("/api/room?code=000001", headers={"Origin": "https://localhost"})
    check("404 응답에도 Allow-Origin 붙음(앱이 오류를 읽을 수 있게)",
          r.headers.get("Access-Control-Allow-Origin") == "*")

    r = c.post("/api/room/create", json={"names": {"a": "테스트", "b": "테스트2"}},
               headers={"Origin": "https://localhost"})
    check("Origin 붙은 POST 도 정상", r.status_code == 200 and r.headers.get("Access-Control-Allow-Origin") == "*")

    print("· 저장 위치")
    check("DATA_DIR 아래에 SQLite 파일 생성", os.path.exists(server.db_path()), server.db_path())

    auth_tests(c)
    sliding_token_tests(c)
    memory_tests(c)

    print()
    if FAILS:
        print("실패 %d개:" % len(FAILS))
        for f in FAILS:
            print(" -", f)
        return 1
    print("모두 통과 ✅  (이 파일은 서버에 올리지 않아도 됩니다)")
    return 0


def auth_tests(c):
    """회원가입 · 로그인 · 방 연결 · 프리미엄 저장 · 계정 삭제."""
    def H(token=None, **extra):
        h = dict(extra)
        if token:
            h["Authorization"] = "Bearer " + token
        return h

    def signup(email, pw, nickname=None):
        body = {"email": email, "password": pw}
        if nickname is not None:
            body["nickname"] = nickname
        r = c.post("/api/auth/signup", json=body)
        return r.status_code, r.get_json() or {}

    def login(email, pw):
        r = c.post("/api/auth/login", json={"email": email, "password": pw})
        return r.status_code, r.get_json() or {}

    print("· 회원가입 · 로그인")
    r = c.post("/api/auth/signup", json={"email": "not-an-email", "password": "abc12345"})
    check("잘못된 이메일은 400", r.status_code == 400 and (r.get_json() or {}).get("reason") == "invalid_email")
    st, d = signup("short@test.com", "abc12")
    check("짧은 비밀번호는 400", st == 400 and d.get("reason") == "weak_password", str(d))
    st, d = signup("nodigit@test.com", "abcdefgh")
    check("숫자 없는 비밀번호는 400", st == 400 and d.get("reason") == "weak_password", str(d))

    st, d = signup("Seonghun@Test.com", "HonS2026!", "성훈")
    tok_a = d.get("token") or ""
    check("회원가입 → 200 · 토큰 발급", st == 200 and bool(tok_a), str(d)[:160])
    user_a = d.get("user") or {}
    check("이메일은 소문자로 저장 · 닉네임 그대로",
          user_a.get("email") == "seonghun@test.com" and user_a.get("nickname") == "성훈", str(user_a))
    check("새 계정은 방 없음 · 프리미엄 아님",
          user_a.get("roomCode") == "" and user_a.get("premium") is False)
    check("응답에 비밀번호 해시가 없다", "pw_hash" not in json.dumps(d) and "password" not in json.dumps(d))

    st, d = signup("seonghun@test.com", "Another2026!")
    check("같은 이메일 재가입은 409", st == 409 and d.get("reason") == "email_exists", str(d)[:120])

    st, d = signup("nonick@test.com", "Passw0rd1")
    check("닉네임을 비우면 이메일 앞부분으로",
          st == 200 and (d.get("user") or {}).get("nickname") == "nonick", str(d.get("user")))

    st, d = login("seonghun@test.com", "WrongPass1")
    check("틀린 비밀번호는 401", st == 401 and d.get("reason") == "bad_credentials")
    st, d = login("nobody@test.com", "HonS2026!")
    check("없는 이메일도 같은 401", st == 401 and d.get("reason") == "bad_credentials")
    st, d = login("SEONGHUN@test.com", "HonS2026!")
    tok_a2 = d.get("token") or ""
    check("로그인 → 새 토큰 (대소문자 무시)", st == 200 and bool(tok_a2) and tok_a2 != tok_a)

    r = c.get("/api/auth/me", headers=H(tok_a))
    d = r.get_json() or {}
    check("첫 토큰도 유효 (여러 기기 동시 로그인)", r.status_code == 200 and (d.get("user") or {}).get("email") == "seonghun@test.com")
    r = c.get("/api/auth/me")
    check("토큰 없이 /api/auth/me → 401", r.status_code == 401 and (r.get_json() or {}).get("reason") == "unauthorized")
    r = c.get("/api/auth/me", headers=H("wrong-token"))
    check("가짜 토큰은 401", r.status_code == 401)

    print("· 심사용 테스트 계정")
    st, d = login(server.REVIEW_EMAIL, server.REVIEW_PASSWORD)
    check("심사용 테스트 계정으로 바로 로그인된다",
          st == 200 and bool(d.get("token")) and (d.get("user") or {}).get("nickname") == server.REVIEW_NICKNAME,
          str(d)[:120])

    print("· 로그인 계정과 커플 방 연결")
    r = c.post("/api/room/create", json={"names": {"a": "성훈", "b": "하연"},
                                          "startDate": "2021-03-11", "weddingDate": "2027-04-24"}, headers=H(tok_a))
    d = r.get_json() or {}
    code = d.get("code") or ""
    room = d.get("room") or {}
    check("로그인한 채 방 만들기 → 내 자리 A · 방 코드가 계정에 저장",
          r.status_code == 200 and room.get("me") == "A"
          and (d.get("user") or {}).get("roomCode") == code and (d.get("user") or {}).get("slot") == "A",
          str(d.get("user")))
    check("새 방은 프리미엄 아님", room.get("premium") is False)

    # 다른 기기에서 로그인 → 계정에 적힌 방이 그대로 복원된다
    st, d = login("seonghun@test.com", "HonS2026!")
    tok_other_device = d.get("token")
    check("다른 기기 로그인 → 계정에 방 코드가 들어 있다",
          st == 200 and (d.get("user") or {}).get("roomCode") == code, str(d.get("user")))
    r = c.get("/api/room?code=" + code, headers=H(tok_other_device))
    d = r.get_json() or {}
    check("다른 기기에서도 내 자리가 A 로 복원", r.status_code == 200 and (d.get("room") or {}).get("me") == "A")

    # 연인 가입 → 6자리 코드로 기존 방에 B 로 연결
    st, d = signup("hayeon@test.com", "HayE2026!", "하연")
    tok_b = d.get("token") or ""
    r = c.post("/api/room/join", json={"code": code, "slot": "B"}, headers=H(tok_b))
    d = r.get_json() or {}
    check("초대 코드로 기존 방에 B 로 연결",
          r.status_code == 200 and (d.get("room") or {}).get("me") == "B"
          and (d.get("user") or {}).get("roomCode") == code and (d.get("user") or {}).get("slot") == "B",
          str(d.get("user")))
    r = c.get("/api/room?code=" + code, headers=H(tok_a))
    check("합류 전에 있던 A 의 방 상태 그대로 (코드·이름)",
          (r.get_json() or {})["room"]["names"] == {"a": "성훈", "b": "하연"})

    # 세 번째 계정 — 방이 꽉 차 있으면 자리를 받지 못하고 계정에도 연결되지 않는다
    st, d = signup("third@test.com", "Third2026!")
    tok_c = d.get("token") or ""
    r = c.post("/api/room/join", json={"code": code, "slot": "A"}, headers=H(tok_c))
    d = r.get_json() or {}
    check("꽉 찬 방에 다른 계정이 A 로 들어가려 하면 자리 없음",
          r.status_code == 200 and (d.get("room") or {}).get("me") is None, str(d.get("room", {}).get("me")))
    r = c.get("/api/auth/me", headers=H(tok_c))
    check("자리를 받지 못하면 계정에 방이 저장되지 않는다", (r.get_json() or {}).get("user", {}).get("roomCode") == "")
    r = c.post("/api/room/slot", json={"code": code, "slot": "B"}, headers=H(tok_c))
    check("남의 자리로 슬롯 변경은 409", r.status_code == 409 and (r.get_json() or {}).get("reason") == "taken")

    print("· 프리미엄(광고 제거) 계정 · 방 공유")
    r = c.post("/api/premium", json={"sku": "ad_remove", "action": "purchase"}, headers=H(tok_a))
    d = r.get_json() or {}
    check("결제 완료 → 계정에 프리미엄 저장",
          r.status_code == 200 and (d.get("user") or {}).get("premium") is True
          and (d.get("room") or {}).get("premium") is True, str(d)[:160])
    r = c.get("/api/room?code=" + code, headers=H(tok_b))
    check("같은 방의 연인에게도 프리미엄이 적용된다", (r.get_json() or {}).get("room", {}).get("premium") is True)

    # 재설치/기기 변경 = 새 토큰으로 로그인해도 프리미엄이 남아 있다
    st, d = login("seonghun@test.com", "HonS2026!")
    tok_a3 = d.get("token") or ""
    check("다시 로그인해도 계정 프리미엄 그대로", (d.get("user") or {}).get("premium") is True)
    r = c.get("/api/room?code=" + code, headers=H(tok_a3))
    check("다시 로그인한 기기에도 방 프리미엄 그대로", (r.get_json() or {}).get("room", {}).get("premium") is True)
    r = c.post("/api/premium", json={"sku": "ad_remove", "action": "restore"}, headers=H(tok_a3))
    check("구매 복원 요청도 200 (이미 프리미엄)", r.status_code == 200 and (r.get_json() or {}).get("premium") is True)
    r = c.post("/api/premium", json={"sku": "other_sku", "action": "purchase"}, headers=H(tok_a))
    check("모르는 상품은 404", r.status_code == 404)
    r = c.post("/api/premium", json={"sku": "ad_remove"})
    check("로그인 없이 프리미엄 저장은 401", r.status_code == 401)
    check("프리미엄 계정인 C 는 아직 아님",
          (c.get("/api/auth/me", headers=H(tok_c)).get_json() or {}).get("user", {}).get("premium") is False)

    print("· 예전 방(기기 식별자로 잡힌 자리) 이어가기")
    # 예전 앱은 X-User(기기 uuid)로 방을 만들었다. 그런 방을 로그인 계정이 이어받는지 본다.
    r = c.post("/api/room/create", json={"names": {"a": "성훈", "b": "하연"}}, headers={"X-User": "legacy-device-0001"})
    legacy = (r.get_json() or {}).get("code") or ""
    check("예전 방식(X-User) 방 만들기 그대로 동작", r.status_code == 200 and len(legacy) == 6, legacy)
    st, d = signup("legacy-owner@test.com", "LegAcy2026!", "주인")
    tok_owner = d.get("token") or ""
    r = c.post("/api/room/join", json={"code": legacy, "slot": "A"}, headers=H(tok_owner))
    d = r.get_json() or {}
    check("로그인 계정이 예전 기기 자리(A)를 넘겨받는다",
          r.status_code == 200 and (d.get("room") or {}).get("me") == "A", str(d.get("room", {}).get("me")))
    r = c.get("/api/room?code=" + legacy, headers={"X-User": "legacy-device-0001"})
    check("자리를 넘겨준 예전 기기는 이제 보기만(me 없음)", (r.get_json() or {}).get("room", {}).get("me") is None)
    st, d = signup("legacy-partner@test.com", "PartNer2026!", "연인")
    tok_partner = d.get("token") or ""
    r = c.post("/api/room/join", json={"code": legacy, "slot": "B"}, headers=H(tok_partner))
    check("연인은 빈 자리(B)로 들어간다", (r.get_json() or {}).get("room", {}).get("me") == "B")
    r = c.post("/api/room/join", json={"code": legacy, "slot": "A"}, headers=H(tok_c))
    check("이미 계정이 들어간 자리는 다른 계정이 넘겨받지 못한다",
          (r.get_json() or {}).get("room", {}).get("me") is None)

    print("· 계정 삭제(회원탈퇴)")
    # 1) 연인이 남아 있는 방 — 내 자리·이름·한마디만 지우고 방은 남긴다
    r = c.post("/api/room/note", json={"code": code, "slot": "A", "text": "성훈의 한마디"}, headers=H(tok_a))
    check("삭제 전 한마디 저장", r.status_code == 200)
    r = c.delete("/api/auth/me", headers=H(tok_a))
    check("DELETE /api/auth/me → 200 deleted", r.status_code == 200 and (r.get_json() or {}).get("deleted") is True)
    st, d = login("seonghun@test.com", "HonS2026!")
    check("삭제한 계정은 로그인 안 됨", st == 401)
    r = c.get("/api/auth/me", headers=H(tok_a))
    check("삭제한 계정의 토큰은 모두 무효", r.status_code == 401)
    r = c.get("/api/auth/me", headers=H(tok_other_device))
    check("다른 기기의 토큰도 무효", r.status_code == 401)
    r = c.get("/api/room?code=" + code, headers=H(tok_b))
    d = r.get_json() or {}
    room = d.get("room") or {}
    check("연인의 방은 그대로 남는다", r.status_code == 200 and room.get("code") == code)
    check("나간 사람의 자리·이름·한마디는 지워진다",
          room.get("slots", {}).get("a") is False and room.get("names", {}).get("a") == ""
          and room.get("notes", {}).get("A", {}).get("text") == "", str(room.get("slots")))
    check("연인은 B 자리 그대로", room.get("me") == "B")
    check("프리미엄 계정이 나가면 방 프리미엄도 꺼진다", room.get("premium") is False)

    # 2) 혼자 쓰던 방 — 계정을 지우면 방 데이터도 함께 사라진다
    st, d = signup("solo@test.com", "SoloPw2026!")
    tok_solo = d.get("token") or ""
    r = c.post("/api/room/create", json={"names": {"a": "혼자", "b": "둘"}}, headers=H(tok_solo))
    solo = (r.get_json() or {}).get("code") or ""
    c.post("/api/room/event", json={"code": solo, "action": "add", "title": "지워질 일정", "date": "2026-12-25"}, headers=H(tok_solo))
    r = c.post("/api/auth/me/delete", headers=H(tok_solo))
    check("POST /api/auth/me/delete 도 같은 삭제", r.status_code == 200 and (r.get_json() or {}).get("deleted") is True)
    r = c.get("/api/room?code=" + solo)
    check("혼자 쓰던 방은 데이터까지 삭제", r.status_code == 404)
    st, d = login("solo@test.com", "SoloPw2026!")
    check("삭제한 혼자 계정 로그인 불가", st == 401)

    print("· 로그아웃 · CORS 확장")
    st, d = signup("bye@test.com", "ByeBye2026!")
    tok_bye = d.get("token") or ""
    r = c.post("/api/auth/logout", headers=H(tok_bye))
    check("로그아웃 200", r.status_code == 200 and (r.get_json() or {}).get("ok") is True)
    r = c.get("/api/auth/me", headers=H(tok_bye))
    check("로그아웃한 토큰은 401", r.status_code == 401)
    st, d = login("bye@test.com", "ByeBye2026!")
    check("로그아웃 뒤 다시 로그인은 된다", st == 200 and bool(d.get("token")))
    r = c.options("/api/auth/me", headers={
        "Origin": "https://localhost",
        "Access-Control-Request-Method": "DELETE",
        "Access-Control-Request-Headers": "authorization, content-type",
    })
    check("프리플라이트에 Authorization · DELETE 허용",
          r.status_code in (200, 204)
          and "authorization" in (r.headers.get("Access-Control-Allow-Headers") or "").lower()
          and "DELETE" in (r.headers.get("Access-Control-Allow-Methods") or ""))


def sliding_token_tests(c):
    """토큰 슬라이딩 만료 — 임박 연장 · 넉넉하면 무쓰기 · 만료 401 유지 · 실패해도 통과."""
    def H(token):
        return {"Authorization": "Bearer " + token}

    print("· 토큰 슬라이딩 만료 (SQLite)")
    r = c.post("/api/auth/signup", json={"email": "slide@test.com", "password": "SlidePw2026!"})
    tok = (r.get_json() or {}).get("token") or ""
    check("슬라이딩 확인용 가입 → 200 · 토큰", r.status_code == 200 and bool(tok))
    th = server.hash_token(tok)

    def expires():
        conn = server.db()
        try:
            return int(conn.execute(
                "SELECT expires_at FROM auth_tokens WHERE token_hash=?", (th,)).fetchone()[0])
        finally:
            conn.close()

    def set_expires(val):
        conn = server.db()
        try:
            conn.execute("UPDATE auth_tokens SET expires_at=? WHERE token_hash=?", (int(val), th))
        finally:
            conn.close()

    exp0 = expires()
    check("가입 직후 만료는 약 180일 뒤",
          abs(exp0 - (int(time.time()) + server.TOKEN_DAYS * 86400)) < 120,
          "남은 일수=%.1f" % ((exp0 - time.time()) / 86400.0))

    calls = []
    orig_extend = server.SqliteStore.token_extend

    def spy(self, token_hash, new_expires_at):
        calls.append((token_hash, new_expires_at))
        return orig_extend(self, token_hash, new_expires_at)

    server.SqliteStore.token_extend = spy
    try:
        # 1) 넉넉히 남은 토큰 — 인증을 통과해도 아무것도 쓰지 않는다
        r = c.get("/api/auth/me", headers=H(tok))
        check("넉넉히 남은 토큰으로 /api/auth/me → 200", r.status_code == 200)
        r = c.get("/api/room?code=000000", headers=H(tok))
        check("넉넉히 남은 토큰으로 일반 API 통과 (없는 방 → 404)", r.status_code == 404)
        check("충분한 토큰은 만료 연장(쓰기)을 하지 않는다", len(calls) == 0, str(calls))
        check("충분한 토큰의 만료 시각은 그대로", expires() == exp0)

        # 2) 임박한 토큰(10일 남음) — 다음 인증에서 지금부터 180일로 연장
        set_expires(int(time.time()) + 10 * 86400)
        before = int(time.time())
        r = c.get("/api/auth/me", headers=H(tok))
        after = int(time.time())
        new_exp = expires()
        check("임박한 토큰도 /api/auth/me → 200 (요청은 그대로 통과)", r.status_code == 200)
        check("임박한 토큰은 자동으로 한 번 연장된다", len(calls) == 1, str(calls))
        check("새 만료 시각은 지금부터 +180일",
              before + server.TOKEN_DAYS * 86400 <= new_exp <= after + server.TOKEN_DAYS * 86400,
              "남은 일수=%.1f" % ((new_exp - time.time()) / 86400.0))

        # 3) 연장 직후에는 다시 쓰지 않는다
        r = c.get("/api/auth/me", headers=H(tok))
        check("연장 직후 다시 요청해도 추가 연장 없음", r.status_code == 200 and len(calls) == 1, str(len(calls)))

        # 4) 일반 인증 API 통과 시에도 슬라이딩 연장 (149일 남음)
        r = c.post("/api/room/create", json={"names": {"a": "슬", "b": "라이드"}}, headers=H(tok))
        slide_code = (r.get_json() or {}).get("code") or ""
        check("슬라이딩 확인용 방 생성 → 6자리 코드", r.status_code == 200 and len(slide_code) == 6)
        set_expires(int(time.time()) + 149 * 86400)
        n_before = len(calls)
        r = c.get("/api/room?code=" + slide_code, headers=H(tok))
        check("일반 인증 API 통과 시에도 슬라이딩 연장",
              r.status_code == 200 and len(calls) == n_before + 1, str(len(calls)))

        # 5) 만료된 토큰 — 401 유지, 연장하지 않는다
        expired_at = int(time.time()) - 10
        set_expires(expired_at)
        n_before = len(calls)
        r = c.get("/api/auth/me", headers=H(tok))
        check("만료된 토큰은 401 · 연장하지 않음",
              r.status_code == 401 and len(calls) == n_before and expires() == expired_at,
              "status=%s calls=%s" % (r.status_code, len(calls)))

        # 6) 연장이 실패해도 로그인/요청 자체는 깨지지 않는다
        set_expires(int(time.time()) + 5 * 86400)
        keep_exp = expires()

        def boom(self, token_hash, new_expires_at):
            raise RuntimeError("db busy")

        server.SqliteStore.token_extend = boom
        r = c.get("/api/auth/me", headers=H(tok))
        check("연장이 실패해도 /api/auth/me 는 200",
              r.status_code == 200 and (r.get_json() or {}).get("ok") is True,
              "status=%s" % r.status_code)
        check("연장 실패 시 만료 시각은 그대로", expires() == keep_exp)
    finally:
        server.SqliteStore.token_extend = orig_extend

    c.delete("/api/auth/me", headers=H(tok))


def jpeg_data_url(n=240):
    """서버가 JPEG 로 알아보는 최소 바이트(매직 넘버 + 길이 + 끝 표시)."""
    raw = b"\xff\xd8\xff\xe0" + b"\x00" * max(0, n - 6) + b"\xff\xd9"
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii"), raw


def memory_tests(c):
    """추억 타임라인 — 올리기 · 목록 · 사진 · 하트 · 댓글 · 삭제 · 정리."""
    def H(token):
        return {"Authorization": "Bearer " + token}

    def signup(email, nick=None):
        body = {"email": email, "password": "MemPw2026!"}
        if nick:
            body["nickname"] = nick
        r = c.post("/api/auth/signup", json=body)
        d = r.get_json() or {}
        return d.get("token") or ""

    print("· 추억 타임라인 (사진첩)")
    tok_a = signup("mem-a@test.com", "성훈")
    tok_b = signup("mem-b@test.com", "하연")
    tok_c = signup("mem-c@test.com", "남")

    r = c.post("/api/room/create", json={"names": {"a": "성훈", "b": "하연"}}, headers=H(tok_a))
    code = (r.get_json() or {}).get("code") or ""
    c.post("/api/room/join", json={"code": code, "slot": "B"}, headers=H(tok_b))

    url_j, raw_j = jpeg_data_url()

    r = c.get("/api/memories?code=" + code, headers=H(tok_a))
    d = r.get_json() or {}
    check("GET /api/memories 빈 방 → 200 · 빈 목록",
          r.status_code == 200 and d.get("ok") is True and d.get("memories") == [], str(d)[:160])
    r = c.get("/api/memories?code=123")
    check("GET /api/memories 잘못된 코드 → 400", r.status_code == 400)
    r = c.get("/api/memories?code=000001")
    check("GET /api/memories 없는 방 → 404", r.status_code == 404)

    # 권한 · 입력 검증
    payload = {"code": code, "date": "2026-12-20", "title": "첫 벚꽃", "place": "석촌호수", "image": url_j}
    r = c.post("/api/memories", json=payload)
    check("로그인 없이 올리기 → 403 no_user",
          r.status_code == 403 and (r.get_json() or {}).get("reason") == "no_user")
    r = c.post("/api/memories", json=payload, headers=H(tok_c))
    check("방 멤버가 아니면 올리기 → 403 not_member",
          r.status_code == 403 and (r.get_json() or {}).get("reason") == "not_member")

    bad_body = dict(payload, date="2026-13-40")
    r = c.post("/api/memories", json=bad_body, headers=H(tok_a))
    check("이상한 날짜 → 400", r.status_code == 400)
    r = c.post("/api/memories", json=dict(payload, image=""), headers=H(tok_a))
    check("사진 없이 올리기 → 400 no_image",
          r.status_code == 400 and (r.get_json() or {}).get("reason") == "no_image")
    r = c.post("/api/memories", json=dict(payload, image="data:image/png;base64,iVBORw0KGgo="), headers=H(tok_a))
    check("JPEG 가 아닌 사진 → 400 invalid_image",
          r.status_code == 400 and (r.get_json() or {}).get("reason") == "invalid_image")
    r = c.post("/api/memories", json=dict(payload, image="data:image/jpeg;base64,AAAA"), headers=H(tok_a))
    check("JPEG 가 아닌 바이트 → 400 invalid_image", r.status_code == 400)
    r = c.post("/api/memories", json=dict(payload, title="가" * 61), headers=H(tok_a))
    check("제목 60자 넘으면 → 400", r.status_code == 400)
    r = c.post("/api/memories", json=dict(payload, place="가" * 41), headers=H(tok_a))
    check("장소 40자 넘으면 → 400", r.status_code == 400)
    big_url, _ = jpeg_data_url(server.MAX_MEMORY_IMAGE_BYTES + 64)
    r = c.post("/api/memories", json=dict(payload, image=big_url), headers=H(tok_a))
    check("사진 용량 상한 초과 → 413 too_large",
          r.status_code == 413 and (r.get_json() or {}).get("reason") == "too_large",
          "status=%s" % r.status_code)
    huge_url = "data:image/jpeg;base64," + "A" * (server.MEMORY_MAX_BODY + 1000)
    r = c.post("/api/memories", json=dict(payload, image=huge_url), headers=H(tok_a))
    check("본문 상한(6MB)을 넘는 요청도 JSON 413 으로 답한다",
          r.status_code == 413 and (r.get_json() or {}).get("reason") == "too_large",
          "status=%s" % r.status_code)

    # 올리기
    r = c.post("/api/memories", json=payload, headers=H(tok_a))
    d = r.get_json() or {}
    mid1 = d.get("id")
    mem = d.get("memory") or {}
    check("POST /api/memories → 200 · id 발급", r.status_code == 200 and d.get("ok") is True and bool(mid1), str(d)[:160])
    check("작성자 A · 이름 성훈", mem.get("author") == "A" and mem.get("authorName") == "성훈", str(mem))
    check("날짜·제목·장소 저장", mem.get("date") == "2026-12-20" and mem.get("title") == "첫 벚꽃"
          and mem.get("place") == "석촌호수")
    img_url = mem.get("imageUrl") or ""
    check("imageUrl 은 api/memories/<id>/image?k=열쇠",
          img_url.startswith("api/memories/%s/image?k=" % mid1) and len(img_url.split("?k=")[-1]) >= 10,
          str(img_url))
    check("목록 응답에는 사진 바이트가 없다", "base64" not in json.dumps(mem) and "bytes" not in json.dumps(mem))
    check("새 글은 mine=true (올린 사람)", mem.get("mine") is True)

    # 사진 원본 — 열쇠가 맞을 때만
    r = c.get("/" + img_url)
    check("GET /api/memories/<id>/image?k=열쇠 → image/jpeg · 바이트 그대로",
          r.status_code == 200 and r.mimetype == "image/jpeg" and r.get_data() == raw_j)
    r = c.get("/api/memories/%s/image" % mid1)
    check("열쇠 없이 사진 요청 → 404 (번호만으로 훑기 막음)", r.status_code == 404)
    r = c.get("/api/memories/%s/image?k=wrong-key" % mid1)
    check("틀린 열쇠로 사진 요청 → 404", r.status_code == 404)
    r = c.get("/api/memories/999999/image")
    check("없는 사진 → 404", r.status_code == 404)

    # 두 번째 추억 (상대 B · 더 이른 날) — 날짜 내림차순 확인
    r = c.post("/api/memories", json={"code": code, "date": "2026-11-03", "title": "가을 산책",
                                        "place": "", "image": url_j}, headers=H(tok_b))
    d = r.get_json() or {}
    mid2 = d.get("id")
    check("상대 B 도 올린다 · 작성자 B",
          r.status_code == 200 and (d.get("memory") or {}).get("author") == "B"
          and (d.get("memory") or {}).get("authorName") == "하연", str(d.get("memory")))
    r = c.get("/api/memories?code=" + code, headers=H(tok_a))
    d = r.get_json() or {}
    ids = [m.get("id") for m in (d.get("memories") or [])]
    check("목록은 날짜 최신순 [12/20, 11/03]", ids == [mid1, mid2], str(ids))
    m2 = [m for m in d["memories"] if m["id"] == mid2][0]
    check("A 화면의 B 글은 mine=false", m2.get("mine") is False)

    # 하트 토글
    r = c.post("/api/memories/%s/like" % mid1, json={}, headers=H(tok_b))
    d = r.get_json() or {}
    check("B 가 하트 → liked true · 1개", r.status_code == 200 and d.get("liked") is True and d.get("likeCount") == 1, str(d))
    r = c.get("/api/memories?code=" + code, headers=H(tok_b))
    m1 = [m for m in (r.get_json() or {}).get("memories", []) if m["id"] == mid1][0]
    check("B 화면에서 하트가 켜져 있다", m1.get("liked") is True and m1.get("likeCount") == 1)
    r = c.get("/api/memories?code=" + code, headers=H(tok_a))
    m1 = [m for m in (r.get_json() or {}).get("memories", []) if m["id"] == mid1][0]
    check("A 화면에서는 내가 안 눌러서 liked=false · 1개", m1.get("liked") is False and m1.get("likeCount") == 1)
    r = c.post("/api/memories/%s/like" % mid1, json={}, headers=H(tok_b))
    check("한 번 더 누르면 하트 취소", (r.get_json() or {}).get("liked") is False and (r.get_json() or {}).get("likeCount") == 0)
    r = c.post("/api/memories/%s/like" % mid1, json={}, headers=H(tok_a))
    check("A 가 누르면 다시 1개", (r.get_json() or {}).get("likeCount") == 1)
    d = c.post("/api/memories/%s/like" % mid1, json={}, headers=H(tok_a)).get_json() or {}
    check("A 가 다시 눌러 원상 복구", d.get("likeCount") == 0)
    r = c.post("/api/memories/%s/like" % mid1, json={})
    check("로그인 없이 하트 → 403", r.status_code == 403)
    r = c.post("/api/memories/%s/like" % mid1, json={}, headers=H(tok_c))
    check("방 멤버가 아닌 사람 하트 → 403", r.status_code == 403)
    r = c.post("/api/memories/999999/like", json={}, headers=H(tok_a))
    check("없는 추억 하트 → 404", r.status_code == 404)

    # 댓글
    r = c.post("/api/memories/%s/comments" % mid1, json={"text": "너무 예뻐"}, headers=H(tok_b))
    d = r.get_json() or {}
    cs = d.get("comments") or []
    check("B 댓글 → 200 · 1개 · 이름 하연",
          r.status_code == 200 and d.get("commentCount") == 1 and len(cs) == 1
          and cs[0].get("authorName") == "하연" and cs[0].get("text") == "너무 예뻐", str(d)[:200])
    r = c.post("/api/memories/%s/comments" % mid1, json={"text": "고마워"}, headers=H(tok_a))
    d = r.get_json() or {}
    check("A 댓글 → 2개", r.status_code == 200 and d.get("commentCount") == 2
          and [(x.get("authorName"), x.get("text")) for x in d.get("comments", [])] == [("하연", "너무 예뻐"), ("성훈", "고마워")])
    r = c.post("/api/memories/%s/comments" % mid1, json={"text": "   "}, headers=H(tok_a))
    check("빈 댓글 → 400", r.status_code == 400)
    r = c.post("/api/memories/%s/comments" % mid1, json={"text": "가" * 201}, headers=H(tok_a))
    check("댓글 200자 넘으면 → 400", r.status_code == 400)
    r = c.post("/api/memories/%s/comments" % mid1, json={"text": "해킹"}, headers=H(tok_c))
    check("방 멤버가 아닌 사람 댓글 → 403", r.status_code == 403)
    r = c.get("/api/memories?code=" + code, headers=H(tok_a))
    m1 = [m for m in (r.get_json() or {}).get("memories", []) if m["id"] == mid1][0]
    check("목록에 댓글 2개 · commentCount 2", len(m1.get("comments") or []) == 2 and m1.get("commentCount") == 2)

    # 방 분리 · 남의 방 추억
    tok_x = signup("mem-x@test.com", "타인")
    rx = c.post("/api/room/create", json={"names": {"a": "타", "b": "인"}}, headers=H(tok_x))
    other = (rx.get_json() or {}).get("code") or ""
    r = c.post("/api/memories", json={"code": other, "date": "2026-12-01", "title": "남의 방", "image": url_j}, headers=H(tok_x))
    other_mid = (r.get_json() or {}).get("id")
    r = c.get("/api/memories?code=" + other, headers=H(tok_x))
    check("다른 방 목록에는 그 방 추억만", [m["id"] for m in (r.get_json() or {}).get("memories", [])] == [other_mid])
    r = c.delete("/api/memories/%s" % other_mid, headers=H(tok_a))
    check("남의 방 추억 삭제 → 403 not_member",
          r.status_code == 403 and (r.get_json() or {}).get("reason") == "not_member")
    r = c.delete("/api/memories/%s" % mid1, headers=H(tok_c))
    check("방 멤버가 아닌 사람 삭제 → 403", r.status_code == 403)

    # 삭제 — 방 멤버(상대 B)도 지울 수 있다
    r = c.delete("/api/memories/%s" % mid1, headers=H(tok_b))
    check("방 멤버 B 가 A 의 추억 삭제 → 200 deleted",
          r.status_code == 200 and (r.get_json() or {}).get("deleted") is True)
    r = c.get("/api/memories/%s/image" % mid1)
    check("삭제한 사진은 404", r.status_code == 404)
    r = c.delete("/api/memories/%s" % mid1, headers=H(tok_b))
    check("이미 지운 추억 다시 삭제 → 404", r.status_code == 404)
    r = c.get("/api/memories?code=" + code, headers=H(tok_a))
    check("삭제 후 목록에 남은 건 하나", [m["id"] for m in (r.get_json() or {}).get("memories", [])] == [mid2])

    # 개수 상한
    old_max = server.MAX_MEMORIES
    try:
        server.MAX_MEMORIES = 1
        r = c.post("/api/memories", json={"code": code, "date": "2026-12-21", "image": url_j}, headers=H(tok_a))
        check("방당 추억 상한을 넘으면 → 409 full",
              r.status_code == 409 and (r.get_json() or {}).get("reason") == "full", "status=%s" % r.status_code)
    finally:
        server.MAX_MEMORIES = old_max

    # 계정 삭제 — 연인이 남아 있으면 방과 추억은 남고, 내 하트만 지워진다
    c.post("/api/memories/%s/like" % mid2, json={}, headers=H(tok_a))
    c.post("/api/memories/%s/like" % mid2, json={}, headers=H(tok_b))
    r = c.delete("/api/auth/me", headers=H(tok_b))
    check("B 계정 삭제 200", r.status_code == 200)
    r = c.get("/api/memories?code=" + code, headers=H(tok_a))
    d = r.get_json() or {}
    m2 = (d.get("memories") or [{}])[0]
    check("B 가 남긴 추억은 방에 그대로 남는다", m2.get("id") == mid2)
    check("B 가 누른 하트는 정리된다", m2.get("likeCount") == 1, str(m2.get("likeCount")))

    # 혼자 남은 A 가 계정을 지우면 방·추억·사진까지 정리된다
    r = c.delete("/api/auth/me", headers=H(tok_a))
    check("A 계정 삭제 200", r.status_code == 200)
    r = c.get("/api/memories/%s/image" % mid2)
    check("방이 지워지면 사진도 404", r.status_code == 404)
    r = c.get("/api/memories?code=" + code, headers=H(tok_a))
    check("방이 지워지면 목록도 404", r.status_code == 404)
    check("SQLite 에 고아 사진·하트·댓글이 없다",
          server_mem_rows(mid2) == (0, 0, 0, 0))



def server_mem_rows(mid):
    """그 추억 id 에 남은 (memories, images, likes, comments) 행 수."""
    conn = server.db()
    try:
        return tuple(
            conn.execute("SELECT COUNT(*) FROM %s WHERE %s=?" % (t, col), (mid,)).fetchone()[0]
            for t, col in (("memories", "id"), ("memory_images", "memory_id"),
                           ("memory_likes", "memory_id"), ("memory_comments", "memory_id"))
        )
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
