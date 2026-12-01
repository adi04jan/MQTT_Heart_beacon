"""When two circle members' phones are close (user, 2026-11-30: "so that server can know when both devices are
close"; server only for now, 50 m, on for both by default, background sampling).

Phones PUT their latest fix (`/api/v1/me/location`). Only the latest position per user is kept (table `loc`, one
row, overwritten); nothing ever sends coordinates to another phone. Meetings go to `close_log` (pair, since, until):
close at <= CLOSE_M, apart only beyond APART_M (hysteresis: GPS jitter must not flap it). A fix worse than MAX_ACC_M
is kept but decides nothing; a partner silent for FRESH_S counts as gone.
"""
import math

CLOSE_M, APART_M = 50.0, 100.0
MAX_ACC_M = 100.0
FRESH_S = 30 * 60
EARTH_M = 6371008.8

SCHEMA = """
CREATE TABLE IF NOT EXISTS loc (uid TEXT PRIMARY KEY, lat REAL NOT NULL, lon REAL NOT NULL, acc REAL NOT NULL,
                                ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS close_log (a TEXT NOT NULL, b TEXT NOT NULL, since INTEGER NOT NULL, until INTEGER);
"""


def metres(lat1, lon1, lat2, lon2):
    """Great-circle distance (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * EARTH_M * math.asin(math.sqrt(a))


def _open(db, a, b):
    return db.one("SELECT rowid FROM close_log WHERE a = ? AND b = ? AND until IS NULL", (a, b))


def update(db, uid, circle, lat, lon, acc, now):
    """Store uid's fix and decide its pairs. Returns [(a, b, "close" | "apart", metres)] for the log."""
    db.x("INSERT OR REPLACE INTO loc VALUES (?, ?, ?, ?, ?)", (uid, lat, lon, acc, now))
    out = []
    for o in db.q("SELECT l.* FROM loc l JOIN user u ON u.uid = l.uid WHERE u.circle = ? AND l.uid != ?",
                  (circle, uid)):
        a, b = sorted((uid, o["uid"]))
        row = _open(db, a, b)
        if now - o["ts"] > FRESH_S:  # the partner went quiet: whatever was open ended when we last heard it
            if row:
                db.x("UPDATE close_log SET until = ? WHERE rowid = ?", (o["ts"], row["rowid"]))
                out.append((a, b, "apart", None))
            continue
        if acc > MAX_ACC_M or o["acc"] > MAX_ACC_M:
            continue
        d = metres(lat, lon, o["lat"], o["lon"])
        if not row and d <= CLOSE_M:
            db.x("INSERT INTO close_log VALUES (?, ?, ?, NULL)", (a, b, now))
            out.append((a, b, "close", round(d)))
        elif row and d > APART_M:
            db.x("UPDATE close_log SET until = ? WHERE rowid = ?", (now, row["rowid"]))
            out.append((a, b, "apart", round(d)))
    return out


def forget(db, uid, now):
    """Sharing switched off: drop the position and end its open meetings."""
    db.x("DELETE FROM loc WHERE uid = ?", (uid,))
    db.x("UPDATE close_log SET until = ? WHERE until IS NULL AND (a = ? OR b = ?)", (now, uid, uid))
