"""常駐プログラムの本体。

python -m dji_vibe_mic            常駐する
python -m dji_vibe_mic calibrate  押すタイミングを校正する
"""
import argparse
import json
import queue
import signal
import subprocess
import sys
import threading
import time

from . import bluetooth, desktop
from .audio import Decoder, VirtualMic
from .calibrate import Calibration
from .config import Config
from .gestures import DICTATE, SEND, UNDO, Interaction
from .radio import Radio

LABELS = {DICTATE: "音声入力", SEND: "送信", UNDO: "取り消し"}
BACKOFF = (0.6, 1.2, 2.5, 5, 10)


def now():
    return int(time.monotonic() * 1000)


def log(text):
    print(text, flush=True)


class Screen:
    """選択画面のプロセスを動かし、本当に表示されているかを把握する。"""

    def __init__(self, command=(sys.executable, "-m", "dji_vibe_mic.overlay")):
        self.command, self.process, self.visible = command, None, False

    def ensure(self):
        if self.process is None or self.process.poll() is not None:
            self.visible = False
            self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, text=True)
            threading.Thread(target=self._read, args=(self.process,), daemon=True).start()

    def _read(self, process):
        for line in process.stdout:
            if process is self.process:
                self.visible = line.strip() == "shown"
        if process is self.process:
            self.visible = False

    def send(self, **order):
        try:
            self.process.stdin.write(json.dumps(order) + "\n")
            self.process.stdin.flush()
        except (OSError, AttributeError):
            self.visible = False

    def close(self):
        if self.process:
            self.process.stdin.close()
            try:
                self.process.wait(2)
            except subprocess.TimeoutExpired:
                self.process.terminate()


class Host:
    """操作の判定と、画面や Voxtype をつなぐ。"""

    def __init__(self, config, screen):
        self.config, self.screen = config, screen
        self.jobs = queue.Queue()
        self.running = False
        self.menu = False
        threading.Thread(target=self._work, daemon=True).start()

    def dictation(self):
        return "busy" if self.running else desktop.dictation_state()

    def focus(self):
        return desktop.focused_window()

    def selector_visible(self):
        return self.menu and self.screen.visible

    def show(self, start, timing):
        self.menu = True
        self.screen.send(show=start, end=timing.duration + timing.delay,
                         slots=[[a, LABELS[a], *timing.window(a)] for a in timing.order])

    def select(self, action):
        self.screen.send(select=action)

    def hide(self):
        self.menu = False
        self.screen.send(hide=True)

    def message(self, text, ms=0, icon=None):
        self.menu = False
        self.screen.send(message=text, ms=ms, icon=icon)

    def perform(self, action, focus):
        if action in (SEND, UNDO) and not self.config.calibrated:
            log(f"{action}: 未校正")
            self.message("送信と取り消しは、校正してから使えます", 2500)
            return
        self.running = True
        self.jobs.put((action, focus))

    def _work(self):
        # 外部コマンドを待つ間も、受信と音声を止めない。
        while True:
            action, focus = self.jobs.get()
            try:
                reason = desktop.perform(action, focus, self.config.keys)
            except (OSError, subprocess.SubprocessError) as error:
                log(f"{action}: {error}")
                reason = "操作に失敗しました"
            log(f"{action}: {reason or '実行'}")
            if reason:
                self.message(reason, 2500)
            self.running = False


def serve(sock, interaction, voice, finished=lambda: False):
    """切断されるまで受信を続け、理由を返す。voice(sequence, payload) は音声の渡し先。"""
    radio = Radio()
    sock.settimeout(0.85)
    interaction.reset()
    silent = 0
    while not finished():
        try:
            data = sock.recv(65536)
        except TimeoutError:
            silent += 1
            if silent == 1:
                interaction.reset()
                radio = Radio()
            elif silent >= 7:
                return "データが届きません"
            continue
        if not data:
            return "マイクが切断しました"
        silent = 0
        arrived = now()
        frames, signals = radio.feed(data)
        for item in signals:
            interaction.receive(item, arrived)
        for sequence, payload in frames:
            voice(sequence, payload)
    return None


def session(connect, interaction, voice, finished=lambda: False, wait=time.sleep):
    attempt, last = 0, None
    while not finished():
        try:
            sock = connect()
            reason = None if sock else "マイクの接続を待っています"
        except (OSError, subprocess.SubprocessError) as error:
            sock, reason = None, f"接続できません: {error}"
        if sock:
            log("マイクに接続しました")
            began = time.monotonic()
            with sock:
                try:
                    reason = serve(sock, interaction, voice, finished)
                except OSError as error:
                    reason = f"通信エラー: {error}"
            interaction.reset()
            if time.monotonic() - began > 30:
                attempt = 0
        if reason and reason != last:
            log(reason)
        last = reason
        if not finished():
            wait(BACKOFF[min(attempt, len(BACKOFF) - 1)])
            attempt += 1


def main():
    parser = argparse.ArgumentParser(prog="dji-vibe-mic")
    parser.add_argument("command", nargs="?", choices=("run", "calibrate"), default="run")
    command = parser.parse_args().command
    try:
        config = Config()
    except (OSError, ValueError) as error:
        sys.exit(f"設定ファイルを読めません: {error}")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    screen = Screen()
    screen.ensure()
    host = Host(config, screen)

    def connect():
        screen.ensure()
        return bluetooth.connect()

    try:
        if command == "calibrate":
            calibration = Calibration(host, config.timing, now, LABELS)
            log("画面の案内に従って、ボタンを押してください")
            session(connect, calibration, lambda *_: None, lambda: calibration.result is not None)
            if not calibration.result:
                sys.exit("校正できませんでした。前の設定のままです。")
            config.save_delay(calibration.delay)
            log(f"校正しました: {calibration.delay} ms ({config.pace})")
            host.message("校正しました", 1500)
            time.sleep(1.5)
            return
        decoder, microphone = None, VirtualMic()
        try:
            decoder = Decoder(gain_db=config.gain_db)
        except (OSError, AttributeError) as error:
            log(f"音声は使えません: {error}")

        def voice(sequence, payload):
            if decoder:
                microphone.write(decoder.decode(sequence, payload))

        if not config.calibrated:
            log("未校正のため、送信と取り消しは実行しません")
        try:
            session(connect, Interaction(host, config.timing, now), voice)
        finally:
            microphone.close()
    except KeyboardInterrupt:
        pass
    finally:
        screen.close()


if __name__ == "__main__":
    main()
