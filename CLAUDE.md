# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A battery-powered ESP32-C3 "heart beacon" (9 NeoPixels + one button) and a Linux-side Telegram <-> MQTT bridge.
Pressing the button on one beacon lights up every beacon on the same topic and notifies Telegram users; Telegram
commands ("miss", "sorry", "annoy", "details", "go_deep_sleep") light up or control the beacons.

- `Code/MQTT_Heart_Beacon.ino`: the whole firmware (single Arduino sketch).
- `Code/credential.h`: all config: MQTT broker/user/pass/topic, message strings, OTA URLs, WiFi SSID/password lists.
  The committed copy holds **placeholders only**; keep it that way. Real values live only on the dev machine.
- `Telegram_server_service/`: laid out as filesystem paths for the server
  (`/usr/local/bin/mqtt_to_telegram.sh`, `/etc/systemd/system/telegram_heart.service`). The script also holds
  placeholder credentials (bot token, Telegram user IDs, MQTT creds).

- `Code/beacon_logic.h` + `Code/test/`: hardware-free firmware logic and its host test.
- `docs/plans/`: v2 plan and the progress checklist (see "v2" below).

Two lines of work: **v1** (this Arduino sketch, released as `0.1.x`, branch `feature/v1.2-wifi-power-queue`) keeps
the two deployed beacons working; **v2** (ESP-IDF rewrite + own server + Android app) lives on `feature/v2`.
No CI.

## Build / flash

Board: MakerGO ESP32-C3 SuperMini. Toolchain: arduino-cli 1.4.1, core `esp32:esp32` 3.2.1 (IDF 5.4.2),
FQBN `esp32:esp32:makergo_c3_supermini` (USB CDC on boot, so `Serial` is the native USB port). The real
`credential.h` is kept outside the repo; drop it into the build copy, never into `Code/`.
Libraries: Adafruit NeoPixel, PubSubClient 2.8, ArduinoJson 7.x.

arduino-cli requires the sketch folder name to match the `.ino` name, and the folder here is `Code/`, so
`arduino-cli compile Code` fails ("main file missing from sketch"). Compile a copy (top-level files only;
`Code/test/` is host-only):

```bash
S=$(mktemp -d)/MQTT_Heart_Beacon && mkdir -p "$S" && cp Code/*.ino Code/*.h "$S/"   # then drop in real credential.h
arduino-cli compile --fqbn esp32:esp32:makergo_c3_supermini --warnings all --build-path "$S/../build" "$S"
arduino-cli upload  --fqbn esp32:esp32:makergo_c3_supermini -p COMx --input-dir "$S/../build" "$S"
```

App size is ~1.18 MB of the 1.25 MB OTA slot (90%); watch growth.

Host tests (pure logic in `Code/beacon_logic.h`: button classifier, battery mapping, version compare, timers):

```bash
g++ -std=c++17 -Wall -Wextra -Werror -o /tmp/test_logic Code/test/test_logic.cpp && /tmp/test_logic
```

## Bench

- Bench unit: the beacon on **COM6** (ESP32-C3 native USB-Serial/JTAG, VID 303A PID 1001). Other COM ports on
  this PC belong to other projects: never open, reset or flash them. Always pass `-p COM6` explicitly.
- Isolate tests from users: append `#undef MQTT_TOPIC` / `#define MQTT_TOPIC "heart_beacon/bench_com6"` to the
  build copy's `credential.h`. The Telegram bridge and the other beacon only listen on the real topic. Every boot
  on the real topic publishes `Online` + details, which the bridge forwards to Telegram users as "Miss you", so
  production flashes need the user's OK.
- Back up before flashing an in-use unit, keeping the chip in the bootloader so the old firmware never boots:
  `esptool --chip esp32c3 -p COM6 --after no-reset read-flash 0 0x400000 <file>` (esptool lives in the Arduino
  `esptool_py` tools dir).
