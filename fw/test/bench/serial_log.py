"""Read COM6 without resetting it (DTR/RTS deasserted), optionally type lines, stream it with IPs masked.

usage: python -I -u serial_log.py COM6 <seconds> [line to send ...]
Only ever COM6 (the bench beacon); refuses any other port. Survives the port vanishing (reset, deep sleep).
"""
import re
import sys
import time

import serial

port, secs = sys.argv[1], float(sys.argv[2])
if port.upper() != "COM6":
    sys.exit("only COM6")
ip = re.compile(r"\b\d{1,3}(\.\d{1,3}){3}\b")
esc = re.compile(r"\x1b\[[0-9;]*m")
end = time.time() + secs
sent = False
line = ""
while time.time() < end:
    s = serial.Serial()
    s.port, s.baudrate, s.timeout = port, 115200, 0.2
    s.dtr = s.rts = False
    try:
        s.open()
    except serial.SerialException:
        time.sleep(0.3)
        continue
    if not sent:
        for cmd in sys.argv[3:]:
            time.sleep(0.3)
            s.write(cmd.encode() + b"\r\n")
        sent = True
    try:
        while time.time() < end:
            line += s.read(4096).decode("utf-8", "replace")
            *done, line = line.split("\n")
            for d in done:
                sys.stdout.write(ip.sub("<ip>", esc.sub("", d)) + "\n")
            sys.stdout.flush()
    except serial.SerialException:
        sys.stdout.write("[port gone]\n")
    finally:
        s.close()
sys.stdout.write(ip.sub("<ip>", esc.sub("", line)))
