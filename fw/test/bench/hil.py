"""Hardware-in-the-loop checks: the beacon on COM6, the phone on adb (USB), the deployed home server.

A background `serial_log.py COM6 <secs> [reboot] > <log>` owns COM6 and writes the beacon's log; every step reads that
file. Two bench "phones" log in over the API as the beacon's owner and as the other circle member (passwords from
%USERPROFILE%/hb-pki-backup) and talk MQTT as u-<uid>-bench. Prints PASS/FAIL per check with its evidence; never a
password or the server address (masked as <ip>).

usage (bench venv with paho-mqtt + pyserial):
  python -I hil.py <log> <build dir> <step> [<step> ...]
steps: boot link near own deliver kinds bt_off own_wifi deliver_wifi cfg bt_on sleep_checkin doze
"""
import hashlib
import json
import re
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import paho.mqtt.client as mqtt

REPO = Path(__file__).resolve().parents[3]
PKI = Path.home() / "hb-pki-backup"
CA = str(PKI / "hb-pki" / "ca.crt")
HOST = next(l.split("=", 1)[1].strip() for l in open(REPO / "android" / "local.properties") if l.startswith("hb.host="))
DID, OWNER, OTHER = "HB-756268", "aditya", "bulbul"
ADB = [str(Path.home() / "AppData/Local/Android/Sdk/platform-tools/adb.exe"), "-s", "RZGL11P3Q9X"]
FX = {"heart": 1, "sorry": 2, "annoy": 3, "echo": 8, "together": 9, "custom": 11}
IST = 330 * 60
results = []


def mask(s):
    return s.replace(HOST, "<ip>")


def check(name, ok, evidence=""):
    results.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  | {mask(str(evidence))[:150]}" if evidence else ""), flush=True)
    return ok


class Log:
    def __init__(self, path):
        self.p = Path(path)

    def mark(self):
        return self.p.stat().st_size if self.p.exists() else 0

    def lines(self, since=0):
        with open(self.p, "rb") as f:
            f.seek(since)
            return f.read().decode("utf-8", "replace").splitlines()

    def wait(self, rx, timeout, since=0):
        end, r = time.time() + timeout, re.compile(rx)
        while True:
            hit = next((l for l in self.lines(since) if r.search(l)), None)
            if hit or time.time() > end:
                return hit
            time.sleep(0.5)


def api(method, path, token=None, body=None):
    req = urllib.request.Request(f"https://{HOST}:8443{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {token}"} if token else {})})
    with urllib.request.urlopen(req, context=ssl.create_default_context(cafile=CA), timeout=20) as r:
        return json.load(r)


class User:
    """A bench phone: API session plus an MQTT client on u/<uid>/up and u/<uid>/down."""

    def __init__(self, uid):
        self.uid = uid
        r = api("POST", "/api/v1/login", body={"user": uid, "pass": (PKI / f"{uid}.pass").read_text().strip()})
        self.token, self.down = r["token"], []
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"u-{uid}-bench", protocol=mqtt.MQTTv5)
        self.c.username_pw_set(uid, r["mqtt"]["pass"])
        self.c.tls_set(ca_certs=CA, tls_version=ssl.PROTOCOL_TLS_CLIENT)
        self.c.on_message = lambda cl, u, m: self.down.append(json.loads(m.payload))
        self.c.connect(HOST, 8883, keepalive=60)
        self.c.loop_start()
        time.sleep(1.5)
        self.c.subscribe(f"hb/v1/u/{uid}/down", qos=1)
        time.sleep(1)

    def mood(self, k, **extra):
        mid = hashlib.sha256(f"{time.time()}{k}".encode()).hexdigest()[:16]
        msg = {"v": 1, "t": "mood", "id": mid, "ts": int(time.time()), "k": k, **extra}
        self.c.publish(f"hb/v1/u/{self.uid}/up", json.dumps(msg, separators=(",", ":")), qos=1)
        return mid

    def rcpt(self, mid, st, timeout):
        end = time.time() + timeout
        while time.time() < end:
            hit = next((m for m in self.down if m.get("t") == "rcpt" and m.get("id") == mid
                        and m.get("to") == DID and m.get("st") == st), None)
            if hit:
                return hit
            time.sleep(0.3)
        return None

    def settings(self, body=None):
        path = f"/api/v1/devices/{DID}/settings"
        return api("PUT", path, self.token, body) if body is not None else api("GET", path, self.token)

    def close(self):
        self.c.loop_stop()
        self.c.disconnect()


def srv(cmd):
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "Home_Main_Server", cmd], capture_output=True, text=True,
                          timeout=60).stdout