- Serial: open with DTR/RTS deasserted to read without resetting. A plain RTS pulse does **not** reset this
  USB-Serial/JTAG; use `esptool ... --after hard-reset chip-id` to reboot it. The port disappears in deep sleep.
- Verify a deploy: boot banner `Heart beacon <ver>` on serial, then the device's own publishes on the topic with
  `retain=0` (`mosquitto_sub -F '%I retain=%r %p'`; `mosquitto-clients` is in WSL Ubuntu-20.04).
- Schedule bench test: also append `OFFICE_DAYS 0x7F`, `OFFICE_START_MIN`/`OFFICE_STOP_MIN` a few minutes ahead
  and `MAX_SLEEP_S 120UL` to the build copy's `credential.h`. A sleeping beacon is only on USB for ~4 s per
  check-in: flash it by polling for COM6 and running `esptool ... --before default-reset write-flash 0x10000
  <app.bin>` the moment it appears (the reset holds it in the bootloader).
- The broker log is the ground truth for "did it connect / why did it drop" (clean `disconnected` = the firmware
  chose to sleep). The user's other session `health_dash` can read it, with the user's OK.

## OTA

Runs on every boot after WiFi connects. Flow: GET `<base_url>version.txt`, `version_is_newer()` against
`CURRENT_FIRMWARE_VERSION` (upgrade only; a server behind the device is ignored), then `HttpsOTA` fetches
`<base_url>firmware_<version>.bin` and restarts. To release: bump `CURRENT_FIRMWARE_VERSION`, export the binary,
publish it as `firmware_<ver>.bin` and update `version.txt`. Rolling back means shipping a higher version number.

OTA is plain HTTP (`base_url` is `http://`) and unsigned. It works because esp_https_ota only demands that *a*
cert is configured; with an http URL the client ignores it. The embedded `server_certificate` (expired 2021 Let's
Encrypt X3) is therefore just a placeholder that keeps that check happy; don't "fix" it without testing OTA.
`url` in `credential.h` is unused.

## MQTT protocol (single shared topic)

All devices and the bridge publish and subscribe on one topic (`MQTT_TOPIC`).

- Device -> topic: `{"id": <WiFi MAC>, "message": <msg>, "volt": <battery V>}`
- Bridge -> topic: `{"id": <tg first name>, "message": <msg>, "raw": <original tg text>, "user": <tg user id>}`
- The `raw` field is the loop breaker: the bridge forwards device messages to Telegram and ignores anything with `raw`.
- Devices receive their own publishes back. That echo is the design: a button press flashes the presser's
  beacon too.

Message strings are defined twice, in `credential.h` (`MQTT_MSG_*`) and in the script (`MQTT_MSG_*`), and
must match exactly. The device accepts both capitalisations for Sorry/Annoy/Details via `_1`/`_2` variants.

| Firmware constant | Value | Sent by | Device reaction |
|---|---|---|---|
| `MQTT_MSG_1` | `Miss you` | button tap, bridge "miss" | red heartbeat |
| `MQTT_MSG_2` | `Online` | device, first MQTT connect after power-on or button wake | green heartbeat (not for its own echo) |
| `MQTT_MSG_3` | `BATT_STATUS` | device, every 6 h + once on low battery | none |
| `MQTT_MSG_4` | `DEEP SLEEP` | device, right before deep sleep | none |
| `MQTT_GO_SLEEP` | `GO_DEEP_SLEEP` | bridge | purple pulse, then deep sleep |
| `MQTT_MSG_SORRY_*` / `ANNOY_*` | `Sorry` / `Annoy` | bridge | orange / cyan heartbeat |
| `MQTT_MSG_ONLINE_*` | `Details` | bridge | replies `"<fw ver> \| SSID: .. \| RSSI: .."` |

