import array
import json
import math
import os
import random
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import fixtures
from fixtures import packets, report, reports

import dji_probe
from dji_vibe_mic import bluetooth, desktop, receiver
from dji_vibe_mic.audio import Decoder, VirtualMic, gain_table
from dji_vibe_mic.calibrate import Calibration
from dji_vibe_mic.config import Config, validate
from dji_vibe_mic.gestures import (ACTIONS, DICTATE, PACES, SEND, UNDO, Clicks,
                                   Interaction, RadioClicks, Timing)
from dji_vibe_mic.radio import Button, Discontinuity, Radio


def feed(data, chunk):
    radio, voice, signals = Radio(), [], []
    for i in range(0, len(data), chunk):
        v, s = radio.feed(data[i:i + chunk])
        voice += v
        signals += s
    return radio, voice, signals


def replay(data, chunk=97, timing=Timing(delay=0)):
    clicks = RadioClicks(timing)
    return [a for s in feed(data, chunk)[2] if (a := clicks.consume(s))]


class RadioTest(unittest.TestCase):
    bits = "0001100001000"

    def test_every_version_and_split(self):
        for version in range(3):
            for group in (1, 5, 8):
                data = packets(reports(self.bits, version), group)
                for chunk in (1, 3, 997, len(data)):
                    radio, voice, signals = feed(data, chunk)
                    self.assertEqual(["01"[s.pressed] for s in signals], list(self.bits))
                    self.assertEqual(len(voice), 22 * len(self.bits))
                    self.assertEqual((len(radio.buf), radio.interruptions), (0, 0))

    def test_single_bit_errors_never_become_a_press(self):
        for bit in range(96):
            bad = bytearray(report(True))
            bad[10 + bit // 8] ^= 1 << bit % 8
            signals = feed(packets(report(False) + bad), 201)[2]
            self.assertEqual([type(s) for s in signals], [Button, Discontinuity])

    def test_noise_is_bounded(self):
        radio, _, signals = feed(b"\xaa" * 50000, 50000)
        self.assertLess(len(radio.buf), 2028)
        self.assertEqual(signals, [])
        self.assertEqual(radio.feed(packets(report(False)))[1], [Button(False, 110)])
        random.seed(1)
        feed(random.randbytes(200000), 1000)

    def test_duplicate_frames(self):
        data = packets(reports(self.bits), 1)
        frames = [data[i:i + 132] for i in range(0, len(data), 132)]
        self.assertEqual(feed(b"".join(f + f for f in frames), 346)[2], feed(data, 346)[2])
        changed = bytearray(frames[50])
        changed[14] ^= 1
        self.assertTrue(feed(b"".join(frames[:51]) + changed + b"".join(frames[51:]), 75)[0].interruptions)


class ClicksTest(unittest.TestCase):
    def test_every_millisecond(self):
        for pace in PACES:
            timing = Timing(pace, (UNDO, DICTATE, SEND), 300)
            for elapsed in range(100, timing.duration + 400, 7):
                c = Clicks(timing)
                for t, down in ((0, True), (45, False), (elapsed, True), (elapsed + 45, False)):
                    c.update(down, t)
                shown = [a for a in ACTIONS
                         if timing.window(a)[0] <= elapsed - 300 < timing.window(a)[1]]
                self.assertIsNone(c.resolve(elapsed + 154))
                self.assertEqual([a for a in [c.resolve(elapsed + 155)] if a], shown)

    def test_one_press_does_nothing(self):
        self.assertEqual(replay(packets(reports("01" + "0" * 60))), [])

    def test_hold_double_and_early_press_do_nothing(self):
        for bits in ("10000000", "0110010000000", "01010101000000000", "0100" + "1" * 9 + "0" * 9):
            self.assertEqual(replay(packets(reports(bits))), [])

    def test_loss_at_every_frame_never_acts(self):
        # 起動の押下から確認の押下までのどこで欠けても、操作を決めない。
        bits = "01" + "0" * 15 + "100000"
        data = packets(reports(bits), 1)
        self.assertEqual(replay(data), [SEND])
        for length in (1, 22):
            for index in range(22, 22 * 18):
                cut = data[:132 * index] + data[132 * (index + length):]
                self.assertEqual(replay(cut, 779), [], (length, index))


class FakeHost:
    def __init__(self):
        self.state, self.window, self.visible = "idle", ("0x1", "code"), True
        self.menu, self.done, self.texts, self.single = False, [], [], False

    def dictation(self): return self.state
    def focus(self): return self.window
    def selector_visible(self): return self.menu and self.visible
    def show(self, start, timing): self.menu = True
    def select(self, action): self.selected = action
    def hide(self): self.menu = False
    def message(self, text, ms=0, icon=None): self.texts.append(text)
    def perform(self, action, focus): self.done.append((action, focus))


class Player:
    """110 ms ごとの報告を、PC の時計を進めながら流す。"""

    def __init__(self, make):
        self.host, self.time, self.device, self.lag = FakeHost(), 10000, 0, 0
        self.target = make(self.host, lambda: self.time)

    def play(self, bits):
        for b in bits:
            self.time += 110
            self.device += 110
            self.target.receive(Button(b == "1", self.device), self.time - self.lag)

    def choose(self, action, timing=Timing()):
        low, high = timing.window(action)
        n = round(((low + high) / 2 + timing.delay) / 110)
        self.play("1" + "0" * (n - 1) + "1000")


class InteractionTest(unittest.TestCase):
    def setUp(self):
        self.p = Player(lambda host, now: Interaction(host, Timing(), now))
        self.host = self.p.host
        self.p.play("0" * 12)

    def test_three_actions(self):
        for action in ACTIONS:
            self.p.choose(action)
            self.p.play("0" * 12)
        self.assertEqual(self.host.done, [(a, ("0x1", "code")) for a in ACTIONS])
        self.assertFalse(self.host.menu)

    def test_press_while_recording_stops(self):
        self.host.state = "recording"
        self.p.play("1000")
        self.assertEqual(self.host.done, [("stop", None)])

    def test_nothing_while_transcribing_or_locked(self):
        for state in ("busy", "locked"):
            self.host.state = state
            self.p.choose(SEND)
            self.p.play("0" * 20)
        self.assertEqual(self.host.done, [])

    def test_locking_during_a_choice_cancels_it(self):
        self.p.play("1000")
        self.host.state = "locked"
        self.p.play("0" * 11 + "1000")
        self.assertEqual(self.host.done, [])

    def test_dictation_only(self):
        self.host.single = True
        self.p.play("1000")
        self.assertFalse(self.host.menu)
        self.host.state = "recording"
        self.p.play("0" * 6 + "1000")
        self.assertEqual([a for a, _ in self.host.done], [DICTATE, "stop"])
        # 押している間に状態が変わったら、開始と停止を取り違えない。
        self.p.play("0" * 6 + "1")
        self.host.state = "idle"
        self.p.play("0" * 12)
        self.assertEqual(len(self.host.done), 2)

    def test_recording_started_elsewhere_cancels_the_menu(self):
        self.p.play("1000")
        self.assertTrue(self.host.menu)
        self.host.state = "recording"
        self.p.play("0" * 11 + "1000")
        self.assertEqual(self.host.done, [])

    def test_recording_ended_elsewhere_cancels_the_stop(self):
        self.host.state = "recording"
        self.p.play("1")
        self.host.state = "idle"
        self.p.play("0000")
        self.assertEqual(self.host.done, [])

    def test_hidden_menu_cannot_confirm(self):
        self.host.visible = False
        self.p.choose(SEND)
        self.assertEqual(self.host.done, [])

    def test_delayed_or_lost_signals_cancel(self):
        self.p.play("1000")
        self.p.time += 200  # 届くのだけが遅れた
        self.p.play("0" * 11 + "1000")
        self.p.play("0" * 40)
        self.p.play("1000")
        self.p.target.receive(Discontinuity(self.p.device), self.p.time)
        self.assertFalse(self.host.menu)
        self.p.play("0" * 11 + "1000")
        self.p.lag = 180
        self.p.choose(SEND)
        self.assertEqual(self.host.done, [])

    def test_press_right_after_connecting_is_ignored(self):
        p = Player(lambda host, now: Interaction(host, Timing(), now))
        p.play("01")
        self.assertFalse(p.host.menu)


class CalibrationTest(unittest.TestCase):
    def run_with(self, delays, last="1" + "0" * 50, wrong=None):
        labels = {a: a for a in ACTIONS}
        p = Player(lambda host, now: Calibration(host, Timing(), now, labels))
        for i, delay in enumerate(delays):
            p.play("0" * 21)
            target = p.target.targets[p.target.round]
            p.choose(wrong if i == 4 and wrong else target, Timing(delay=delay))
            if p.target.result is not None:
                return p.target
        self.assertIsNone(p.target.result)
        p.play("0" * 21 + last)
        self.assertEqual(p.host.done, [])
        return p.target

    def test_measures_the_delay(self):
        for delay in (0, 330, 800):
            c = self.run_with([delay] * 6)
            self.assertTrue(c.result, c.reason)
            self.assertAlmostEqual(c.delay, delay, delta=110)

    def test_failures_are_not_saved(self):
        self.assertIs(self.run_with([0, 450, 900] * 2).result, False)
        self.assertIs(self.run_with([300] * 3 + [900] * 3).result, False)
        self.assertIs(self.run_with([300] * 6, wrong=DICTATE).result, False)
        self.assertIs(self.run_with([300] * 6, last="1" + "0" * 14 + "1000").result, False)

    def test_loss_and_silence_end_it(self):
        labels = {a: a for a in ACTIONS}
        for spoil in (lambda p: p.target.receive(Discontinuity(p.device), p.time),
                      lambda p: p.target.reset(), lambda p: p.play("0" * 600)):
            p = Player(lambda host, now: Calibration(host, Timing(), now, labels))
            p.play("0" * 21)
            spoil(p)
            self.assertIs(p.target.result, False)


class RestTest(unittest.TestCase):
    def test_decoder_and_probe(self):
        voice = fixtures.sine()
        data = packets(reports("0" * 12), voice=voice)
        decoder, pcm = Decoder(fixtures.liblc3()), array.array("h")
        for sequence, payload in feed(data, 500)[1]:
            pcm.frombytes(decoder.decode(sequence, payload))
        self.assertEqual(len(pcm), 12 * 22 * 240)
        steady = pcm[2400:]
        crossings = sum(a < 0 <= b for a, b in zip(steady, steady[1:]))
        self.assertAlmostEqual(crossings, len(steady) / 48, delta=2)
        self.assertEqual(len(decoder.decode(12 * 22 + 2 & 255, voice(0))), 2 * 240 * 3)
        self.assertEqual(decoder.concealed, 2)
        seen = []
        probe = dji_probe.Radio(seen.append, lambda _: None)
        probe.feed(packets(reports("010")))
        self.assertEqual(seen, [False, True, False])

        self.assertAlmostEqual(max(steady), 16000, delta=300)

    def test_loud_sound_is_softened_like_the_original(self):
        table = gain_table(20 * math.log10(2))
        for sample in range(-32768, 32768, 5):
            value = sample / 32768 * 2
            excess = abs(value) - 0.75
            if excess > 0:
                value = (1 - 0.25 / (1 + 4 * excess)) * (1 if value > 0 else -1)
            self.assertAlmostEqual(table[sample], value * 32767, delta=1)
        for gain in (-30, 0, 6, 20):
            table = gain_table(gain)
            rising = [table[i] for i in range(-32768, 32768)]
            self.assertEqual(rising, sorted(rising))
            self.assertLess(max(rising), 32767)

    def test_sdp(self):
        proto = bytes.fromhex("350c35031901003505190003080c")
        record = b"\x09\x00\x04" + proto
        body = bytes([0x35, len(record) + 2, 0x35, len(record)]) + record
        self.assertEqual(bluetooth.rfcomm_channels(body), [12])
        self.assertEqual(dji_probe.rfcomm_channels(body), [12])
        self.assertEqual(bluetooth.rfcomm_channels(b"\x35\x00"), [])

    def test_names(self):
        for name, model in {
                "DJI Mic Mini": "DJI Mic Mini", "DJIMicMini-123ABC": "DJI Mic Mini",
                " DJI Mic Mini - 82C069 ": "DJI Mic Mini", "DJI Mic Mini (123xyz)": "DJI Mic Mini",
                "DJI Mic Mini 2": "DJI Mic Mini 2", "DJIMicMini2-abcdef": "DJI Mic Mini 2",
                "DJI MIC MINI2_001122": "DJI Mic Mini 2", "DJI Mic Mini 2S-ABC123": "DJI Mic Mini 2S",
                "DJI-MIC2-12AB34": "DJI Mic 2", "DJI-MIC2-12AB": "DJI Mic 2", "DJI Mic 3": "DJI Mic 3",
                "DJI-MICX-12AB": "DJI Mic (機種不明)"}.items():
            self.assertEqual(bluetooth.model(name), model, name)
        for name in ("DJI Mic 20", "DJI Mic 3 Pro", "DJI Mic Mini 20", "DJIMicMini2SX-ABC123",
                     "DJI Mic Mini 2 - ABC12", "DJIMicMini-2S", "DJI Mic Mini (2)", "DJI Mic Mini-",
                     "DJI Osmo", "AirPods"):
            self.assertIsNone(bluetooth.model(name), name)

    def test_choice_of_transmitter(self):
        choose = bluetooth.choose
        self.assertEqual(choose(["a"], "", None), "a")
        self.assertIsNone(choose([], "", None))
        self.assertRaises(OSError, choose, ["a", "b"], "", None)
        self.assertEqual(choose(["a", "b"], "b", "a"), "b")
        self.assertEqual(choose(["a", "b"], "", "a"), "a")
        self.assertIsNone(choose(["b"], "", "a"))  # 切れた後、別の 1 台へ移らない

    @unittest.skipUnless(shutil.which("node"), "node がありません")
    def test_highlight_never_shows_a_choice_in_the_gap(self):
        timing = Timing()
        windows = [timing.window(a) for a in ACTIONS]
        times = list(range(0, timing.duration + 400, 5))
        beat = Path(__file__).parent.parent / "plugin/Beat.js"
        marks, still = json.loads(subprocess.run(
            ["node", "-e", f"const {{ highlight }} = require({json.dumps(str(beat))});"
             f"const w = {json.dumps(windows)}, t = {json.dumps(times)};"
             "console.log(JSON.stringify([false, true].map(r => t.map(e => highlight(w, e, -1, r)))))"],
            capture_output=True, text=True, check=True).stdout)
        for t, mark, rest in zip(times, marks, still):
            inside = [i for i, (low, high) in enumerate(windows) if low <= t < high]
            self.assertEqual([rest["at"]] if rest else [], inside)
            if inside:
                self.assertEqual((mark["at"], mark["width"], mark["opacity"]), (inside[0], 1, 1))
            if mark:
                self.assertTrue(all(0 <= mark[k] <= 1 for k in ("width", "height", "fill", "opacity")))

    def test_omarchy_dictation(self):
        """Omarchy Dictation が選ばれていたら、仮想マイクを指定して Omarchy の命令で録音する。"""
        calls, answers = [], {"dictate": "recording\n"}

        def run(*command, timeout=5.0, env=None):
            calls.append((command, (env or {}).get("PIPEWIRE_NODE")))
            return answers.get(command[0], "")

        with (mock.patch.object(desktop, "backend", lambda: "dictate"),
              mock.patch.object(desktop, "backend_problem", lambda: ""),
              mock.patch.object(desktop, "run", run)):
            with mock.patch.object(desktop, "dictate_pid", lambda: None):
                self.assertEqual(desktop.dictation_state(), "idle")
            with mock.patch.object(desktop, "dictate_pid", lambda: 7):
                self.assertEqual(desktop.dictation_state(), "recording")
                answers["dictate"] = "idle\n"  # 録音は終わったが、まだ文字を入力している
                self.assertEqual(desktop.dictation_state(), "busy")
            calls.clear()
            self.assertIsNone(desktop.perform(DICTATE, None, {}, "dji_vibe_mic"))
            desktop.dictation("stop", "dji_vibe_mic")
            desktop.dictation("cancel")
            self.assertEqual(calls, [(("omarchy-dictation", "start"), "dji_vibe_mic"),
                                     (("omarchy-dictation", "stop"), "dji_vibe_mic"),
                                     (("dictate", "cancel"), None)])
        with mock.patch.object(desktop, "backend", lambda: "superwhisper"):
            self.assertIn("対応していません", desktop.backend_problem())
            self.assertRaises(OSError, desktop.dictation, "start")

    def test_receiver(self):
        """レシーバーを見分け、2 つの音量キーを 1 つのボタンとして読む。"""
        with tempfile.TemporaryDirectory() as folder:
            def device(event, vendor, product, name, keys, bus="0003"):
                base = Path(folder) / event / "device"
                (base / "id").mkdir(parents=True)
                (base / "capabilities").mkdir()
                for file, text in (("id/vendor", vendor), ("id/product", product), ("id/bustype", bus),
                                   ("name", name), ("capabilities/key", keys)):
                    (base / file).write_text(text + "\n")
            volume = "3 0 0 0 c000000000000 0"
            device("event3", "2ca3", "4011", "DJI Mic Mini Consumer Control", volume)
            device("event4", "2ca3", "4011", "DJI Mic Mini", "0")               # 音量キーがない
            device("event5", "046d", "4011", "Other", volume)                    # 別の会社
            device("event6", "2ca3", "9999", "DJI Mic Series Mobile Receiver", volume)
            device("event7", "2ca3", "9999", "DJI Something", volume)            # 知らない製品
            self.assertEqual(receiver.find(Path(folder)), [
                ("/dev/input/event3", "DJI Mic Mini レシーバー", True),
                ("/dev/input/event6", "DJI Mic Series Mobile Receiver", False)])
        read, write = os.pipe()
        buttons = receiver.Buttons.__new__(receiver.Buttons)
        buttons.fd, buttons.active, buttons.rest = read, set(), b""
        event = lambda ms, code, value, kind=1: receiver.EVENT.pack(ms // 1000, ms % 1000 * 1000, kind, code, value)
        data = (event(1000, 115, 1) + event(1000, 0, 0, 0) + event(1010, 114, 1) + event(1050, 115, 0)
                + event(1080, 114, 0) + event(1090, 30, 1) + event(1200, 114, 1))
        os.write(write, data[:100])
        self.assertEqual(buttons.read(0), [(True, 1000)])
        os.write(write, data[100:])
        self.assertEqual(buttons.read(0), [(False, 1080), (True, 1200)])
        self.assertEqual(buttons.read(0), [])
        os.close(write)
        self.assertRaises(OSError, buttons.read, 0)
        os.close(read)

    def test_keys(self):
        keys = {"send": "Return", "undo": "ctrl+z", "undo_terminal": "ctrl+underscore"}
        self.assertEqual(desktop.key_command(UNDO, "code", keys),
                         ["wtype", "-M", "ctrl", "-k", "z", "-m", "ctrl"])
        for terminal in ("com.mitchellh.ghostty", "Alacritty", "org.omarchy.terminal"):
            self.assertIn("underscore", desktop.key_command(UNDO, terminal, keys))
        self.assertEqual(desktop.key_command(SEND, "foot", keys), ["wtype", "-k", "Return"])

    def test_config(self):
        with tempfile.TemporaryDirectory() as folder:
            path, state = Path(folder, "c/config.toml"), Path(folder, "s/state.json")
            config = Config(path, state)
            config.address = "A"
            self.assertEqual((config.calibrated, config.timing.delay), (False, 550))
            config.save_delay(320)
            self.assertEqual((config.calibrated, config.timing.delay), (True, 320))
            self.assertNotIn('"A"', state.read_text())
            config.address = "B"  # 別のマイクの調整は使わない
            self.assertFalse(config.calibrated)
            config.address = "A"
            config.create()
            self.assertFalse(config.reload())  # 最初に作るファイルは、初期値と同じ
            self.assertEqual(config.error, "")
            path.write_text('pace = "fast"\norder = ["send", "undo", "dictate"]\n')
            self.assertTrue(config.reload())
            self.assertFalse(config.reload())
            config.create()
            again = Config(path, state)
            again.address = "A"
            self.assertEqual((again.values, again.pace), (config.values, "fast"))
            self.assertFalse(again.calibrated)
            path.write_text('pace = "?"\n')
            self.assertFalse(again.reload())  # 誤りがあれば、前の設定のまま
            self.assertIn("pace", again.error)
            self.assertEqual(again.pace, "fast")
            path.unlink()
            self.assertTrue(again.reload())
            self.assertEqual((again.error, again.delay), ("", 320))
            again.save_delay(None)
            self.assertFalse(again.calibrated)
            again.paused = True
            self.assertTrue(Config(path, state).paused)
            for change in ({"pace": "x"}, {"order": ["send"]}, {"gain_db": 99}, {"x": 1},
                           {"keys": {"x": "a"}}, {"keys": {"send": "a"}}, {"keys": {"undo": "Return"}},
                           {"keys": {"undo": "foo+z"}}, {"keys": {"send": "-k"}},
                           {"dictation_only": 1}, {"transmitter": "x"}):
                self.assertRaises(ValueError, validate, change)
            state.write_text("broken")
            self.assertFalse(Config(path, state).calibrated)

    def test_virtual_mic_only_decodes_while_someone_reads(self):
        with tempfile.TemporaryDirectory() as folder:
            mic = VirtualMic(Path(folder))
            os.mkfifo(mic.path)
            mic.fd = os.open(mic.path, os.O_RDWR | os.O_NONBLOCK)
            mic._mute()
            self.assertFalse(mic.wanted())
            os.read(mic.fd, 960)
            self.assertTrue(mic.wanted())
            for _ in range(40):  # 読み手がいなくなると、たまった声を捨てる
                if mic.wanted():
                    mic.write(b"\x11" * 480)
            self.assertFalse(mic.wanted())
            self.assertEqual(os.read(mic.fd, 65536), bytes(4096))
            mic.close()


if __name__ == "__main__":
    unittest.main()
