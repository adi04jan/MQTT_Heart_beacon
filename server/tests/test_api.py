"""API via TestClient: login, claim rules, settings -> signed config, events, firmware files."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from hb_server import api, auth, models, signing
from hb_server.db import Db

A, B = "HB-AAAAAA", "HB-BBBBBB"
NOW = 1_700_000_000


@pytest.fixture
def e(tmp_path):
    pubs, reloads, now = [], [], [NOW]
    ctx = api.Ctx(Db(str(tmp_path / "hb.db")), ec.generate_private_key(ec.SECP256R1()), ["203.0.113.10"],
                  passwd=str(tmp_path / "passwd"), router_hash=auth.mosq_hash("router-pass"),
                  fw_dir=str(tmp_path), publish=pubs.extend, reload=lambda: reloads.append(1), clock=lambda: now[0])
    pw = {u: api.add_user(ctx, u, u.title()) for u in ("alice", "bob")}
    api.register(ctx, A, assign="alice")
    api.register(ctx, B, assign="bob")
    return SimpleNamespace(ctx=ctx, c=TestClient(api.create_app(ctx)), pw=pw, pubs=pubs, reloads=reloads, now=now,
                           passwd=tmp_path / "passwd")


def login(e, uid):
    r = e.c.post("/api/v1/login", json={"user": uid, "pass": e.pw[uid]})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


def passwd(e):
    return dict(ln.split(":", 1) for ln in e.passwd.read_text().splitlines())


def test_login_returns_mqtt_credentials_in_the_broker_file(e):
    r = e.c.post("/api/v1/login", json={"user": "alice", "pass": e.pw["alice"]}).json()
    assert r["uid"] == "alice" and r["mqtt"]["user"] == "alice" and r["mqtt"]["port"] == 8883
    assert auth.mosq_check(r["mqtt"]["pass"], passwd(e)["alice"])
    assert auth.mosq_check("router-pass", passwd(e)["router"])
    assert e.c.post("/api/v1/login", json={"user": "alice", "pass": "nope"}).status_code == 401
    assert e.c.post("/api/v1/login", json={"user": "zed", "pass": "nope"}).status_code == 401
    e.ctx.db.x("UPDATE user SET disabled = 1 WHERE uid = 'alice'")
    assert e.c.post("/api/v1/login", json={"user": "alice", "pass": e.pw["alice"]}).status_code == 401


def test_login_sweeps_expired_sessions_and_keeps_ten_per_user(e):
    now = int(e.ctx.clock())
    e.ctx.db.x("INSERT INTO session VALUES ('expired', 'bob', ?)", (now - api.SESSION_S - 1,))
    for i in range(12):
        e.ctx.db.x("INSERT INTO session VALUES (?, 'alice', ?)", (f"old{i}", now - 1000 + i))
    assert e.c.post("/api/v1/login", json={"user": "alice", "pass": e.pw["alice"]}).status_code == 200
    rows = e.ctx.db.q("SELECT token, uid FROM session")
    assert not any(r["token"] == "expired" for r in rows)
    assert sum(r["uid"] == "alice" for r in rows) == api.SESSIONS_PER_USER  # the new one and the 9 newest
    assert not any(r["token"] in ("old0", "old1", "old2") for r in rows)


def test_endpoints_need_a_token(e):
    assert e.c.get("/api/v1/me").status_code == 401
    assert e.c.get("/api/v1/me", headers={"Authorization": "Bearer forged"}).status_code == 401
    assert e.c.post("/api/v1/devices/claim", json={"did": A}).status_code == 401


def test_claim_issues_credential_and_signed_seed_config(e):
    r = e.c.post("/api/v1/devices/claim", json={"did": A}, headers=login(e, "alice"))
    assert r.status_code == 200, r.text
    j = r.json()
    assert (j["host"], j["mport"], j["aport"], j["user"]) == ("203.0.113.10", 8883, 8443, A)
    assert len(j["pass"]) >= 43 and auth.mosq_check(j["pass"], passwd(e)[A])
    env = j["cfg"]
    raw = signing.unb64u(env["b"])
    assert signing.verify(e.ctx.key.public_key(), raw, env["s"])
    cfg = models.parse_config(raw)
    assert (cfg["did"], cfg["n"], env["n"]) == (A, 1, 1)
    assert cfg["sched"] == {"on": True, "tz": 330, "days": "1111110", "start": "09:00", "stop": "19:00"}
    assert cfg["srv"] == {"hosts": ["203.0.113.10"], "mqtt": [8883], "api": 8443}
    assert [(p.topic, p.retain) for p in e.pubs] == [(f"hb/v1/d/{A}/cfg", True)]
    assert json.loads(e.pubs[0].payload) == env and e.reloads


def claimer(e):
    return lambda did, h: e.c.post("/api/v1/devices/claim", json={"did": did}, headers=h)


def test_claim_rules(e):
    alice, bob = login(e, "alice"), login(e, "bob")
    claim = claimer(e)
    assert claim("HB-123456", alice).json()["detail"] == "not_assigned"  # unregistered looks the same: 403
    assert claim("HB-12345", alice).status_code == 422
    assert claim("hb-aaaaaa", alice).status_code == 422
    assert claim(A, bob).status_code == 403  # the did is public (BLE name): only its assignee may claim
    first = claim(A, alice).json()
    again = claim(A, alice).json()  # same owner may re-claim (after a factory reset): new password, n bumps
    assert again["pass"] != first["pass"] and not auth.mosq_check(first["pass"], passwd(e)[A])
    assert again["cfg"]["n"] == 2
    assert e.c.delete(f"/api/v1/devices/{A}/claim", headers=bob).status_code == 404
    assert e.c.delete(f"/api/v1/devices/{A}/claim", headers=alice).status_code == 200
    assert A not in passwd(e)  # credential deleted
    assert (f"hb/v1/d/{A}/cfg", b"", True) in [(p.topic, p.payload, p.retain) for p in e.pubs]
    api.assign_to(e.ctx, A, "bob")
    assert claim(A, bob).status_code == 409  # still alice's until the admin releases it
    api.unclaim(e.ctx, A, release=True)
    assert claim(A, bob).status_code == 200


def test_release_and_reclaim_by_another_user_starts_from_the_seed(e):
    alice, claim = login(e, "alice"), claimer(e)
    claim(A, alice)
    e.c.patch(f"/api/v1/devices/{A}/settings", headers=alice, json={"name": "Alice desk", "sched": {"stop": "17:00"}})
    api.unclaim(e.ctx, A, release=True)
    row = e.ctx.db.one("SELECT cfg, cfg_env, cfg_n FROM device WHERE did = ?", (A,))
    assert (row["cfg"], row["cfg_env"], row["cfg_n"]) == (None, None, 2)
    api.assign_to(e.ctx, A, "bob")
    bob = login(e, "bob")
    cfg = models.parse_config(signing.unb64u(claim(A, bob).json()["cfg"]["b"]))
    assert (cfg["n"], cfg["name"], cfg["sched"]["stop"]) == (3, "", "19:00")  # n keeps growing, settings reset
    assert e.c.get(f"/api/v1/devices/{A}/settings", headers=bob).json()["name"] == ""


def bad(c, user="alice"):
    return c.post("/api/v1/login", json={"user": user, "pass": "guess-guess-guess"})


def test_unknown_user_and_wrong_password_look_identical(e, monkeypatch):
    seen, real = [], auth.check_password
    monkeypatch.setattr(auth, "check_password", lambda pw, stored: seen.append(stored) or real(pw, stored))
    wrong, unknown = bad(e.c, "alice"), bad(e.c, "nobody")
    assert (wrong.status_code, wrong.content) == (unknown.status_code, unknown.content) == (401, b'{"detail":"bad_login"}')
    assert {k: v for k, v in wrong.headers.items() if k != "date"} ==            {k: v for k, v in unknown.headers.items() if k != "date"}
    assert seen[1] == auth.DUMMY_HASH and seen[0] != auth.DUMMY_HASH  # the hash runs for a missing user too


def test_parallel_bad_logins_from_one_ip_are_capped_before_the_password_check(e, monkeypatch):
    checks, real = [], auth.check_password

    def slow_check(pw, stored):  # keep attempts in flight together (the test sleeps, not the server)
        checks.append(1)
        time.sleep(0.05)
        return real(pw, stored)

    monkeypatch.setattr(auth, "check_password", slow_check)
    with ThreadPoolExecutor(50) as pool:
        codes = list(pool.map(lambda i: bad(e.c, f"u{i}").status_code, range(50)))
    assert len(checks) <= auth.IP_FAILS and codes.count(429) >= 50 - auth.IP_FAILS
    assert set(codes) <= {401, 429}


def test_blocked_ip_does_not_block_the_user_elsewhere_and_says_when(e):
    x, y = TestClient(e.c.app, client=("192.0.2.1", 1000)), TestClient(e.c.app, client=("192.0.2.2", 1000))
    for _ in range(auth.IP_FAILS):
        assert bad(x).status_code == 401
    blocked = x.post("/api/v1/login", json={"user": "alice", "pass": e.pw["alice"]})
    assert blocked.status_code == 429 and int(blocked.headers["Retry-After"]) == auth.WINDOW_S
    assert y.post("/api/v1/login", json={"user": "alice", "pass": e.pw["alice"]}).status_code == 200


def test_a_success_releases_only_its_own_reservation(e):
    for _ in range(auth.IP_FAILS - 1):
        assert bad(e.c, "bob").status_code == 401
    login(e, "alice")  # a valid login for another account from the same address
    assert len(e.ctx.guard.ips["testclient"]) == auth.IP_FAILS - 1  # bob's failures still count
    assert bad(e.c, "bob").status_code == 401  # the last one the window allows
    assert bad(e.c, "bob").status_code == 429


def test_login_never_sleeps(e, monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: pytest.fail(f"server slept {s}s"))
    for i in range(auth.IP_FAILS):
        bad(e.c, f"user{i}")
    t = time.perf_counter()
    assert bad(e.c).status_code == 429
    assert time.perf_counter() - t < 0.2


def test_claim_attempts_are_limited_per_user(e):
    h = login(e, "bob")
    rs = [e.c.post("/api/v1/devices/claim", json={"did": A}, headers=h) for _ in range(api.CLAIMS + 1)]
    assert [r.status_code for r in rs] == [403] * api.CLAIMS + [429] and "Retry-After" in rs[-1].headers
    assert e.c.post("/api/v1/devices/claim", json={"did": A}, headers=login(e, "alice")).status_code == 200


def blocked(g, ip):
    try:
        g.login_start(ip)  # no login_ok: the attempt stays as a failure
    except auth.TooMany:
        return True
    return False


def test_ten_thousand_sprayed_addresses_never_evict_a_blocked_one():
    g = auth.Guard(lambda: 0.0, max_keys=100)
    for _ in range(auth.IP_FAILS):
        blocked(g, "198.51.100.9")
    assert blocked(g, "198.51.100.9")
    assert not any(blocked(g, f"10.{i >> 8 & 255}.{i & 255}.1") for i in range(10_000))  # evicts the sprayers
    assert len(g.ips) == 100 and blocked(g, "198.51.100.9")


def test_only_a_table_full_of_blocked_addresses_refuses_newcomers():
    now = [0.0]
    g = auth.Guard(lambda: now[0], max_keys=3)
    for ip in ("192.0.2.1", "192.0.2.2", "192.0.2.3"):
        for _ in range(auth.IP_FAILS):
            blocked(g, ip)
    with pytest.raises(auth.TooMany) as full:
        g.login_start("192.0.2.4")
    assert full.value.retry_after == auth.WINDOW_S
    now[0] += auth.WINDOW_S
    assert not blocked(g, "192.0.2.4")  # the window passed: room again


def test_ipv6_addresses_in_one_64_share_a_counter():
    g = auth.Guard(lambda: 0.0)
    for i in range(auth.IP_FAILS):
        assert not blocked(g, f"2001:db8:1:2::{i + 1:x}")
    assert blocked(g, "2001:db8:1:2:ffff:ffff:ffff:ffff")
    assert not blocked(g, "2001:db8:1:3::1")
    assert auth.bucket("::ffff:192.0.2.7") == "192.0.2.7" and auth.bucket("testclient") == "testclient"


def test_generated_passwords_are_long(e):
    assert all(len(pw) >= 16 for pw in e.pw.values())


def test_wifi_psks_never_enter_a_signed_config(e):
    claimer(e)(A, login(e, "alice"))
    cfg = api.current_config(e.ctx, A)
    assert "wifi" not in cfg["net"]  # not in the schema at all (PROTOCOL.md 7)
    cfg["net"]["wifi"] = [{"ssid": "Office", "psk": "secret-psk-123"}]
    env = api.push_config(e.ctx, A, cfg)
    raw = signing.unb64u(env["b"])
    assert b"secret" not in raw and b'"wifi"' not in raw and "wifi" not in models.parse_config(raw)["net"]


def test_settings_user_keys_only_and_signed_publish(e):
    h = login(e, "alice")
    e.c.post("/api/v1/devices/claim", json={"did": A}, headers=h)
    s = e.c.get(f"/api/v1/devices/{A}/settings", headers=h).json()
    assert s == {"n": 1, "name": "", "led": {"bright": 60, "presence": False}, "mood": {"rgb": "#ff4fa3", "pat": 0},
                 "sched": {"days": "1111110", "on": True, "start": "09:00", "stop": "19:00", "tz": 330},
                 "pwr": {"idle_nap_min": 0}, "net": {"use_wifi": True}}
    e.pubs.clear()
    r = e.c.patch(f"/api/v1/devices/{A}/settings", headers=h, json={"name": "Desk", "sched": {"stop": "18:30"}})
    assert r.status_code == 200, r.text
    cfg = models.parse_config(signing.unb64u(r.json()["cfg"]["b"]))
    assert (cfg["n"], cfg["name"], cfg["sched"]["stop"], cfg["sched"]["start"]) == (2, "Desk", "18:30", "09:00")
    assert [(p.topic, p.retain) for p in e.pubs] == [(f"hb/v1/d/{A}/cfg", True)]
    assert e.c.put(f"/api/v1/devices/{A}/settings", headers=h, json={"led": {"bright": 10}}).json()["cfg"]["n"] == 3
    bad = lambda body: e.c.patch(f"/api/v1/devices/{A}/settings", headers=h, json=body)  # noqa: E731
    assert bad({"pwr": {"batt_off_mv": 3000}}).json()["detail"] == "not_editable:pwr.batt_off_mv"
    assert bad({"srv": {"hosts": []}}).status_code == 403
    assert bad({"led": {"bright": 101}}).json()["detail"] == "led.bright"
    assert bad({"sched": {"start": "25:00"}}).json()["detail"] == "sched.start"
    assert bad({"led": 5}).status_code == 422
    assert e.c.get(f"/api/v1/devices/{A}/settings", headers=h).json()["n"] == 3  # rejects did not bump n
    assert e.c.get(f"/api/v1/devices/{A}/settings", headers=login(e, "bob")).status_code == 404


def test_me_and_events(e):
    h = login(e, "alice")
    e.c.post("/api/v1/devices/claim", json={"did": A}, headers=h)
    me = e.c.get("/api/v1/me", headers=h).json()
    assert me["uid"] == "alice" and [d["did"] for d in me["devices"]] == [A]
    db = e.ctx.db
    db.x("INSERT INTO event VALUES (?, ?, ?, ?, ?)", (A, "00000000000000aa", "alice", "heart", NOW - 5))
    db.x("INSERT INTO delivery VALUES (?, ?, ?, ?, ?, 'shown', 'wifi', 0, 0, 1, ?, 'bob')",
         (A, "00000000000000aa", B, "heart", NOW - 5, "00000000000000aa"))
    ev = e.c.get("/api/v1/events", headers=login(e, "bob")).json()
    assert ev == [{"id": "00000000000000aa", "k": "heart", "ts": NOW - 5, "uid": "alice", "from": "Alice", "src": A,
                   "to": [{"did": B, "st": "shown"}]}]


def test_firmware_files_are_public_and_confined(e, tmp_path):
    (tmp_path / "hb-2.0.0.bin").write_bytes(b"\xe9fw")
    assert e.c.get("/fw/hb-2.0.0.bin").content == b"\xe9fw"
    assert e.c.get("/fw/missing.bin").status_code == 404
    assert e.c.get("/fw/..%2Fhb.db").status_code == 404
    assert e.c.get("/fw/.hidden").status_code == 404


def test_a_config_signed_before_new_keys_reads_with_their_defaults(e):
    h = login(e, "alice")
    assert e.c.post("/api/v1/devices/claim", json={"did": A}, headers=h).status_code == 200
    old = json.loads(e.ctx.db.one("SELECT cfg FROM device WHERE did = ?", (A,))["cfg"])
    old["led"].pop("presence")
    old.pop("mood")  # as stored by a server from before 2026-11-26
    e.ctx.db.x("UPDATE device SET cfg = ? WHERE did = ?", (json.dumps(old), A))
    s = e.c.get(f"/api/v1/devices/{A}/settings", headers=h)
    assert s.status_code == 200, s.text
    assert s.json()["led"]["presence"] is False and s.json()["mood"] == {"rgb": "#ff4fa3", "pat": 0}
    assert e.c.put(f"/api/v1/devices/{A}/settings", headers=h, json={"mood": {"pat": 1}}).status_code == 200


def test_location_is_owner_only_validated_and_closes_a_pair(e):
    assert e.c.put("/api/v1/me/location", json={"lat": 12.97, "lon": 77.59, "acc": 10}).status_code == 401
    ha, hb = login(e, "alice"), login(e, "bob")
    for bad in ({"lat": 91, "lon": 0, "acc": 5}, {"lat": 0, "lon": 181, "acc": 5}, {"lat": 0, "lon": 0, "acc": -1}):
        assert e.c.put("/api/v1/me/location", json=bad, headers=ha).status_code == 422
    assert e.c.put("/api/v1/me/location", content=b'{"lat": NaN, "lon": 0, "acc": 5}',
                   headers={**ha, "Content-Type": "application/json"}).status_code == 422
    assert e.c.put("/api/v1/me/location", json={"lat": 12.9716, "lon": 77.5946, "acc": 8}, headers=ha).json() == {"ok": True}
    e.c.put("/api/v1/me/location", json={"lat": 12.9716, "lon": 77.59466, "acc": 8}, headers=hb)
    assert e.ctx.db.one("SELECT a, b FROM close_log WHERE until IS NULL")["b"] == "bob"
    assert e.c.delete("/api/v1/me/location", headers=hb).json() == {"ok": True}
    assert e.ctx.db.one("SELECT COUNT(*) n FROM close_log WHERE until IS NULL")["n"] == 0
