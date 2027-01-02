"""ビルドした常駐プログラムを、模擬のマイクやレシーバーにつないで通しで確かめる (約 20 秒ずつ)。

先に ./build.sh でビルドしておく。./Tests/run.sh はビルドからまとめて行う。
Bluetooth の確認は音声を復号するので、liblc3 が必要。
"""
import hashlib
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import fixtures
from fixtures import LINUX, packets, reports

import dji_probe

BINARY = os.environ.get("DJI_VIBE_MIC", str(LINUX / "build/dji-vibe-mic"))
ADDRESS = "00:11:22:33:44:55"
PACES = {"fast": 400, "normal": 500, "relaxed": 650}
ACTIONS = ("dictate", "send", "undo")
DICTATE, SEND, UNDO = ACTIONS


def window(action, radio=True, pace="normal", order=ACTIONS):
    """その操作が光っている時間。src/gestures.hpp の Timing と同じ。"""
    slot = PACES[pace] + (350 if radio else 0)
    start = 550 + order.index(action) * (slot + 150)
    return start, start + slot


class Desk:
    """常駐プログラムの周りにあるものの代わり。Hyprland、音声入力、キー入力、PipeWire、Omarchy シェル。"""

    def __init__(self, test, bluetooth=True, reading=None):
        self.test = test
        self.folder = tempfile.TemporaryDirectory()
        self.root = root = Path(self.folder.name)
        self.window = {"address": "0x1", "class": "code"}
        self.monitor = {"solitaryBlockedBy": ["WINDOWED"]}
        self.layers = {"eDP-1": {"levels": {"2": [{"namespace": "omarchy-bar"}]}}}
        self.log, self.voxtype = root / "calls", root / "voxtype/state"
        self.state, self.config = root / "state/dji-vibe-mic/state.json", root / "config/dji-vibe-mic/config.toml"
        self.control = root / "dji-vibe-mic/control"
        self.statuses, self.orders, self.visible = [], [], False
        self.heard, self.closing = 0, False
        self.reading = reading or (lambda: True)
        self.env = dict(os.environ, XDG_CONFIG_HOME=f"{root}/config", XDG_STATE_HOME=f"{root}/state",
                        XDG_RUNTIME_DIR=str(root), HYPRLAND_INSTANCE_SIGNATURE="test",
                        PATH=f"{root}/bin:/usr/bin:/bin", DJI_VIBE_MIC_TEST_LINK=f"{root}/link",
                        DJI_VIBE_MIC_TEST_INPUTS=f"{root}/inputs")
        for folder in ("bin", "voxtype", "inputs/dev", "state/dji-vibe-mic", "config/dji-vibe-mic", "hypr/test"):
            (root / folder).mkdir(parents=True)
        self.log.write_text("")
        self.voxtype.write_text("idle")
        self.script("voxtype", f'echo "voxtype $*" >> {self.log}\n'
                    f'case $2 in start) echo recording;; *) echo idle;; esac > {self.voxtype}\n')
        self.script("wtype", f'echo "wtype $*" >> {self.log}\n')
        # 録音を読んでいるのが Voxtype だと、テスト機能に答える。レシーバーのマイクも 1 つ見せる。
        self.script("pactl", 'case "$*" in "load-module"*) echo 42;; '
                    '"list short modules") printf "42\\tmodule-pipe-source\\tsource_name=dji_vibe_mic file=x\\n";; '
                    '"list short sources") printf "7\\tdji_vibe_mic\\n";; '
                    '"list source-outputs") printf "#1\\n\\tSource: 7\\n\\tname = voxtype\\n";; '
                    '"list sources") printf "Source #5\\n\\tName: alsa_input.usb-DJI\\n\\tProperties:\\n'
                    '\\t\\tdevice.vendor.id = \\"0x2ca3\\"\\n\\t\\tdevice.bus = \\"usb\\"\\n";; esac\n')
        self.script("bluetoothctl", f'[ -e {root}/paired ] || exit 0\n'
                    f'case "$1" in devices) echo "Device {ADDRESS} DJI Mic Mini";; '
                    'info) printf "Connected: yes\\nBattery Percentage: 0x50 (80)\\n";; show) echo "Powered: yes";; esac\n')
        # レシーバーの音声。実物の parec と同じ速さで、無音でない音を流す。
        self.script("parec", f'echo "$$ $*" >> {root}/captures\n'
                    'while :; do printf "%0960d" 0; sleep 0.01; done\n')
        if bluetooth:
            (root / "paired").touch()
        self.link = socket.socket(socket.AF_UNIX)
        self.link.bind(f"{root}/link")
        self.link.listen()
        self.link.settimeout(8)
        self.hyprland = socket.socket(socket.AF_UNIX)
        self.hyprland.bind(f"{root}/hypr/test/.socket.sock")
        self.hyprland.listen()
        threading.Thread(target=self._hyprland, daemon=True).start()
        threading.Thread(target=self._listen, daemon=True).start()
        self.process = self.shell = None

    def script(self, name, body):
        path = self.root / "bin" / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    def _hyprland(self):
        while True:
            try:
                client, _ = self.hyprland.accept()
            except OSError:
                return
            with client:
                reply = {b"j/activewindow": self.window, b"j/monitors": [self.monitor],
                         b"j/layers": self.layers}[client.recv(100)]
                client.sendall(json.dumps(reply).encode())

    def _listen(self):
        """録音しているアプリの代わりに、仮想マイクを読む。"""
        fifo = self.root / "dji-vibe-mic/audio.fifo"
        while not fifo.exists() and not self.closing:
            time.sleep(0.02)
        if self.closing:
            return
        fd = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        while not self.closing:
            time.sleep(0.005)
            if self.reading():
                try:
                    self.heard += len(os.read(fd, 65536))
                except BlockingIOError:
                    pass
        os.close(fd)

    def start(self):
        self.output = open(self.root / "output", "w")
        self.process = subprocess.Popen([BINARY, "run"], env=self.env, stdout=self.output, stderr=subprocess.STDOUT)
        for _ in range(100):
            try:
                self.ask("status")
                break
            except OSError:
                time.sleep(0.05)
        # Omarchy シェルのプラグインの代わり。選択バーを出した、消したと答える。
        self.shell = socket.socket(socket.AF_UNIX)
        self.shell.connect(str(self.control))
        self.shell.sendall(b'{"command": "watch"}\n')

        def answer():
            try:
                for line in self.shell.makefile():
                    order = json.loads(line)
                    if "status" in order:
                        self.statuses.append(order["status"])
                    elif order.keys() & {"show", "message", "hide"}:
                        self.orders.append(order)
                        self.visible = "show" in order
                        self.shell.sendall(json.dumps({"shown": "hide" not in order}).encode() + b"\n")
            except OSError:
                pass
        threading.Thread(target=answer, daemon=True).start()

    def ask(self, command, **arguments):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(3)
            s.connect(str(self.control))
            s.sendall(json.dumps({"command": command} | arguments).encode() + b"\n")
            with s.makefile() as reply:
                return json.loads(reply.readline())

    def calls(self):
        return self.log.read_text().splitlines()

    def saved(self):
        return json.loads(self.state.read_text())

    def calibrate(self, delay, salt=None):
        """調整済みの記録を置く。アドレスそのものは保存されないので、同じ計算で項目名を作る。"""
        saved = self.saved() if salt is None else {"salt": salt}
        digest = hashlib.sha256((saved["salt"] + ADDRESS).encode()).hexdigest()[:24]
        temporary = self.state.with_suffix(".new")
        temporary.write_text(json.dumps(saved | {f"delay.normal.{digest}": delay}))
        temporary.replace(self.state)

    def output_text(self):
        return (self.root / "output").read_text()

    def close(self):
        """終了の合図で、後片付けをして終わることも確かめる。"""
        self.closing = True
        if self.process:
            self.process.send_signal(signal.SIGTERM)
            try:
                code = self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
                code = "終わりません"
            self.output.close()
            if code != 0:
                sys.stderr.write(self.output_text())
            self.test.assertEqual(code, 0)
            self.test.assertFalse(self.control.exists())
        for s in (self.shell, self.link, self.hyprland):
            if s:
                s.close()
        self.folder.cleanup()


