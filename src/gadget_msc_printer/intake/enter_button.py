#!/usr/bin/env python3
"""Read physical Enter edges and notify the ready-state terminal without replay."""
import argparse
import fcntl
import json
import logging
import os
from pathlib import Path
import select
import signal
import socket
import struct
import time

EVENT = struct.Struct("llHHI")
KEYS = {28, 96}
EVIOCGRAB = 0x40044590
EVIOCGKEY = 0x80604518
EVIOCSCLOCKID = 0x400445A0
STOP = False


class EnterState:
    def __init__(self):
        self.down = set()
        self.count = 0
        self.repeats = 0
        self.last_press = None

    def update(self, code, value):
        if code not in KEYS:
            return False
        if value == 0:
            self.down.discard(code)
        elif value == 2:
            self.repeats += 1
        elif value == 1 and code not in self.down:
            self.down.add(code)
            self.count += 1
            self.last_press = time.time()
            return True
        return False

    def synchronize(self, bitmap):
        self.down = {code for code in KEYS if bitmap[code // 8] & (1 << (code % 8))}


def publish(path, state, connection, device, error=""):
    payload = dict(connection=connection, device=device, pressed=bool(state.down),
                   confirmation_count=state.count, ignored_repeats=state.repeats,
                   last_press_at=state.last_press, updated_at=time.time(),
                   error=error, action="physical_confirmation")
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o644)
    os.replace(temporary, path)


def request_stop(*_):
    global STOP
    STOP = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", default="/dev/input/by-id/usb-514c_USB_Composite_Device_8545124150344C36-if01-event-kbd")
    parser.add_argument("--status", type=Path, default=Path("/run/rv1126b-gateway/button.json"))
    parser.add_argument("--no-grab", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, request_stop)
    args.status.parent.mkdir(parents=True, exist_ok=True)
    state = EnterState()
    last_error = None
    while not STOP:
        fd = None
        try:
            fd = os.open(args.device, os.O_RDONLY | os.O_NONBLOCK)
            fcntl.ioctl(fd, EVIOCSCLOCKID, struct.pack('i', time.CLOCK_MONOTONIC))
            if not args.no_grab:
                fcntl.ioctl(fd, EVIOCGRAB, 1)
            bitmap = bytearray(96)
            fcntl.ioctl(fd, EVIOCGKEY, bitmap, True)
            state.synchronize(bitmap)
            logging.info("button connected device=%s grabbed=%s", args.device, not args.no_grab)
            last_error = None
            dropped = False
            pending = b""
            while not STOP:
                publish(args.status, state, "connected", args.device)
                ready, _, _ = select.select([fd], [], [], 0.5)
                if not ready:
                    continue
                data = os.read(fd, EVENT.size * 64)
                if not data:
                    raise OSError("device disconnected")
                pending += data
                while len(pending) >= EVENT.size:
                    seconds, micros, typ, code, value = EVENT.unpack(pending[:EVENT.size])
                    pending = pending[EVENT.size:]
                    if typ == 0 and code == 3:
                        dropped = True
                    elif dropped:
                        if typ == 0 and code == 0:
                            fcntl.ioctl(fd, EVIOCGKEY, bitmap, True)
                            state.synchronize(bitmap)
                            dropped = False
                    elif typ == 1 and state.update(code, value):
                        logging.info("confirmation count=%d key=%d", state.count, code)
                        # Deliver only this physical edge. No retry/replay: a key
                        # pressed before readiness must never arm a later capture.
                        try:
                            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as message:
                                message.settimeout(.1)
                                message.sendto(json.dumps(dict(pressed_at=seconds+micros/1000000,
                                    sequence=time.monotonic_ns())).encode(), '/run/rv1126b-gateway/button.sock')
                        except OSError:
                            logging.info("confirmation ignored: terminal unavailable")
                publish(args.status, state, "connected", args.device)
        except OSError as error:
            state.down.clear()
            message = str(error)
            if message != last_error:
                logging.warning("button unavailable: %s", message)
                last_error = message
            publish(args.status, state, "disconnected", args.device, message)
        finally:
            if fd is not None:
                os.close(fd)
        if not STOP:
            for _ in range(10):
                if STOP:
                    break
                time.sleep(0.1)
    state.down.clear()
    publish(args.status, state, "stopped", args.device)


if __name__ == "__main__":
    main()