Publishes must use the `(topic, const uint8_t*, len, retained)` overload: `publish(topic, char*, n)` silently
binds to `publish(topic, payload, retained = n != 0)`. Firmware <= 0.0.9 retained every message that way, so the
live topic still holds a stale retained device message until someone clears it (`mosquitto_pub -r -n -t <topic>`).
MQTT buffer is 1024 B (`setBufferSize`); longer bridge messages are still dropped.

## Firmware runtime model (0.1.2)

- `setup()`: CPU 80 MHz, low-battery check, battery bar (skipped on timer wake), WiFi, NTP (`configTzTime`,
  IST), timed-sleep check, OTA check, MQTT config. WiFi: `WIFI_PS_MAX_MODEM`, `persistent(false)`.
  `connect_wifi()` first tries the last AP's BSSID + channel from RTC memory (`cached_*`, survives deep sleep),
  then one scan trying each known SSID once.
- **Office hours** Mon-Sat 09:00-19:00 IST (`OFFICE_DAYS` / `OFFICE_START_MIN` / `OFFICE_STOP_MIN`, logic in
  `beacon_logic.h` `Schedule`). Outside them the beacon deep-sleeps until the next start (`sleep_until`, RTC
  `wake_at`), waking every `MAX_SLEEP_S` (3 h) for a few seconds to resync NTP without touching MQTT, so nothing
  plays at night; queued hearts play at 09:00. After power-on or a button press it stays up 5 min first.
  `GO_DEEP_SLEEP` sleeps until the next office start (or button). Unknown clock = stay awake.
- Offline handling never reboots: no WiFi at boot (3 rounds, 1 on timer wake) or no MQTT for 5 min in `loop()` ->
  deep sleep, retrying after 1, 3, then 15 min (`offline_retry_s`, RTC `offline_fails`, reset on MQTT connect);
  out of hours it sleeps to the next start instead. A timer wake is "quiet" (no animations, one attempt, no
  details publish).
- Diagnostics that survive sleep (USB serial drops after a few sleep cycles, so don't rely on it): `last_sleep`
  (reason, time, duration) and the previous boot's breadcrumb trail (`B<cause>` `W/w` wifi `T/t` clock `O` ota
  `M/m<rc>` mqtt). Both print at boot and ride in the `details` reply.
- `loop()`: 10 ms tick; periodic work uses `every()` on `millis()` (battery check 15 s, `BATT_STATUS` 30 min).
  MQTT reconnect is one attempt per 5 s, so the button keeps working while offline.
- Commands from `callback()` set `STATUS_FLAG` / `SLEEP_FLAG`; `loop()` acts on them. LED effects run inline
  inside `callback()` (~3 s blocking).
- Button (GPIO0, active low) via `Button` in `beacon_logic.h`: tap (< 600 ms) = send `Miss you` (queued in RTC
  memory as `pending_heart` if offline); hold = battery bar. The wake-up press is swallowed.
- Deep sleep: out of office hours / `GO_DEEP_SLEEP` (timer to next start + button), battery <= 3.3 V (button
  only), offline (backoff timer + button).
- MQTT: stable client ID `heart-<MAC without colons>`, persistent session (cleanSession=false), QoS 1 subscribe,
  keepalive 60 s, clean `disconnect()` before deep sleep, so the broker queues messages while the beacon is away.
  Beacons publish QoS 0 (PubSubClient limit), so the broker needs `queue_qos0_messages true` for beacon-to-beacon
  hearts to be queued. A `GO_DEEP_SLEEP` within 60 s of connect is treated as a stale queued command and ignored;
  the beacon's own `Online` echo plays no effect.

