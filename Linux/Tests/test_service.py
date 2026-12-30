"""模擬マイクから Voxtype とキー入力までを、実際の時間で通しで確かめる (約 25 秒)。"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

folder = tempfile.TemporaryDirectory()
ROOT = Path(folder.name)
os.environ["XDG_RUNTIME_DIR"] = folder.name
os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = "test"
os.environ["PATH"] = f"{ROOT}/bin:/usr/bin:/bin"

from fixtures import packets, reports  # noqa: E402

from dji_vibe_mic.__main__ import Host, Screen, now, session  # noqa: E402
from dji_vibe_mic.config import KEYS  # noqa: E402
from dji_vibe_mic.gestures import DICTATE, SEND, UNDO, Interaction, Timing  # noqa: E402

STUB_SCREEN = """
import json, sys
for line in sys.stdin:
    print("hidden" if "hide" in json.loads(line) else "shown", flush=True)
"""
WINDOW = {"address": "0x1", "class": "code"}


def script(name, body):
    path = ROOT / "bin" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


def hyprland():
    path = ROOT / "hypr/test/.socket.sock"
    path.parent.mkdir(parents=True)
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.listen()

    def answer():
        while True:
            client, _ = server.accept()
            with client:
                assert client.recv(100) == b"j/activewindow"
                client.sendall(json.dumps(WINDOW).encode())
    threading.Thread(target=answer, daemon=True).start()


class ServiceTest(unittest.TestCase):
    def test_whole_path(self):
        log = ROOT / "calls"
        log.touch()
        (ROOT / "voxtype").mkdir()
        state = ROOT / "voxtype/state"
        state.write_text("idle")
        script("voxtype", f'echo "voxtype $*" >> {log}\n'
               f'case $2 in start) echo recording;; *) echo idle;; esac > {state}\n')
        script("wtype", f'echo "wtype $*" >> {log}\n')
        hyprland()

        class Settings:
            calibrated, keys = True, KEYS

        screen = Screen((sys.executable, "-c", STUB_SCREEN))
        screen.ensure()
        host = Host(Settings, screen)
        timing = Timing()
        mic, ours = socket.socketpair()
        done, sent = [False], [0]
        voice = []
        thread = threading.Thread(target=session, args=(
            lambda: ours if ours.fileno() >= 0 else None, Interaction(host, timing, now),
            lambda n, _: voice.append(n), lambda: done[0], lambda _: time.sleep(0.05)))
        thread.start()
        clock = [time.monotonic()]

        def play(bits):
            for bit in bits:
                # 通し番号が続くよう、位置をずらして 1 報告ずつ作る。
                base = sent[0]
                data = bytearray(packets(reports(bit), group=1))
                for i in range(22):
                    data[132 * i + 15] = (base + i) & 255
                sent[0] += 22
                clock[0] += 0.11
                time.sleep(max(0, clock[0] - time.monotonic()))
                mic.sendall(data)

        def choose(action):
            low, high = timing.window(action)
            n = round(((low + high) / 2 + timing.delay) / 110)
            play("1" + "0" * (n - 1) + "1000" + "000")

        def calls():
            time.sleep(0.2)
            clock[0] = time.monotonic()
            return log.read_text().splitlines()

        try:
            play("0" * 11)
            choose(DICTATE)
            self.assertEqual(calls(), ["voxtype record start"])
            play("0" * 6 + "1000" + "0" * 5)
            self.assertEqual(calls()[1:], ["voxtype record stop"])
            choose(SEND)
            self.assertEqual(calls()[2:], ["wtype -k Return"])
            WINDOW["class"] = "Alacritty"
            choose(UNDO)
            self.assertEqual(calls()[3:], ["wtype -M ctrl -k underscore -m ctrl"])
            # 選んでいる間にウィンドウが変わったら送らない。
            play("1000")
            WINDOW["address"] = "0x2"
            play("0" * (round((sum(timing.window(SEND)) / 2 + timing.delay) / 110) - 4) + "1000000")
            self.assertEqual(calls()[4:], [])
            Settings.calibrated = False
            choose(SEND)
            self.assertEqual(calls()[4:], [])
            self.assertEqual(len(voice), sent[0])
        finally:
            done[0] = True
            mic.close()
            thread.join(5)
            screen.close()
        self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
