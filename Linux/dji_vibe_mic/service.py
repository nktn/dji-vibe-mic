"""常駐プログラムの本体。マイク、判定、画面、音声入力をつなぐ。"""
import errno
import json
import queue
import socket
import struct
import subprocess
import threading
import time
from dataclasses import replace

from . import bluetooth, desktop, receiver
from .audio import SOURCE, VirtualMic, level
from .calibrate import Calibration
from .gestures import DICTATE, SEND, UNDO, Interaction, TimedInteraction
from .radio import Discontinuity, Radio

LABELS = {DICTATE: "音声入力", SEND: "送信", UNDO: "取り消し"}
BACKOFF = (0.6, 1.2, 2.5, 5, 10)
STREAM_GAP, SILENT_LIMIT, NO_REPORTS_LIMIT = 260, 6, 3
PRACTICE_LIMIT = 600


def now():
    return int(time.monotonic() * 1000)


def log(text):
    print(text, flush=True)


class Shell:
    """Omarchy シェルのプラグインに画面を任せ、本当に表示されているかを把握する。"""

    def __init__(self):
        self.client, self.showing = None, False
        self.lock = threading.Lock()

    @property
    def connected(self):
        return self.client is not None

    @property
    def visible(self):
        return self.connected and self.showing

    def send(self, **order):
        with self.lock:
            if not self.client:
                return
            try:
                self.client.sendall(json.dumps(order, ensure_ascii=False).encode() + b"\n")
            except OSError:
                self.client = None

    def serve(self, client, lines, handle):
        """1 つの接続を、切れるまで受け持つ。シェルが起動し直したら、新しい方を使う。"""
        # シェルが固まっても、ボタンの受信を止めない。
        client.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack("ll", 0, 200000))
        with self.lock:
            self.client, self.showing = client, False
        try:
            for line in lines:
                request = json.loads(line)
                if "shown" in request:
                    if self.client is client:
                        self.showing = request["shown"] is True
                    continue
                try:
                    reply = handle(request)
                except (ValueError, TypeError, KeyError) as error:
                    reply = {"error": str(error)}
                self.send(reply=reply)
        except (OSError, ValueError):
            pass
        finally:
            with self.lock:
                if self.client is client:
                    self.client, self.showing = None, False