Pins: button GPIO0, NeoPixel data GPIO2 (`NEO_KHZ400` is ignored by Adafruit NeoPixel 1.15 on core 3.x: it
always sends 800 kHz-class bits, which is what works on these LEDs), battery ADC `A3` (GPIO3) through a 1:2 divider,
GPIO10 free (the plan's LED power-switch pin).

Battery: `check_batt_voltage()` keeps a 10-sample moving window shared by **every** caller (each call shifts
it) and returns mV already multiplied by the divider ratio (`sum / 5`). Thresholds: `MIN_MV` 3300,
`LOW_BATT_MV` 3450, `MAX_MV` 4150. The 9 WS2812s draw several mA even when dark and are not power-gated, so
deep sleep is not µA on this hardware.

## v2

- Plan: `docs/plans/2026-11-23-heart-beacon-v2-plan.md` (protocol contract, power states, milestones M0-M9,
  the user's answers). Progress: `docs/plans/CHECKLIST.md`; tick a box only after its bench check passed.
- Branch `feature/v2`. Firmware: ESP-IDF **v5.3.3** at `C:\esp\esp-idf` (PowerShell: `. C:\esp\esp-idf\export.ps1`),
  pure-C `hb_core` with host tests; Android 14+ Kotlin/Compose app; Python server.
- Fixed inputs from the user: 2 beacons, both owners on Android 14+; office WiFi is plain password with ports open;
  no hardware change (LEDs stay ungated, so battery life is days); one circle, everyone receives; missed hearts
  play once on wake (coalesced, 24 h); FCM decided after measuring; server = the existing home server reached by
  its public IP (no domain, not the old address).
- Reference for BLE, background service and test rigs: `D:\Personal\Project\AI-Notes-recorder` (read-only).
- Layout: `protocol/` (normative `PROTOCOL.md` + `vectors.json`, the one contract), `fw/components/hb_core/`
  (pure C: envelope + BLE frame codec), `fw/test/host/` (CMake + vendored Unity/cJSON), `server/` (Python wire
  models), `android/` (`:core` pure-JVM codec). All three codecs are tested against the same `vectors.json`; change
  the contract there first. Decode rules not obvious from the plan (error-code order, frame "skip" state, `NaN`
  rejection) are written in `PROTOCOL.md`.
- The v2 app must call `esp_ota_mark_app_valid_cancel_rollback()`: the stock bootloader on v1 units has
  `CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y`, so an unconfirmed image falls back to v1 on the next reset.

v2 tests (hardware-free, ~1 min):

```bash
./test.sh                     # or: pwsh -File test.ps1 ; runs all three suites
# firmware hb_core only (MinGW gcc or WSL gcc; don't use `ctest --test-dir`, WSL cmake 3.16 lacks it)
cmake -S fw/test/host -B fw/test/host/build -G Ninja -DCMAKE_C_COMPILER=gcc && cmake --build fw/test/host/build \
  && (cd fw/test/host/build && ctest --output-on-failure)
cd server && .venv/Scripts/python.exe -m pytest -q          # .venv/bin/python on Linux; venv is gitignored
cd android && ./gradlew test --no-daemon                     # JDK 21; JAVA_HOME points at a missing JDK 17
# app release over the air (in-app updater, no adb): bump versionCode in app/build.gradle.kts, then
cd android && ./gradlew :app:assembleDebug --no-daemon && python -I publish_apk.py   # /var/lib/hb/fw/app.json + APK
```

IDF environment: `. C:\esp\esp-idf\export.ps1` (PowerShell), `export.bat` (cmd), `. /c/esp/esp-idf/export.sh`
(Git Bash). On this PC set `$env:IDF_PYTHON_ENV_PATH = "C:\Users\Adity\.espressif\python_env\idf5.3_py3.11_env"`
first (PATH has Python 3.12, the IDF env is 3.11). Build: `idf.py -C fw build` (size gate prints `size gate: N of
1900000 bytes`; the M4 image with NimBLE is ~1.16 MB). Flash: `idf.py -C fw -p COM6 flash` (bootloader + table +
app) or `app-flash`. The host test build compiles IDF's mbedTLS sources for config-signature checks (found
automatically, or `-DHB_MBEDTLS_DIR`).

- Carrier boards (Kconfig `HB_HW`): rev A = the deployed beacons (pixels GPIO2, battery GPIO3, LEDs always powered).
  Rev B = `ESP32_heart.brd` (2026-11, CNC-milled): pixels GPIO10 via 330 ohm, battery GPIO4 (1M/1M), LED rail switch
  GPIO7 (high = on, off after 2 s dark), USB sense GPIO3, LIS3DH INT1 GPIO1 + I2C 8/9 (no driver yet); GPIO2 free
  (strapping). Build rev B: `idf.py -C fw -B fw/build-b -D SDKCONFIG=build-b/sdkconfig -D
  SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.revb" build`. `HB_BATT_DIV_X1000` trims the divider per unit.
  Rev C = `ESP32_heart_revC3` (48 x 37 mm, single-sided, for the 91 mm brass heart in `hardware/cage/`): pixels GPIO21,
  LED switch GPIO20 (R8 4.7k against the ROM's reset pull-up), SCL GPIO2, SDA 8, INT1 1, USB sense 3, battery 4;
  `sdkconfig.revc`, build dir `fw/build-c`. Board generator and router: `hardware/pcb/revc.py`.
- v1 is retired on v2 units: own partition table (`fw/partitions.csv`, two 1.9 MB OTA slots, no SPIFFS), so a v1 unit
  moves to v2 by one USB flash, not by v1 OTA. COM6's v1 flash backup: `%USERPROFILE%\hb-fw-backup\` (it holds v1
  WiFi credentials; keep it private).
- Bench console on COM6 (115200, DTR/RTS low): `prov`, `prov <key> <value>` (did user pass host ssid0 psk0),
  `prov erase`, `reboot`. It polls stdin through the default console VFS on purpose: the usb_serial_jtag *driver*
  storms its TX-empty interrupt when no host reads the logs (watchdog hang, 2026-11-26). Don't reinstall it.
- BLE is the product way in: the app's Add flow does `wifi.set` (tried before it is stored), then `claim`, then the
  signed `cfg`. New bonds only inside the pairing window (2 min after an unclaimed boot, or a 5 s button hold).
- The router sends a mood to every *other* circle member, so your own hearts stay "Queued" until another member's
  device exists. Bench delivery to COM6 by sending as the other user (scratch script, credentials from
  `%USERPROFILE%\hb-pki-backup`; API login returns the stored MQTT password, it does not rotate it).

- Out of hours (SLEEP) the beacon wakes hourly (`HB_CHECKIN_S`): quiet link, `state` stays `sleep` with the real
  `wake`, new `cfg` and `time` arrive, back to sleep; `wake_at`/`night`/`cmd_sleep` live in the RTC core (bump
  `RTC_MAGIC` in main.c whenever `hb_core_t` changes layout). The idle overlay is presence only (no streak ember).
- `hb_sim` (`fw/test/host/build/sim/hb_sim --port 7000 --did HB-000001`): the beacon's `hb_core` behind a line
  TCP protocol (`fw/sim/README.md`); `fw/sim/bridge.py` connects it to a broker. Use it instead of hardware for
  end-to-end runs; never write a separate beacon model.
- Server end to end without the home server: `wsl -d Ubuntu-20.04 -e bash deploy/e2e-local.sh` (WSL has apt
  Mosquitto 1.6.9, the same as the target; prints `SMOKE PASS`). Deploy steps: `deploy/RUNBOOK.md`.
- `fw/main/certs/` and `android/app/src/main/assets/hb_ca.pem` hold the **deployed** CA cert and config public key
  (public, no server IP inside). The test pair for host tests and `hb_sim` lives in `fw/test/certs/`.

## Broker and server

The Mosquitto broker runs on the user's home server (the bridge reaches it as `localhost`). It is **shared with
the water-tank sensor system**: broker changes go through the user, keep that system working, and prefer
`systemctl reload mosquitto` over a restart. Mosquitto 1.6.9; since 2026-11-23 it has
`/etc/mosquitto/conf.d/heart-queue.conf` = `queue_qos0_messages true`, so QoS 0 messages are queued for offline
persistent sessions (only the beacons use `cleanSession=false`). Rollback: remove that file and reload.

v2 never touches that shared broker: it runs its **own** Mosquitto 1.6.9 instance (`deploy/mosquitto-hb.conf`,
`/etc/mosquitto-hb/`, unit `hb-mosquitto`) with TLS 8883 and the router on loopback **1884** (1883 is taken), auth
via a server-written `password_file` (mosquitto_passwd 1.6 format) + `pattern` ACL. One `hb-server` process serves
the API (8443), admin (127.0.0.1:8444) and the router.

Deployed 2026-11-24 from `2d20277` (`deploy/RUNBOOK.md`). Server access from this PC: ssh alias `Home_Main_Server`
(key auth, passwordless `sudo -n`); the source tree it was installed from is `~/hb-src` there (re-run
`install.sh --apply <IP>` from a fresh `git archive HEAD server deploy` to update). The CA private key lives only on
the dev PC in `%USERPROFILE%\hb-pki-backup` with the smoke users' passwords. Router forwards 8883/8443 are live
(smoke.py passes from the office). Still to do: `age` for encrypted backups, Users: `aditya` (owns COM6's `HB-756268`), `bulbul` (owns
`HB-4F17E4` = MAC `A0:85:E3:4F:17:E4`, still on v1 0.0.9, not seen on the broker since at least 2026-10-28); app passwords in the same backup folder. The `health_dash` session knows the box (other services,
cron, pump rules); leave the shared `mosquitto`, `telegram_heart` and `mqtt-payload-log` alone.

## Bridge service (server)

`mqtt_to_telegram.sh` runs two loops: `mqtt_listener` (background, `mosquitto_sub` piped into `jq`) and
`telegram_poller` (foreground, `getUpdates` long-poll + 10 s sleep). Admin vs. regular users is decided by the
`USERS` map plus a hard-coded admin ID inside `mqtt_listener`; keep those consistent when editing.
Forwarding (repo version, 2026-11-24): non-admin users get "❤️ Miss you" only for real hearts (`MQTT_MSG_1`); the
admin gets every device message except routine `BATT_STATUS` (>= 3.5 V). `mosquitto_sub -R` skips the stale
retained message, which `telegram_heart-restart.timer` (daily at 00:00) otherwise replayed to Telegram every night.
Deployed on the server 2026-11-24 (backup `/usr/local/bin/mqtt_to_telegram.sh.bak-2026-11-24`). The deployed copy on the
server holds the
real token and IDs, so apply repo changes to it as a patch, never by overwriting the file. Known defects (bridge
is retired in v2): any Telegram user can send commands; if the broker restarts, `mosquitto_sub` exits but the
service stays active, so run `systemctl restart telegram_heart` after a broker restart.

Deploy (server needs `mosquitto-clients`, `jq`, `curl`):

```bash
sudo install -m 755 Telegram_server_service/usr/local/bin/mqtt_to_telegram.sh /usr/local/bin/
sudo install -m 644 Telegram_server_service/etc/systemd/system/telegram_heart.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now telegram_heart
journalctl -u telegram_heart -f
```

## Working agreements

- Work inline. Use subagents only when the work truly needs it (large, independent, context not already loaded),
  say why in one line first, and prefer one at a time.
- Telegram noise matters to the user: the bridge forwards device messages to Telegram, so the beacon publishes
  `Online` only on the first MQTT connect of a power-on / button boot (never on reconnects or scheduled wakes),
  `details` only on those boots or on request, and `BATT_STATUS` every 6 h plus once when the battery first goes
  low. Don't add new periodic publishes on the shared topic.

## Repo conventions

Feature branches (`feature/...`) merged into `main` via GitHub PRs. Commit messages are plain sentences with no
Co-Authored-By or Claude trailers. `Code/MQTT_Heart_Beacon.ino` is stored with CRLF; keep it CRLF (`unix2dos`) so
diffs stay small.
