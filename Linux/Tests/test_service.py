"""模擬マイクから Voxtype とキー入力までを、実際の時間で通しで確かめる (約 20 秒ずつ)。"""
import errno
import json
import os
import queue
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

folder = tempfile.TemporaryDirectory()
ROOT = Path(folder.name)
os.environ["XDG_CONFIG_HOME"] = folder.name
os.environ["XDG_RUNTIME_DIR"] = folder.name
os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = "test"
os.environ["PATH"] = f"{ROOT}/bin:/usr/bin:/bin"

from fixtures import packets, reports  # noqa: E402

from dji_vibe_mic import control  # noqa: E402
from dji_vibe_mic.__main__ import describe  # noqa: E402
from dji_vibe_mic.config import Config  # noqa: E402
from dji_vibe_mic.gestures import DICTATE, SEND, UNDO  # noqa: E402
from dji_vibe_mic.service import Service, Shell  # noqa: E402

ADDRESS = "00:11:22:33:44:55"
WINDOW = {"address": "0x1", "class": "code"}
MONITOR = {"solitaryBlockedBy": ["WINDOWED"]}
LAYERS = {"eDP-1": {"levels": {"2": [{"namespace": "omarchy-bar"}]}}}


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
                reply = {b"j/activewindow": WINDOW, b"j/monitors": [MONITOR],
                         b"j/layers": LAYERS}[client.recv(100)]
                client.sendall(json.dumps(reply).encode())
    threading.Thread(target=answer, daemon=True).start()


hyprland()


def shell(statuses):
    """Omarchy シェルのプラグインの代わり。選択バーを出した、消したと答える。"""
    client = socket.socket(socket.AF_UNIX)
    client.connect(str(control.PATH))
    client.sendall(b'{"command": "watch"}\n')

    def answer():
        for line in client.makefile():
            order = json.loads(line)
            if "status" in order:
                statuses.append(order["status"])
            elif order.keys() & {"show", "message", "hide"}:
                client.sendall(json.dumps({"shown": "hide" not in order}).encode() + b"\n")
    threading.Thread(target=answer, daemon=True).start()


class Microphone:
    """仮想マイクの代わり。pactl は使わない。"""
    ready, reading, failures = True, True, 0

    def __init__(self): self.written = 0
    def ensure(self): return True
    def check(self): pass
    def wanted(self): return True
    def write(self, pcm): self.written += 1
    def close(self): pass


class Decoder:
    def decode(self, sequence, payload): return b"\x00\x10" * 240
    def set_gain(self, gain_db): pass