def status():
    out = srv("sudo -n python3 -c \"import sqlite3,json; c=sqlite3.connect('file:/var/lib/hb/hb.db?mode=ro', uri=True); "
              f"r=c.execute(\\\"select status, cfg_n from device where did='{DID}'\\\").fetchone(); "
              "s=json.loads(r[0]); s['cfg_n']=r[1]; print(json.dumps(s))\"")
    s = json.loads(out)
    s["age"] = int(time.time()) - s.get("last_seen", 0)
    return s


def wait_status(pred, timeout):
    end = time.time() + timeout
    while True:
        s = status()
        if pred(s) or time.time() > end:
            return s
        time.sleep(3)


def broker_connects(since_epoch):
    out = srv(f"sudo -n journalctl -u hb-mosquitto --since @{int(since_epoch)} --no-pager")
    return [l for l in out.splitlines() if f"as d-{DID}" in l]


def adb(*a):
    r = subprocess.run(ADB + list(a), capture_output=True, text=True, timeout=60)
    if r.returncode or "not found" in r.stderr:  # a silent failure here left the phone's Bluetooth off (2026-11-27)
        raise RuntimeError(f"adb {' '.join(a)}: {r.stderr.strip() or r.returncode} (phone unplugged?)")
    return r.stdout.strip()


def bt(on):
    adb("shell", "cmd", "bluetooth_manager", "enable" if on else "disable")


def com6():
    import serial.tools.list_ports
    return any(p.device == "COM6" for p in serial.tools.list_ports.comports())


def wait_port(present, timeout):
    end = time.time() + timeout
    while com6() != present and time.time() < end:
        time.sleep(0.5)
    return com6() == present


def short(s):
    return {k: s.get(k) for k in ("st", "path", "wifi", "ble", "age", "wake", "cfg_n")}


# ---- steps --------------------------------------------------------------------------------------------------------

def step_boot(log, build):
    sha = hashlib.sha256((build / "heart_beacon.elf").read_bytes()).hexdigest()
    check("boot: banner", log.wait(r"hb: Heart beacon", 30))
    got = log.wait(r"ELF file SHA256:\s+[0-9a-f]+", 5)
    check("boot: runs the image just built", got and sha.startswith(got.split()[-1].rstrip(".")), got)
    check("boot: signed config loaded", log.wait(r"config \d+ \(ok\)", 5))
    check("boot: no core dump waiting", not log.wait(r"core dump is waiting", 1))


def step_link(log, build):
    check("link: MQTT over TLS from the beacon", log.wait(r"mqtt: connect", 60))
    fresh = lambda s: s["age"] < 31 * 60 and (s.get("wifi") or s.get("ble"))  # idle near: one `tele` per 30 min
    s = wait_status(fresh, 90)
    check("link: router sees it live", fresh(s), short(s))


def step_near(log, build):
    m = log.mark()
    bt(True)
    s = wait_status(lambda s: s.get("path") == "ble" and s.get("ble"), 120)
    check("near: BLE path through the phone", s.get("path") == "ble" and s.get("ble"), short(s))
    check("near: beacon state near", s.get("st") == "near", short(s))


def own(log, k="heart"):
    me = User(OWNER)
    m = log.mark()
    mid = me.mood(k)
    hit = log.wait(rf"play fx {FX[k]} ", 20, m)
    me.close()
    return hit, mid


def step_own(log, build):
    hit, _ = own(log)
    check(f"own glow ({status().get('path')}): a heart from the phone plays on its own beacon", hit, hit)


def deliver(log, k, **extra):
    other = User(OTHER)
    m = log.mark()
    mid = other.mood(k, **extra)
    shown = other.rcpt(mid, "shown", 30)
    hit = log.wait(rf"play fx {FX[k]} ", 5, m)
    other.close()
    return shown, hit


def step_deliver(log, build):
    shown, hit = deliver(log, "sorry")
    check(f"deliver ({status().get('path')}): the other member's sorry is shown and receipted", shown and hit, hit)


def step_kinds(log, build):
    for k, extra in (("annoy", {}), ("custom", {"rgb": "#1fc8b4", "pat": 1}), ("together", {})):
        shown, hit = deliver(log, k, **extra)
        check(f"kinds: {k} plays and is receipted shown", shown and hit, hit)
        time.sleep(4)


def step_bt_off(log, build):
    m, t0 = log.mark(), time.time()
    bt(False)
    s = wait_status(lambda s: s.get("path") == "wifi" and s.get("wifi"), 180)
    check("bt off: the beacon falls back to WiFi (away grace 60 s)", s.get("path") == "wifi" and s.get("wifi"),
          f"{int(time.time() - t0)} s, {short(s)}")
    check("bt off: beacon state away", log.wait(r"hb: state away", 5, m))


def step_own_wifi(log, build):
    step_own(log, build)