class Service:
    def __init__(self, config, screen, decoder=None, microphone=None,
                 devices=bluetooth.paired, connect=bluetooth.connect,
                 receivers=receiver.find, buttons=receiver.Buttons,
                 source=receiver.audio_source, capture=receiver.Capture):
        self.config, self.screen = config, screen
        self.decoder, self.microphone = decoder, microphone or VirtualMic()
        self.devices, self.connect = devices, connect
        self.receivers, self.buttons, self.source, self.capture = receivers, buttons, source, capture
        self.via, self.checked, self.switch_at, self.radio_failed = None, True, 0.0, -60.0
        self.orders, self.jobs = queue.Queue(), queue.Queue()
        self.done = threading.Event()
        self.running = self.menu = False
        self.practicing = self.practice_listening = False
        self.practice_until = self.reload_at = 0.0
        self.connected = False
        self.known, self.pinned, self.rejected, self.usb = [], None, None, []
        self.link, self.last = "未接続", "未実行"
        self.name = ""
        self.reconnects = self.gaps = self.withheld = 0
        self.warning = ""
        self.recent = b""
        self.test = None
        self.calibration = None
        self.interaction = Interaction(self, config.timing, now)
        threading.Thread(target=self._work, daemon=True).start()

    # --- Interaction と Calibration から呼ばれる -------------------------------

    @property
    def single(self):
        return self.config.dictation_only

    def needs_calibration(self):
        return (self.connected and self.via == "bluetooth" and not self.single
                and not self.config.calibrated)

    def dictation(self):
        if self.running or self.test:
            return "busy"
        if desktop.screen_locked():
            return "locked"
        if self.practicing:
            return "recording" if self.practice_listening else "idle"
        return desktop.dictation_state()

    def focus(self):
        return desktop.focused_window()

    def selector_visible(self):
        return self.menu and self.screen.visible

    def show(self, start, timing):
        if self.needs_calibration() and not self.practicing and not self.calibration:
            # 初回は、ボタンを 1 回押すと調整の案内を開く。この押下は数えない。
            self.orders.put({"command": "calibrate"})
            return
        self.menu = True
        self.screen.send(show=now() - start, end=timing.duration + timing.delay,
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
        if self.practicing:
            if action in (DICTATE, "stop"):
                self.practice_listening = action == DICTATE
            text = {"stop": "音声入力を終了", DICTATE: "音声入力を開始（1回押して終了）"}.get(
                action, LABELS.get(action))
            self.last = f"試し押し: {LABELS.get(action, '終了')}"
            self.message(f"試し押し: {text}", 1500, icon=DICTATE if action == "stop" else action)
            return
        if action == DICTATE and not self.audio_ready():
            self.withhold(action, "音声準備中")
            return
        self.running = True
        self.jobs.put((action, focus, now()))

    def audio_ready(self):
        """Bluetooth では復号が要る。レシーバーの音声はそのまま使える。"""
        return self.microphone.ready and (self.via == "receiver" or self.decoder is not None)

    def withhold(self, action, reason):
        self.withheld += 1
        self.last = f"{LABELS.get(action, '終了')}: {reason}"
        log(self.last)
        self.message(reason, 1800)

    def _work(self):
        # 外部コマンドを待つ間も、受信と音声を止めない。
        while True:
            action, focus, asked = self.jobs.get()
            try:
                if action in (SEND, UNDO) and now() - asked > 170:
                    reason = "操作が時間切れ"
                else:
                    reason = desktop.perform(action, focus, self.config.keys, SOURCE)
            except (OSError, subprocess.SubprocessError) as error:
                log(f"{action}: {error}")
                reason = "操作に失敗しました"
            if reason:
                self.withhold(action, reason)
            else:
                self.last = f"{LABELS.get(action, '終了')}: 実行"
                log(self.last)
            self.running = False

    # --- 外からの操作 ----------------------------------------------------------

    def handle(self, request):
        """連絡用の接続ごとに、別のスレッドで呼ばれる。"""
        command = request["command"]
        if command == "status":
            return self.status()
        if command == "test":
            return self.run_test()
        if command not in ("pause", "resume", "toggle-pause", "practice", "calibrate", "cancel",
                           "reset-calibration", "reconnect"):
            raise ValueError(f"知らない操作です: {command}")
        reply = queue.Queue()
        self.orders.put(request | {"reply": reply})
        try:
            return reply.get(timeout=1.8)
        except queue.Empty:
            return {"ok": True}  # 接続中など。受け付けは済んでいる。

    def obey(self):
        """たまった操作を受信の合間に行う。つなぎ直しが必要なら True。"""
        again = self._reload()
        while True:
            try:
                order = self.orders.get_nowait()
            except queue.Empty:
                break
            try:
                again = bool(self._order(order)) or again
                result = {"ok": True}
            except (OSError, ValueError) as error:
                result = {"error": str(error)}
            if "reply" in order:
                order["reply"].put(result)
        if self.practicing and time.monotonic() > self.practice_until:
            self._practice(False)
        if self.connected and time.monotonic() >= self.switch_at:
            # 優先する接続方法が使えるようになったら、そちらへ移る。
            self.switch_at = time.monotonic() + 3
            self.usb = self.receivers()
            radio = (time.monotonic() - self.radio_failed > 60
                     and any(up and address != self.rejected for address, _, up, _ in self.known))
            again = again or self.choose(radio, bool(self.usb)) != self.via
        return again

    def _reload(self):
        """設定ファイルが書き換えられていたら反映する。つなぎ直しが必要なら True。"""
        if time.monotonic() < self.reload_at:
            return False
        self.reload_at = time.monotonic() + 1
        config, before, error = self.config, self.config.transmitter, self.config.error
        changed = config.reload()
        if config.error and config.error != error:
            log(config.error)
            self.message(config.error, 5000)
        if not changed:
            return False
        self._leave()
        if self.decoder:
            self.decoder.set_gain(config.gain_db)
        self._rebuild()
        self.message("設定を反映しました", 1500)
        if config.transmitter == before:
            return False
        self.pinned = self.rejected = None
        return True

    def _order(self, order):
        command, config = order["command"], self.config
        if command in ("pause", "resume", "toggle-pause"):
            config.paused = not config.paused if command == "toggle-pause" else command == "pause"
            self._leave()
            return True
        if command == "practice":
            self._practice(order.get("on", not self.practicing))
        elif command == "calibrate":
            if config.dictation_only:
                raise ValueError("音声入力のみでは調整不要です")
            if not self.connected:
                raise ValueError("先に送信機を接続してください")
            if self.via == "receiver":
                raise ValueError("レシーバーでは調整不要です")
            self._practice(False)
            self.interaction.reset()
            self.calibration = Calibration(self, config.timing, now, LABELS)
        elif command == "cancel":
            self._leave()
        elif command == "reset-calibration":
            self._leave()
            config.save_delay(None)
            self._rebuild()
        elif command == "reconnect":
            self.rejected = self.pinned = None
            return True
        return False

    def _leave(self):
        self.calibration = None
        self._practice(False)
        self.interaction.reset()
        self.hide()

    def _practice(self, on):
        if self.practicing == on:
            return
        self.practicing, self.practice_listening = on, False
        self.practice_until = time.monotonic() + PRACTICE_LIMIT
        self.interaction.reset()
        self.message("試し押しを開始しました。キーは送信しません" if on else "試し押しを完了しました", 1800)

    def _rebuild(self):
        timing = self.config.timing
        if self.via == "receiver":
            self.interaction = TimedInteraction(self, replace(timing, delay=0, radio=False), now)
        else:
            self.interaction = Interaction(self, timing, now)

    def run_test(self):
        """実際に録音を始め、音声入力が仮想マイクを読み、音が届くかを確かめる。文字は入力しない。"""
        if desktop.dictation_state() != "idle" or self.running or self.test or self.calibration:
            return {"error": "音声入力か調整が終わってから試してください"}
        if not self.connected or not self.audio_ready():
            return {"error": "マイクか音声準備中"}
        self.test = result = {"started": False, "reading": False, "signal": False}
        self.last = "テスト中です。マイクに話しかけてください"
        self.message(self.last)
        threading.Thread(target=self._test, args=(result,), daemon=True).start()
        return {"ok": True}

    def _test(self, result):
        try:
            desktop.dictation("start", SOURCE)
            loud, deadline = 0, time.monotonic() + 6
            while time.monotonic() < deadline:
                time.sleep(0.2)
                if desktop.dictation_state() == "recording":
                    if not result["started"]:
                        deadline = time.monotonic() + 4
                    result["started"] = True
                    result["reading"] |= desktop.dictation_reads(SOURCE)
                    # 完全な無音は 0。小さな音でも届いていれば数える。
                    loud = loud + 1 if result["reading"] and level(self.recent) > 0.05 else 0
                    result["signal"] |= loud >= 2
                    if all(result.values()):
                        break
                elif result["started"]:
                    break
        except (OSError, subprocess.SubprocessError) as error:
            log(f"テスト: {error}")
        finally:
            try:
                desktop.dictation("cancel")
            except (OSError, subprocess.SubprocessError) as error:
                log(f"テストの録音を止められません: {error}")
            steps = (("started", "録音の開始"), ("reading", "仮想マイクの読み取り"),
                     ("signal", "音の検出"))
            missing = next((text for key, text in steps if not result[key]), None)
            self.last = f"音声入力をテスト: {f'{missing}を確認できません' if missing else '成功'}"
            log(self.last)
            self.message(self.last, 3000)
            self.test = None

    def state(self):
        if self.config.paused:
            return "paused", "一時停止中"
        if self.calibration:
            return "calibrating", "調整中"
        if not self.connected:
            return "waiting", self.link
        if self.practicing:
            return "practice", "試し押し中"
        if not self.checked:
            return "check", "リンクボタンを試す"
        if self.needs_calibration():
            return "uncalibrated", "要調整"
        return "ready", "レシーバー接続済み" if self.via == "receiver" else "Bluetooth 接続済み"

    def status(self):
        config = self.config
        key, text = self.state()
        battery = next((b for a, _, _, b in self.known if a == config.address), None)
        return {
            "state": key, "text": text, "device": self.name if self.connected else "",
            "battery": battery if self.connected else None,
            "microphone": self.audio_ready(), "link": self.via or "",
            "connection": config.connection,
            "reading": self.microphone.reading,
            "level": level(self.recent) if self.microphone.reading else 0,
            "delay": config.delay, "practicing": self.practicing, "paused": config.paused,
            "warning": config.error or desktop.backend_problem() or self.warning, "last": self.last, "withheld": self.withheld,
            "reconnects": self.reconnects, "gaps": self.gaps,
            "audio_errors": self.microphone.failures, "shell": self.screen.connected,
            "dictation_only": config.dictation_only,
            "dictation": desktop.BACKENDS.get(desktop.backend(), ""),
            "order": list(config.order), "keys": dict(config.keys),
            "devices": [[address, name] for address, name, _, _ in self.known],
            "receivers": [name for _, name, _ in self.usb],
        }

    # --- 受信 ------------------------------------------------------------------

    def voice(self, sequence, payload):
        if not self.decoder or not self.microphone.ready or not self.microphone.wanted():
            self.recent = b""
            return
        pcm = self.decoder.decode(sequence, payload)
        self.recent = pcm or self.recent
        self.microphone.write(pcm)

    def receive(self, item, arrived):
        if isinstance(item, Discontinuity):
            self.gaps += 1
        if not self.calibration:
            self.interaction.receive(item, arrived)
            return
        self.calibration.receive(item, arrived)
        self._finish_calibration()

    def _finish_calibration(self):
        session = self.calibration
        if not session or session.result is None:
            return
        self.calibration = None
        if session.result:
            self.config.save_delay(session.delay)
            self.last = f"調整完了 ({session.delay} ms)"
            self.message("調整完了", 2500)
        else:
            self.last = f"調整を中止: {session.reason}"
            self.message(f"{session.reason}。設定は変更されていません", 3500)
        log(self.last)
        self._rebuild()

    def interrupt(self):
        """進行中の選択を捨てる。調整中なら、調整も終える。"""
        if self.calibration:
            self.calibration.reset()
            self._finish_calibration()
        else:
            self.interaction.reset()

    def serve(self, sock):
        """切断されるまで受信を続け、理由を返す。"""
        radio, silent, last = Radio(), 0, None
        sock.settimeout(0.85)
        self.interrupt()
        while not self.done.is_set():
            if self.obey():
                return None
            try:
                data = sock.recv(65536)
            except TimeoutError:
                silent += 1
                if silent == 1:
                    self.interrupt()
                if silent > SILENT_LIMIT:
                    return "マイクからデータが届きません"
                continue
            if not data:
                return "マイクが切断しました"
            arrived = now()
            if silent or last is not None and arrived - last > STREAM_GAP:
                radio = Radio()
                self.interrupt()
            silent, last = 0, arrived
            frames, signals = radio.feed(data)
            for item in signals:
                self.received = True
                self.receive(item, arrived)
            for sequence, payload in frames:
                self.voice(sequence, payload)
        return None

    def wait(self, seconds):
        deadline = time.monotonic() + seconds
        while not self.done.is_set() and not self.obey() and time.monotonic() < deadline:
            time.sleep(0.05)

    def find(self):
        """つなぐマイクを決める。なければ None。"""
        self.known = self.devices()
        connected = [address for address, _, up, _ in self.known if up]
        address = bluetooth.choose(connected, self.config.transmitter, self.pinned)
        if self.rejected and self.rejected not in connected:
            self.rejected = None  # つなぎ直されたら、もう一度試す
        return address

    def run(self):
        threading.Thread(target=self._watch, daemon=True).start()
        threading.Thread(target=self._publish, daemon=True).start()
        attempt = silent_connections = 0
        reported = None
        while not self.done.is_set():
            if self.config.paused:
                self.wait(1)
                attempt = 0
                continue
            sock = address = None
            radio = False
            try:
                address = self.find()
                self.usb = self.receivers()
                radio = bool(address) and address != self.rejected
                choice = self.choose(radio, bool(self.usb))
                if choice == "bluetooth":
                    sock = self.connect(address)
                elif not choice:
                    self.link = self.missing()
                    attempt = min(attempt, 3)
            except bluetooth.Unsupported as error:
                self.link, self.rejected = str(error), address
            except (OSError, subprocess.SubprocessError) as error:
                self.link = f"接続できません: {error}"
            if sock:
                attempt, silent_connections = self._session(
                    sock, address, attempt, silent_connections)
            elif self.usb and self.choose(False, True):
                if radio:
                    self.radio_failed = time.monotonic()
                # Bluetooth につなげなかったときも、レシーバーがあればそちらを使う。
                attempt = self._receiver_session(attempt)
            if self.link != reported:
                log(self.link)
                reported = self.link
            if not self.config.paused:
                self.wait(BACKOFF[min(attempt, len(BACKOFF) - 1)])
                attempt += 1

    def choose(self, radio, usb):
        """使う接続方法。元アプリの Preference.select と同じ。"""
        preference = self.config.connection
        if preference in ("receiver_first", "receiver") and usb:
            return "receiver"
        if preference != "receiver" and radio:
            return "bluetooth"
        return "receiver" if preference != "bluetooth" and usb else None

    def missing(self):
        if self.config.connection == "receiver":
            return "レシーバー未接続"
        return "未接続" if bluetooth.powered() else "Bluetooth がオフです。オンにすると自動的に再接続します"

    def _receiver_session(self, attempt):
        """レシーバーが外れるか、接続方法が変わるまで続ける。"""
        if len(self.usb) > 1:
            self.link = "複数のレシーバー: USB レシーバーは 1 台だけ接続してください"
            return attempt
        path, name, confirmed = self.usb[0]
        try:
            buttons = self.buttons(path)
        except PermissionError:
            self.link = "レシーバーのボタンを読む権限がありません。install.sh をもう一度実行してください"
            return attempt
        except OSError as error:
            self.link = ("レシーバー使用中" if error.errno == errno.EBUSY
                         else f"レシーバーに接続できません: {error}")
            return attempt
        self.config.address, self.via, self.name = None, "receiver", name
        self.connected, self.received, self.checked = True, False, confirmed
        self.switch_at = time.monotonic() + 3
        self._rebuild()
        self.microphone.ensure()
        log(f"接続しました: {name}")
        began, reason, capture, look_at = time.monotonic(), None, None, 0.0
        try:
            while not self.done.is_set() and not self.obey():
                busy = capture or self.interaction.clicks.deadline is not None
                for pressed, at in buttons.read(0.01 if busy else 0.1):
                    self.received = True
                    self.edge(pressed, at)
                self.interaction.tick()
                # 音声は、誰かが録音している間だけレシーバーから読む。
                if self.microphone.ready and self.microphone.wanted():
                    if not capture and time.monotonic() >= look_at:
                        look_at = time.monotonic() + 2
                        source = self.source()
                        capture = self.capture(source) if source else None
                    if capture:
                        try:
                            pcm = capture.read()
                        except OSError:
                            capture.close()
                            capture = None
                            self.microphone.failures += 1
                        else:
                            self.recent = pcm[-960:] or self.recent
                            self.microphone.write(pcm)
                elif capture:
                    capture.close()
                    capture, self.recent = None, b""
        except (OSError, subprocess.SubprocessError) as error:
            reason = "レシーバー未接続" if getattr(error, "errno", None) == errno.ENODEV else f"通信エラー: {error}"
        finally:
            if capture:
                capture.close()
            buttons.close()
        self.interrupt()
        self.connected, self.via, self.checked = False, None, True
        self.recent = b""
        self._rebuild()
        self.link = reason or "再接続中…"
        if reason:
            self.reconnects += 1
        return 0 if time.monotonic() - began > 30 else attempt

    def edge(self, pressed, at):
        """レシーバーのボタンが押された、離された。"""
        if self.calibration:
            return
        if not self.checked:
            # 動作を確かめていない機種は、試し押しで本物のボタンを 1 回押すまで使わない。
            if not self.practicing:
                return
            self.checked = self.checked or not pressed
        self.interaction.receive(pressed, at)

    def _session(self, sock, address, attempt, silent_connections):
        self.config.address = self.pinned = address
        self.via, self.checked = "bluetooth", True
        name = next(n for a, n, _, _ in self.known if a == address)
        self.name = bluetooth.model(name) or "DJI Mic"
        self.connected, self.received = True, False
        self._rebuild()
        self.microphone.ensure()
        log(f"接続しました: {self.name}")
        began, reason = time.monotonic(), None
        with sock:
            try:
                reason = self.serve(sock)
            except OSError as error:
                reason = f"通信エラー: {error}"
        self.interrupt()
        self.connected, self.via = False, None
        self.recent = b""
        self.link = reason or "再接続中…"
        if reason:
            self.reconnects += 1
        if self.received:
            return (0 if time.monotonic() - began > 30 else attempt), 0
        silent_connections += 1
        if reason and silent_connections >= NO_REPORTS_LIMIT and self.name not in bluetooth.CONFIRMED:
            self.link, self.rejected = "対応するボタンデータを受信できません", address
            silent_connections = 0
        return attempt, silent_connections

    def watch(self, client, lines):
        """Omarchy シェルのプラグインとの接続を受け持つ。"""
        self.screen.serve(client, lines, self.handle)

    def _publish(self):
        """状態が変わったら、バーのプラグインへ送る。"""
        client = sent = None
        while not self.done.wait(0.25):
            if not self.screen.connected:
                client = None
                continue
            status = self.status()
            if status != sent or client is not self.screen.client:
                client, sent = self.screen.client, status
                self.screen.send(status=status)

    def _watch(self):
        """受信を止めないよう、時間のかかる確認は別のスレッドで行う。"""
        while not self.done.wait(10):
            try:
                self.microphone.check()
                self.microphone.ensure()
                if self.connected:
                    self.known = self.devices()
                    self.warning = (
                        "マイクが通常の音声機器としても使われています。ボタンが途切れることがあります"
                        if self.via == "bluetooth" and self.config.address
                        and desktop.card_visible(self.config.address) else "")
            except (OSError, subprocess.SubprocessError) as error:
                log(f"状態を確認できません: {error}")

    def stop(self):
        self.done.set()
        self.microphone.close()