class ServiceTest(unittest.TestCase):
    def scenario(self, steps, calibrated=False):
        """模擬マイクを Bluetooth の代わりにつなぎ、実機と同じ 110 ms ごとの報告を流す。"""
        try:
            voice = fixtures.sine()
        except unittest.SkipTest:
            raise
        desk = Desk(self)
        if calibrated:
            desk.calibrate(330, salt="0123456789abcdef")
        delay = [330 if calibrated else 550]
        sent, clock, mic = [0], [0.0], [None]

        def connect():
            mic[0], _ = desk.link.accept()
            clock[0] = time.monotonic()

        def play(bits):
            for bit in bits:
                # 通し番号と音がつながるよう、位置をずらして 1 報告ずつ作る。
                base = sent[0]
                data = bytearray(packets(reports(bit), group=1, voice=lambda i: voice(base + i)))
                for i in range(22):
                    data[132 * i + 15] = (base + i) & 255
                sent[0] += 22
                clock[0] += 0.11
                time.sleep(max(0, clock[0] - time.monotonic()))
                mic[0].sendall(data)

        def choose(action):
            low, high = window(action)
            n = round(((low + high) / 2 + delay[0]) / 110)
            play("1" + "0" * (n - 1) + "1000" + "000")

        def calls():
            play("00")  # 待つ間も報告を続ける。途切れると静かな時間の確認からやり直しになる
            return desk.calls()

        def ask(command, **arguments):
            """依頼は受信の合間に処理されるので、返事を待つ間も報告を続ける。"""
            replies = []
            worker = threading.Thread(target=lambda: replies.append(desk.ask(command, **arguments)))
            worker.start()
            while worker.is_alive():
                if mic[0]:
                    play("0")
                else:
                    time.sleep(0.05)
            self.assertNotIn("error", *replies)
            reply, = replies
            return reply

        try:
            desk.start()
            connect()
            # 二重には起動しない。
            second = subprocess.run([BINARY, "run"], env=desk.env, capture_output=True, text=True, timeout=10)
            self.assertEqual((second.returncode, second.stderr.strip()), (1, "すでに動いています"))
            clock[0] = time.monotonic()
            steps(SimpleNamespace(**locals()))
        except BaseException:
            sys.stderr.write(desk.output_text())
            raise
        finally:
            if mic[0]:
                mic[0].close()
            desk.close()

    def test_actions(self):
        def steps(s):
            play, choose, calls, ask, desk, delay = s.play, s.choose, s.calls, s.ask, s.desk, s.delay
            play("0" * 11)
            self.assertEqual(ask("status")["state"], "uncalibrated")
            # 初めて押すと、何も実行せずに調整が始まる。
            play("1000")
            self.assertEqual(ask("status")["state"], "calibrating")
            ask("cancel")
            # 調整前は、試し押しだけができる。
            ask("practice", on=True)
            play("0" * 11)
            choose(SEND)
            self.assertEqual(ask("status")["last"], "試し押し: 送信")
            ask("practice", on=False)
            self.assertEqual(calls(), [])
            # 調整済みにする。設定を書き換えると、新しい時刻表で判定し直す。
            desk.calibrate(330)
            delay[0] = 330
            desk.config.write_text("gain_db = 5\n")
            play("0" * 24)
            status = ask("status")
            self.assertEqual((status["state"], status["delay"]), ("ready", 330))
            choose(DICTATE)
            self.assertEqual(calls(), ["voxtype record start"])
            play("0" * 6 + "1000" + "0" * 5)
            self.assertEqual(calls()[1:], ["voxtype record stop"])
            choose(SEND)
            self.assertEqual(calls()[2:], ["wtype -k Return"])
            desk.window["class"] = "Alacritty"
            choose(UNDO)
            self.assertEqual(calls()[3:], ["wtype -M ctrl -k underscore -m ctrl"])
            # Omarchy メニューなどが開いていたら、キーを横取りされるので送らない。
            desk.layers["eDP-1"]["levels"]["3"] = [{"namespace": "omarchy-menu"}]
            choose(SEND)
            self.assertEqual(calls()[4:], [])
            self.assertEqual(ask("status")["last"], "送信: メニューやパネルを閉じてください")
            desk.layers["eDP-1"]["levels"].clear()
            # 選んでいる間にウィンドウが変わったら送らない。
            play("1000")
            desk.window["address"] = "0x2"
            play("0" * (round((sum(window(SEND)) / 2 + 330) / 110) - 4) + "1000000")
            self.assertEqual(calls()[4:], [])
            # 画面ロック中は何もしない。
            desk.monitor["solitaryBlockedBy"] = ["LOCK"]
            choose(SEND)
            self.assertEqual(calls()[4:], [])
            desk.monitor["solitaryBlockedBy"] = None
            play("0" * 11)
            choose(SEND)
            self.assertEqual(calls()[4:], ["wtype -k Return"])
        self.scenario(steps)

    def test_modes(self):
        def steps(s):
            play, calls, ask, desk, mic, sent = s.play, s.calls, s.ask, s.desk, s.mic, s.sent
            play("0" * 11)
            self.assertEqual(ask("status")["state"], "ready")
            # 録音しているアプリがある間は、届いた音声をすべて復号して仮想マイクへ流す。
            before = desk.heard, sent[0]
            play("0" * 20)
            self.assertAlmostEqual(desk.heard - before[0], (sent[0] - before[1]) * 480, delta=3 * 22 * 480)
            self.assertGreater(ask("status")["level"], 0.5)
            # 音が届くかのテストは、文字を入力せずに取り消す。
            ask("test")
            for _ in range(40):  # 終わるまでの時間は、機械の混み具合で変わる
                play("0" * 3)
                if not ask("status")["last"].startswith("テスト中"):
                    break
            self.assertEqual(ask("status")["last"], "音声入力をテスト: 成功")
            self.assertEqual(calls(), ["voxtype record start", "voxtype record cancel"])
            # 音声入力のみのモードでは、1 回押すだけで始まり、もう 1 回で止まる。
            desk.config.write_text("dictation_only = true\n")
            play("0" * 10)
            play("0" * 11 + "1000" + "0" * 6)
            self.assertEqual(calls()[2:], ["voxtype record start"])
            play("1000")
            self.assertEqual(calls()[3:], ["voxtype record stop"])
            self.assertFalse(any("show" in order for order in desk.orders))  # 選択バーは一度も出ない
            # 一時停止するとつながりを切り、再開するとつなぎ直す。
            self.assertEqual(desk.ask("pause"), {"ok": True})
            time.sleep(0.3)
            mic[0].close()
            mic[0] = None
            status = ask("status")
            self.assertEqual((status["state"], status["paused"]), ("paused", True))
            self.assertIs(desk.saved()["paused"], True)
            self.assertIn("error", desk.ask("set"))
            desk.config.write_text('pace = "?"\n')
            ask("resume")
            s.connect()
            play("0" * 11)
            status = ask("status")
            self.assertEqual((status["state"], status["battery"]), ("ready", 80))
            self.assertIn("pace", status["warning"])
            self.assertEqual(desk.statuses[-1]["state"], "ready")  # バーにも届いている
            # 状態の表示に、マイクのアドレスは含めない。
            shown = subprocess.run([BINARY, "status"], env=desk.env, capture_output=True, text=True, timeout=5)
            self.assertIn("状態: Bluetooth 接続済み", shown.stdout)
            self.assertIn("調整: 調整済み (330 ms)", shown.stdout)
            self.assertNotIn(ADDRESS, shown.stdout + desk.state.read_text())
            listed = subprocess.run([BINARY, "devices"], env=desk.env, capture_output=True, text=True, timeout=5)
            self.assertEqual(listed.stdout.strip(), f"{ADDRESS}  DJI Mic Mini")
        self.scenario(steps, calibrated=True)

    def test_receiver(self):
        """USB レシーバー。ボタンは押した、離したの変化だけが届き、調整は要らない。"""
        desk = Desk(self, bluetooth=False)
        desk.reading = lambda: desk.voxtype.read_text().strip() == "recording"
        inputs, node = desk.root / "inputs", [None]
        os.mkfifo(inputs / "dev/event9")

        def plug():
            node[0] = os.open(inputs / "dev/event9", os.O_RDWR)
            base = inputs / "event9/device"
            (base / "id").mkdir(parents=True)
            (base / "capabilities").mkdir()
            for file, text in (("id/vendor", "2ca3"), ("id/product", "4011"), ("id/bustype", "0003"),
                               ("name", "DJI Mic Mini Consumer Control"),
                               ("capabilities/key", "3 0 0 0 c000000000000 0")):
                (base / file).write_text(text + "\n")

        def unplug():
            for path in sorted((inputs / "event9").rglob("*"), reverse=True):
                path.rmdir() if path.is_dir() else path.unlink()
            (inputs / "event9").rmdir()
            os.close(node[0])

        def press(hold=0.08, key=115):
            for value, wait in ((1, hold), (0, 0)):
                at = time.monotonic()
                os.write(node[0], struct.pack("llHHi", int(at), int(at % 1 * 1e6), 1, key, value))
                time.sleep(wait)

        def choose(action):
            low, high = window(action, radio=False)
            press()
            time.sleep((low + high) / 2000 - 0.08)
            press(key=114)  # 音量を下げる方のキーとして届いても同じ
            time.sleep(0.45)

        def wait_for(link):
            for _ in range(80):
                if desk.ask("status")["link"] == link:
                    break
                time.sleep(0.1)
            self.assertEqual(desk.ask("status")["link"], link)

        calls, status = desk.calls, lambda: desk.ask("status")
        try:
            plug()
            desk.start()
            wait_for("receiver")
            # 調整なしで、すぐに使える。
            self.assertEqual((status()["state"], status()["text"], status()["device"]),
                             ("ready", "レシーバー接続済み", "DJI Mic Mini レシーバー"))
            self.assertIn("error", desk.ask("calibrate"))
            time.sleep(1.1)  # つないだ直後は、静かな時間を待つ
            choose(SEND)
            self.assertEqual(calls(), ["wtype -k Return"])
            # 1 つが光る時間は Bluetooth より短い。
            shown = next(order for order in desk.orders if "show" in order)
            self.assertEqual(shown["slots"][1], ["send", "送信", 1200, 1700])
            choose(DICTATE)
            self.assertEqual(calls()[1:], ["voxtype record start"])
            time.sleep(0.6)
            # 録音中だけ、レシーバーの音声を読んで仮想マイクへ流す。
            pid, device = (desk.root / "captures").read_text().split()[:2]
            self.assertEqual(device, "--device=alsa_input.usb-DJI")
            self.assertGreater(desk.heard, 4096 + 9600)
            self.assertGreater(status()["level"], 0)
            press()  # 音声入力中は、1 回押すだけで止まる
            time.sleep(0.8)
            self.assertEqual(calls()[2:], ["voxtype record stop"])
            self.assertFalse(Path(f"/proc/{pid}/cmdline").exists())  # 読むのをやめている
            # 1 回押しただけなら、何もせずに消える。
            press()
            time.sleep(0.2)
            self.assertTrue(desk.visible)
            time.sleep(window(UNDO, radio=False)[1] / 1000 + 0.3)
            self.assertEqual(calls()[3:], [])
            self.assertFalse(desk.visible)
            choose(UNDO)
            self.assertEqual(calls()[3:], ["wtype -M ctrl -k z -m ctrl"])
            # 長押しは受け付けない。
            press(hold=0.9)
            time.sleep(0.3)
            self.assertFalse(desk.visible)
            # 抜くと未接続になり、挿し直すと戻る。
            unplug()
            wait_for("")
            plug()
            wait_for("receiver")
            self.assertEqual(len(calls()), 4)
        except BaseException:
            sys.stderr.write(desk.output_text())
            raise
        finally:
            desk.close()


class ProbeTest(unittest.TestCase):
    """実機の確認に使う dji_probe.py も、同じ形のデータを読める。"""

    def test_probe(self):
        seen = []
        probe = dji_probe.Radio(seen.append, lambda _: None)
        probe.feed(packets(reports("010")))
        self.assertEqual(seen, [False, True, False])
        record = b"\x09\x00\x04" + bytes.fromhex("350c35031901003505190003080c")
        body = bytes([0x35, len(record) + 2, 0x35, len(record)]) + record
        self.assertEqual(dji_probe.rfcomm_channels(body), [12])


if __name__ == "__main__":
    unittest.main()
