"""Publish the built app to the home server for the in-app updater (checklist D8 O1).

Uploads app/build/outputs/apk/debug/app-debug.apk as /var/lib/hb/fw/heart-beacon-<versionCode>-<random>.apk and points
/var/lib/hb/fw/app.json at it ({code, name, file, sha256}); the server's public /fw/<name> route serves both (no
login; the random part keeps the APK's name unguessable). Then fetches both back over HTTPS pinned to the app's own
CA (assets/hb_ca.pem) and checks the hash. Bump versionCode in app/build.gradle.kts before every publish.

usage: gradlew :app:assembleDebug, then  python -I publish_apk.py
Needs the ssh alias Home_Main_Server (passwordless sudo) and hb.host in local.properties. Prints no secrets.
"""
import hashlib
import json
import re
import secrets
import ssl
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
APK = HERE / "app/build/outputs/apk/debug/app-debug.apk"
CA = HERE / "app/src/main/assets/hb_ca.pem"
DEST = "/var/lib/hb/fw"


def sh(*cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"failed: {cmd[0]} ... {r.stderr.strip()[-300:]}")
    return r.stdout


def main():
    gradle = (HERE / "app/build.gradle.kts").read_text()
    code = int(re.search(r"versionCode\s*=\s*(\d+)", gradle).group(1))
    name = re.search(r'versionName\s*=\s*"([^"]+)"', gradle).group(1)
    host = next(l.split("=", 1)[1].strip() for l in open(HERE / "local.properties") if l.startswith("hb.host="))
    data = APK.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    file = f"heart-beacon-{code}-{secrets.token_hex(4)}.apk"
    rel = {"code": code, "name": name, "file": file, "sha256": sha}

    with tempfile.TemporaryDirectory() as t:
        j = Path(t) / "app.json"
        j.write_text(json.dumps(rel))
        sh("scp", "-q", "-o", "BatchMode=yes", str(APK), f"Home_Main_Server:/tmp/{file}")
        sh("scp", "-q", "-o", "BatchMode=yes", str(j), "Home_Main_Server:/tmp/hb-app.json")
    sh("ssh", "-o", "BatchMode=yes", "Home_Main_Server",
       f"sudo -n install -d -o hb -g hb -m 750 {DEST} && "
       f"sudo -n install -o hb -g hb -m 640 /tmp/{file} {DEST}/{file} && "
       f"sudo -n install -o hb -g hb -m 640 /tmp/hb-app.json {DEST}/app.json && rm -f /tmp/{file} /tmp/hb-app.json")

    ctx = ssl.create_default_context(cafile=str(CA))
    base = f"https://{host}:8443/fw/"
    with urllib.request.urlopen(base + "app.json", context=ctx, timeout=30) as r:
        got = json.load(r)
    with urllib.request.urlopen(base + file, context=ctx, timeout=300) as r:
        ok = hashlib.sha256(r.read()).hexdigest() == sha
    if got != rel or not ok:
        sys.exit(f"published but the check failed: app.json {'ok' if got == rel else 'differs'}, apk hash {ok}")
    print(f"published {name} (versionCode {code}), {len(data)} bytes, sha256 {sha}")
    print(f"manual install link: {base}{file}")


if __name__ == "__main__":
    main()