class ServiceTest(unittest.TestCase):
    def scenario(self, steps):
        log = ROOT / "calls"
        log.write_text("")
        (ROOT / "voxtype").mkdir(exist_ok=True)
        for name in ("config.toml", "state.json"):
            (ROOT / name).unlink(missing_ok=True)
        state = ROOT / "voxtype/state"
        state.write_text("idle")
        script("voxtype", f'echo "voxtype $*" >> {log}\n'
               f'case $2 in start) echo recording;; *) echo idle;; esac > {state}\n')
        script("wtype", f'echo "wtype $*" >> {log}\n')

        # 録音を読んでいるのが Voxtype だと、テスト機能に答える。
        script("pactl", 'case "$*" in "list short sources") printf "7\\tdji_vibe_mic\\n";; '
               '"list source-outputs") printf "#1\\n\\tSource: 7\\n\\tname = voxtype\\n";; esac\n')

        config = Config(ROOT / "config.toml", ROOT / "state.json")
        links = [socket.socketpair() for _ in range(2)]
        waiting = [ours for _, ours in links]
        microphone, sent = Microphone(), [0]
        service = Service(config, Shell(), Decoder(), microphone,
                          devices=lambda: [(ADDRESS, "DJI Mic Mini", bool(waiting), 80)],
                          receivers=lambda: [],
                          connect=lambda address: waiting.pop(0))
        server = control.listen(service.handle, service.watch)
        statuses = []
        shell(statuses)
        self.assertIsNone(control.listen(service.handle))  # 二重には起動しない
        thread = threading.Thread(target=service.run)
        thread.start()
        mic = [links[0][0]]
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
                mic[0].sendall(data)

        def choose(action):
            timing = config.timing
            low, high = timing.window(action)
            n = round(((low + high) / 2 + timing.delay) / 110)
            play("1" + "0" * (n - 1) + "1000" + "000")

        def calls():
            play("00")  # 待つ間も報告を続ける。途切れると静かな時間の確認からやり直しになる
            return log.read_text().splitlines()

        def ask(command, **arguments):
            replies = []
            worker = threading.Thread(
                target=lambda: replies.append(control.ask(command, **arguments)))
            worker.start()
            while worker.is_alive() and service.connected:
                play("0")
            worker.join()
            self.assertNotIn("error", *replies)
            reply, = replies
            return reply

        try:
            steps(SimpleNamespace(**locals()))
        finally:
            service.stop()
            server.shutdown(socket.SHUT_RDWR)  # 待ち受け中の accept も終わらせる
            server.close()
            for ends in links:
                ends[0].close()
            thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_receiver(self):
        """USB レシーバー。ボタンは押した、離したの変化だけが届き、調整は要らない。"""
        log = ROOT / "calls"
        log.write_text("")
        (ROOT / "voxtype").mkdir(exist_ok=True)
        for name in ("config.toml", "state.json"):
            (ROOT / name).unlink(missing_ok=True)
        state = ROOT / "voxtype/state"
        state.write_text("idle")
        script("voxtype", f'echo "voxtype $*" >> {log}\n'
               f'case $2 in start) echo recording;; *) echo idle;; esac > {state}\n')
        script("wtype", f'echo "wtype $*" >> {log}\n')
        WINDOW["class"] = "code"
        edges, plugged, captures = queue.Queue(), [True], []

        class Buttons:
            def __init__(self, path): self.path = path
            def close(self): pass

            def read(self, timeout):
                if not plugged[0]:
                    raise OSError(errno.ENODEV, "No such device")
                try:
                    return [edges.get(timeout=timeout)]
                except queue.Empty:
                    return []

        class Capture:
            def __init__(self, source): captures.append(source)
            def read(self): return b"\x00\x10" * 480
            def close(self): captures.append("closed")

        microphone = Microphone()
        microphone.wanted = lambda: state.read_text().strip() == "recording"
        config = Config(ROOT / "config.toml", ROOT / "state.json")
        service = Service(config, Shell(), None, microphone, devices=lambda: [],
                          receivers=lambda: [("/dev/input/event9", "DJI Mic Mini レシーバー", True)] * plugged[0],
                          buttons=Buttons, source=lambda: "alsa_input.usb-DJI", capture=Capture)
        server = control.listen(service.handle, service.watch)
        statuses = []
        shell(statuses)
        thread = threading.Thread(target=service.run)
        thread.start()
        clock = lambda: int(time.monotonic() * 1000)
        calls = lambda: log.read_text().splitlines()

        def press(hold=0.08):
            edges.put((True, clock()))
            time.sleep(hold)
            edges.put((False, clock()))

        def choose(action):
            low, high = service.interaction.timing.window(action)
            press()
            time.sleep((low + high) / 2000 - 0.08)
            press()
            time.sleep(0.45)

        def status():
            return control.ask("status")

        try:
            for _ in range(40):
                if status()["link"] == "receiver":
                    break
                time.sleep(0.1)
            # 調整なしで、すぐに使える。1 つが光る時間は Bluetooth より短い。
            self.assertEqual((status()["state"], status()["text"]), ("ready", "レシーバー接続済み"))
            self.assertEqual(service.interaction.timing.window(SEND), (1200, 1700))
            self.assertIn("error", control.ask("calibrate"))
            time.sleep(1.1)  # つないだ直後は、静かな時間を待つ
            choose(SEND)
            self.assertEqual(calls(), ["wtype -k Return"])
            choose(DICTATE)
            self.assertEqual(calls()[1:], ["voxtype record start"])
            time.sleep(0.3)
            self.assertEqual(captures, ["alsa_input.usb-DJI"])  # 録音中だけレシーバーの音声を読む
            self.assertGreater(microphone.written, 5)
            self.assertGreater(status()["level"], 0)
            time.sleep(0.3)
            press()  # 音声入力中は、1 回押すだけで止まる
            time.sleep(0.5)
            self.assertEqual(calls()[2:], ["voxtype record stop"])
            self.assertEqual(captures[1:], ["closed"])
            # 1 回押しただけなら、何もせずに消える。
            press()
            time.sleep(service.interaction.timing.duration / 1000 + 0.3)
            self.assertEqual(calls()[3:], [])
            self.assertFalse(service.screen.visible)
            choose(UNDO)
            self.assertEqual(calls()[3:], ["wtype -M ctrl -k z -m ctrl"])
            # 長押しは受け付けない。
            press(hold=0.9)
            time.sleep(0.3)
            self.assertFalse(service.screen.visible)
            # 抜くと未接続になり、挿し直すと戻る。
            plugged[0] = False
            for _ in range(40):
                if status()["link"] == "":
                    break
                time.sleep(0.1)
            self.assertEqual(status()["link"], "")
            plugged[0] = True
            for _ in range(60):
                if status()["link"] == "receiver":
                    break
                time.sleep(0.1)
            self.assertEqual(status()["link"], "receiver")
        finally:
            service.stop()
            server.shutdown(socket.SHUT_RDWR)
            server.close()
            thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_actions(self):
        def steps(s):
            play, choose, calls = s.play, s.choose, s.calls
            ask, config, service = s.ask, s.config, s.service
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
            config.save_delay(330)
            service.orders.put({"command": "cancel"})
            service._rebuild()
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
            # Omarchy メニューなどが開いていたら、キーを横取りされるので送らない。
            LAYERS["eDP-1"]["levels"]["3"] = [{"namespace": "omarchy-menu"}]
            choose(SEND)
            self.assertEqual(calls()[4:], [])
            LAYERS["eDP-1"]["levels"].clear()
            # 選んでいる間にウィンドウが変わったら送らない。
            play("1000")
            WINDOW["address"] = "0x2"
            play("0" * (round((sum(config.timing.window(SEND)) / 2 + 330) / 110) - 4) + "1000000")
            self.assertEqual(calls()[4:], [])
            # 画面ロック中は何もしない。
            MONITOR["solitaryBlockedBy"] = ["LOCK"]
            choose(SEND)
            self.assertEqual(calls()[4:], [])
            MONITOR["solitaryBlockedBy"] = None
        self.scenario(steps)

    def test_modes(self):
        def steps(s):
            play, calls, ask, config = s.play, s.calls, s.ask, s.config
            microphone, sent, mic, links, clock = s.microphone, s.sent, s.mic, s.links, s.clock
            statuses = s.statuses
            config.address = ADDRESS
            config.save_delay(330)
            play("0" * 11)
            # 音が届くかのテストは、文字を入力せずに取り消す。
            ask("test")
            for _ in range(40):  # 終わるまでの時間は、機械の混み具合で変わる
                play("0" * 3)
                if not ask("status")["last"].startswith("テスト中"):
                    break
            self.assertEqual(ask("status")["last"], "音声入力をテスト: 成功")
            self.assertEqual(calls(), ["voxtype record start", "voxtype record cancel"])
            # 音声入力のみのモードでは、1 回押すだけで始まり、もう 1 回で止まる。
            path = ROOT / "config.toml"
            path.write_text("dictation_only = true\n")
            play("0" * 10)
            play("0" * 11 + "1000" + "0" * 6)
            self.assertEqual(calls()[2:], ["voxtype record start"])
            play("1000")
            self.assertEqual(calls()[3:], ["voxtype record stop"])
            self.assertAlmostEqual(microphone.written, sent[0], delta=22)  # 最後の 1 報告は届く途中
            # 一時停止するとつながりを切り、再開するとつなぎ直す。
            self.assertEqual(control.ask("pause"), {"ok": True})
            time.sleep(0.3)
            status = ask("status")
            self.assertEqual((status["state"], status["paused"]), ("paused", True))
            self.assertTrue(Config(ROOT / "config.toml", ROOT / "state.json").paused)
            self.assertIn("error", control.ask("set"))
            path.write_text('pace = "?"\n')
            mic[0].close()
            mic[0] = links[1][0]
            ask("resume")
            time.sleep(1.2)
            clock[0] = time.monotonic()
            play("0" * 11)
            status = ask("status")
            self.assertEqual((status["state"], status["battery"]), ("ready", 80))
            self.assertIn("pace", status["warning"])
            self.assertEqual(statuses[-1]["state"], "ready")  # バーにも届いている
            self.assertNotIn(ADDRESS, describe(status))
        self.scenario(steps)


if __name__ == "__main__":
    unittest.main()
