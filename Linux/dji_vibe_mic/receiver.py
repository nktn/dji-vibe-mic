"""USB レシーバー。ボタンは音量キーとして届き、音声は普通の USB マイクとして見える。

元アプリの USB.swift と ReceiverAudio.swift にあたる。実物のレシーバーでは未確認。
"""
import fcntl
import os
import re
import select
import struct
import subprocess
import time
from pathlib import Path

VENDOR, CONFIRMED = 0x2CA3, 0x4011  # DJI、初代 Mic Mini のレシーバー
KNOWN = {CONFIRMED: "DJI Mic Mini レシーバー", 0x4015: "DJI レシーバー", 0x4115: "DJI レシーバー"}
NAMES = ("wireless mic rx", "wireless microphone rx", "dji mic series mobile receiver")
KEY_VOLUMEDOWN, KEY_VOLUMEUP, EV_KEY = 114, 115, 1
EVENT = struct.Struct("llHHi")
EVIOCGRAB, EVIOCSCLOCKID = 0x40044590, 0x400445A0
INPUTS = Path("/sys/class/input")


def has_keys(bitmap, keys):
    """sysfs の capabilities/key を読む。右端の語が 0 番からのキーを表す。"""
    words = [int(word, 16) for word in bitmap.split()][::-1]
    size = struct.calcsize("l") * 8
    return all(key // size < len(words) and words[key // size] >> key % size & 1 for key in keys)


def find(inputs=INPUTS):
    """つながっているレシーバーを [(入力のパス, 名前, 動作を確かめた機種か)] で返す。"""
    found = []
    for event in sorted(inputs.glob("event*")):
        try:
            read = lambda name: (event / "device" / name).read_text().strip()
            if int(read("id/vendor"), 16) != VENDOR or int(read("id/bustype"), 16) != 3:
                continue
            product, name = int(read("id/product"), 16), read("name")
            label = name.lower()
            if product not in KNOWN and not any(known in label for known in NAMES):
                continue
            if has_keys(read("capabilities/key"), (KEY_VOLUMEDOWN, KEY_VOLUMEUP)):
                found.append((f"/dev/input/{event.name}", KNOWN.get(product, name), product == CONFIRMED))
        except (OSError, ValueError):
            continue
    return found


class Buttons:
    """ボタンをこのプログラムだけで受け取る。音量キーとしてほかに伝わらないようにする。"""

    def __init__(self, path):
        self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(self.fd, EVIOCSCLOCKID, struct.pack("i", time.CLOCK_MONOTONIC))
            fcntl.ioctl(self.fd, EVIOCGRAB, 1)
        except OSError:
            os.close(self.fd)
            raise
        self.active, self.rest = set(), b""

    def read(self, timeout):
        """timeout 秒まで待ち、[(押されているか, 時刻 ms)] を返す。抜かれたら OSError。"""
        if not select.select([self.fd], [], [], timeout)[0]:
            return []
        data = self.rest + os.read(self.fd, EVENT.size * 64)
        if not data:
            raise OSError("レシーバーが外されました")
        edges = []
        for offset in range(0, len(data) - EVENT.size + 1, EVENT.size):
            seconds, micros, kind, code, value = EVENT.unpack_from(data, offset)
            if kind != EV_KEY or code not in (KEY_VOLUMEDOWN, KEY_VOLUMEUP) or value not in (0, 1):
                continue
            # 2 つのキーが別々に、または同時に届く。どちらかが押されている間を「押している」とする。
            before = bool(self.active)
            (self.active.add if value else self.active.discard)(code)
            if bool(self.active) != before:
                edges.append((bool(self.active), seconds * 1000 + micros // 1000))
        self.rest = data[len(data) - len(data) % EVENT.size:]
        return edges

    def close(self):
        os.close(self.fd)


def audio_source():
    """レシーバーのマイクの、PipeWire での名前。なければ None。"""
    done = subprocess.run(["env", "LC_ALL=C", "pactl", "list", "sources"], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=5)
    for block in done.stdout.split("\n\n"):
        name = re.search(r"^\s*Name: (\S+)$", block, re.M)
        if (name and not name[1].endswith(".monitor")
                and re.search(r'device\.vendor\.id = "(0x)?2ca3"', block, re.I)
                and 'device.bus = "usb"' in block):
            return name[1]
    return None


class Capture:
    """レシーバーの音声を読む。誰かが録音している間だけ動かす。"""
    CHUNK = 960  # 10 ms。48 kHz、16 ビット、1 チャンネル

    def __init__(self, source):
        self.process = subprocess.Popen(
            ["parec", f"--device={source}", "--format=s16le", "--rate=48000", "--channels=1",
             "--raw", "--latency-msec=20", "--client-name=dji-vibe-mic"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        os.set_blocking(self.process.stdout.fileno(), False)
        self.heard = time.monotonic()

    def read(self):
        """届いている分を返す。止まっていたら OSError。"""
        try:
            data = os.read(self.process.stdout.fileno(), 65536)
        except BlockingIOError:
            data = None
        if data:
            self.heard = time.monotonic()
            return data[:len(data) - len(data) % 2]
        if data == b"" or self.process.poll() is not None or time.monotonic() - self.heard > 0.95:
            raise OSError("レシーバーの音声が止まりました")
        return b""

    def close(self):
        self.process.kill()
        self.process.wait()
        self.process.stdout.close()
