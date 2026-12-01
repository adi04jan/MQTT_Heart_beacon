"""Closeness from the phones' latest fixes (near.py) and its API: 50 m in, 100 m out, latest position only."""
from hb_server import near
from hb_server.db import Db

A, B = (12.9716, 77.5946), (12.9716, 77.59466)  # ~6.5 m apart (0.00006 deg of longitude at 13 N)


def mkdb(tmp_path):
    db = Db(str(tmp_path / "hb.db"))
    for uid, c in (("alice", "home"), ("bob", "home"), ("carol", "other")):
        db.x("INSERT INTO user (uid, name, pw, mqtt_pass, mqtt_hash, circle) VALUES (?, ?, '', '', '', ?)", (uid, uid, c))
    return db


def east(p, m):  # m metres east of p
    return (p[0], p[1] + m / (111320 * 0.9744))


def test_metres_is_a_great_circle():
    assert abs(near.metres(*A, *east(A, 50)) - 50) < 0.5


def test_close_at_50_apart_beyond_100_with_hysteresis(tmp_path):
    db = mkdb(tmp_path)
    assert near.update(db, "alice", "home", *A, 10, 1000) == []
    assert near.update(db, "bob", "home", *east(A, 30), 10, 1010)[0][2] == "close"
    assert near.update(db, "bob", "home", *east(A, 80), 10, 1020) == []  # 80 m: still the same meeting
    assert near.update(db, "bob", "home", *east(A, 150), 10, 1030)[0][2] == "apart"
    rows = [tuple(r) for r in db.q("SELECT a, b, since, until FROM close_log")]
    assert rows == [("alice", "bob", 1010, 1030)]
    assert db.one("SELECT COUNT(*) n FROM loc")["n"] == 2  # one row per user: the latest only


def test_inaccurate_fixes_and_other_circles_decide_nothing(tmp_path):
    db = mkdb(tmp_path)
    near.update(db, "alice", "home", *A, 10, 1000)
    assert near.update(db, "bob", "home", *B, 250, 1001) == []  # a 250 m fix cannot say 50 m
    assert near.update(db, "carol", "other", *B, 5, 1002) == []  # not her circle


def test_a_silent_partner_ends_the_meeting_when_last_heard(tmp_path):
    db = mkdb(tmp_path)
    near.update(db, "alice", "home", *A, 10, 1000)
    near.update(db, "bob", "home", *B, 10, 1001)
    near.update(db, "alice", "home", *A, 10, 1001 + near.FRESH_S + 5)
    assert tuple(db.one("SELECT since, until FROM close_log")) == (1001, 1001)


def test_forget_drops_the_position_and_closes_meetings(tmp_path):
    db = mkdb(tmp_path)
    near.update(db, "alice", "home", *A, 10, 1000)
    near.update(db, "bob", "home", *B, 10, 1001)
    near.forget(db, "bob", 1500)
    assert db.one("SELECT COUNT(*) n FROM loc WHERE uid = 'bob'")["n"] == 0
    assert db.one("SELECT until FROM close_log")["until"] == 1500