def step_deliver_wifi(log, build):
    shown, hit = deliver(log, "heart")
    check(f"deliver ({status().get('path')}): the other member's heart is shown and receipted", shown and hit, hit)


def step_cfg(log, build):
    me = User(OWNER)
    before = me.settings()
    b = before["led"]["bright"]
    m = log.mark()
    me.settings({"led": {"bright": max(10, b - 10)}})
    hit = log.wait(r"cfg \d+ accepted", 60, m)
    check("cfg: a settings change reaches the beacon", hit, hit)
    m = log.mark()
    me.settings({"led": {"bright": b}})
    hit = log.wait(r"cfg \d+ accepted", 60, m)
    check("cfg: and the restore too", hit, hit)
    me.close()


def step_bt_on(log, build):
    step_near(log, build)


def hhmm(epoch):
    t = time.gmtime(epoch + IST)
    return f"{t.tm_hour:02d}:{t.tm_min:02d}"


def step_sleep_checkin(log, build):
    """Bench build (2 min check-ins): a schedule that ended a minute ago and starts in 9 min. The phone's Bluetooth
    is off, as at night with the phone at home: the config and the check-ins go over WiFi."""
    bt(False)
    s = wait_status(lambda s: s.get("path") == "wifi" and s.get("wifi"), 180)
    check("sleep: on WiFi (phone Bluetooth off)", s.get("path") == "wifi", short(s))
    me, other = User(OWNER), User(OTHER)
    orig = me.settings()["sched"]
    now = time.time()
    start = (int(now) // 60 + 9) * 60
    m, t0 = log.mark(), time.time()
    try:
        me.settings({"sched": {"on": True, "days": "1111111", "start": hhmm(start), "stop": hhmm(now - 60)}})
        check("sleep: new schedule accepted", log.wait(r"cfg \d+ accepted", 90, m))
        s = wait_status(lambda s: s.get("st") == "sleep", 60)
        check("sleep: the router sees sleep with the real wake time",
              s.get("st") == "sleep" and abs((s.get("wake") or 0) - start) <= 90, short(s))
        # The "deep sleep, timer" line is usually lost (USB goes down before it drains): COM6 is the witness.
        check("sleep: it deep-sleeps (COM6 gone)", wait_port(False, 60))
        gone = time.time()
        mid = other.mood("heart")
        check("sleep: a heart for it is queued", other.rcpt(mid, "queued", 20))
        m2 = log.mark()
        check("check-in: the timer wakes it after ~2 min (COM6 back)", wait_port(True, 200),
              f"{int(time.time() - gone)} s after it went")
        # User, 2026-11-27: "fine if it glows at night on desk when it wakes hourly": a heart sent while it sleeps
        # plays at the next check-in (at most an hour later), not at the morning start.
        check("check-in: the queued heart plays and is receipted shown", other.rcpt(mid, "shown", 60))
        check("check-in: on the beacon", log.wait(r"play fx 1 ", 10, m2), log.wait(r"play fx 1 ", 1, m2))
        check("check-in: and it sleeps on (COM6 gone again)", wait_port(False, 120), f"{int(time.time() - gone)} s")
        con = broker_connects(gone)
        check("check-in: it reached the broker while asleep", len(con) >= 1, f"{len(con)} connects since it slept")
        s = wait_status(lambda s: s.get("st") in ("away", "near"), max(120, start - time.time() + 240))
        check("morning: awake again", s.get("st") in ("away", "near"), short(s))
    finally:
        me.settings({"sched": orig})
        me.close()
        other.close()
        bt(True)


def step_doze(log, build):
    """The phone in forced Doze past the beacon's 10 min phone-silence limit. Either the app keeps relaying (2026-11-27:
    it did, BLE and MQTT stayed up) or the beacon hands back to WiFi; both keep it reachable."""
    adb("shell", "dumpsys", "deviceidle", "force-idle")
    try:
        t0 = time.time()
        time.sleep(11 * 60)
        s = status()
        check("doze: still reachable (through the dozing phone, or back on WiFi)",
              (s.get("path") == "ble" and s.get("ble")) or (s.get("path") == "wifi" and s.get("wifi")),
              f"{int(time.time() - t0)} s, {short(s)}")
        shown, hit = deliver(log, "heart")
        check("doze: hearts still arrive", shown and hit, hit)
    finally:
        adb("shell", "dumpsys", "deviceidle", "unforce")


def main():
    log, build, steps = Log(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]
    for name in steps:
        print(f"== {name}", flush=True)
        globals()[f"step_{name}"](log, build)
    bad = [n for n, ok in results if not ok]
    print(f"== {len(results) - len(bad)}/{len(results)} passed" + (f"; failed: {bad}" if bad else ""))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
