#!/usr/bin/python3
"""DJI Mic Mini の Bluetooth 直結を Linux で確かめるスクリプト。

使い方: /usr/bin/python3 dji_probe.py [--seconds 40] [--address XX:XX:..] [--wav test.wav]

- 送信するのは接続とサービス照会だけで、マイクへの制御命令は送らない。
- 開くのは、マイク自身がシリアル通信用と申告した 12 番チャンネルだけ。
- 音声は --wav を付けたときだけ保存する。ネットワークには何も送らない。
通信形式は Misakago/dji-vibe-mic (MIT) の Radio.swift に基づく。
"""
import argparse
import array
import ctypes
import ctypes.util
import math
import re
import socket
import struct
import subprocess
import sys
import time
import wave

CHANNEL = 12
RATE, FRAME_US, VOICE_BYTES, SAMPLES, REPORT = 48000, 5000, 111, 240, 22


def checksum(data):
    crc = 0x77
    for octet in data:
        crc ^= octet
        for _ in range(8):
            crc = (crc >> 1) ^ (0x8C if crc & 1 else 0)
    return crc


class Radio:
    """バイト列を音声フレームとボタン状態に分ける。"""

    def __init__(self, on_button, on_voice):
        self.on_button, self.on_voice = on_button, on_voice
        self.buf, self.status = bytearray(), bytearray()
        self.previous = None
        self.frames = self.reports = self.lost = self.garbage = self.bad = 0

    def feed(self, data):
        self.buf += data
        i = 0
        while i < len(self.buf):
            if self.buf[i] != 0xAA:
                self.garbage += 1
                self.status.clear()
                i += 1
                continue
            if len(self.buf) - i < 3:
                break
            word = self.buf[i + 1] << 8 | self.buf[i + 2]
            count = word >> 10
            end = i + 3 + 125 * count + (word & 0x3FF)
            if count > 8:
                self.garbage += 1
                self.status.clear()
                i += 1
                continue
            if end >= len(self.buf):
                break
            if self.buf[end] != 0xA5:
                self.garbage += 1
                self.status.clear()
                i += 1
                continue
            for n in range(count):
                base = i + 3 + 125 * n
                self._frame(bytes(self.buf[base:base + 125]))
            i = end + 1
        del self.buf[:i]

    def _frame(self, frame):
        number = frame[12]
        if self.previous is not None:
            step = (number - self.previous) & 0xFF
            if step == 0:
                return
            if step != 1:
                self.lost += step - 1
                self.status.clear()
        self.previous = number
        self.frames += 1
        if frame[6] != 0x55 or frame[10] != 0x10:
            self.bad += 1
            self.status.clear()
            return
        self.on_voice(frame[13:13 + VOICE_BYTES])
        if not self.status and frame[11] != 0x55:
            return
        self.status.append(frame[11])
        if len(self.status) < REPORT:
            return
        s = self.status
        if (s[1] & 0x7F == REPORT and s[7] == 1 and s[8] == 0x77
                and s[12] <= 1 and s[9] == checksum(s[10:])):
            self.reports += 1
            pressed = s[12] == 1
            self.status = bytearray()
            self.on_button(pressed)
        else:
            nxt = s.find(0x55, 1)
            self.status = s[nxt:] if nxt > 0 else bytearray()


class Decoder:
    def __init__(self, path=None):
        path = path or ctypes.util.find_library("lc3")
        if not path:
            raise OSError("liblc3 がありません")
        lib = ctypes.CDLL(path)
        lib.lc3_decoder_size.restype = ctypes.c_uint
        size = lib.lc3_decoder_size(FRAME_US, RATE)
        if not size:
            raise OSError("この liblc3 は 5 ms フレームに未対応です")
        self.mem = ctypes.create_string_buffer(size + 16)
        aligned = (ctypes.addressof(self.mem) + 15) & ~15
        lib.lc3_setup_decoder.restype = ctypes.c_void_p
        lib.lc3_setup_decoder.argtypes = [ctypes.c_int] * 3 + [ctypes.c_void_p]
        self.handle = lib.lc3_setup_decoder(FRAME_US, RATE, 0, aligned)
        if not self.handle:
            raise OSError("liblc3 を初期化できません")
        self.fn = lib.lc3_decode
        self.fn.restype = ctypes.c_int
        self.fn.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int,
                            ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        self.out = (ctypes.c_int16 * SAMPLES)()
        self.concealed = self.failed = 0

    def decode(self, payload):
        code = self.fn(self.handle, payload, len(payload), 0, self.out, 1)
        self.concealed += code == 1
        self.failed += code < 0
        return array.array("h", self.out)


def element(data, i):
    """SDP のデータ要素を 1 つ読み、(種類, 値の範囲, 次の位置) を返す。"""
    kind, size = data[i] >> 3, data[i] & 7
    i += 1
    if kind == 0:
        return kind, i, i, i
    if size < 5:
        length = 1 << size
    else:
        width = 1 << (size - 5)
        length = int.from_bytes(data[i:i + width], "big")
        i += width
    return kind, i, i + length, i + length


def rfcomm_channels(data):
    """応答から RFCOMM (0x0003) のチャンネル番号を集める。"""
    found = []

    def walk(start, end):
        items, i = [], start
        while i < end:
            kind, a, b, i = element(data, i)
            if b > end:
                raise ValueError("SDP 応答が壊れています")
            items.append((kind, a, b))
            if kind in (6, 7):
                walk(a, b)
        if (len(items) >= 2 and items[0][0] == 3 and items[1][0] == 1
                and int.from_bytes(data[items[0][1]:items[0][2]], "big") in
                (0x0003, 0x0000000300001000800000805F9B34FB)):
            found.append(int.from_bytes(data[items[1][1]:items[1][2]], "big"))

    walk(0, len(data))
    return found


def query_channels(address):
    """マイクが申告するシリアル通信 (0x1101) のチャンネル番号を問い合わせる。"""
    body, more = b"", b"\x00"
    with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET,
                       socket.BTPROTO_L2CAP) as s:
        s.settimeout(10)
        s.connect((address, 1))
        for tid in range(1, 20):
            params = (b"\x35\x03\x19\x11\x01" + b"\xff\xff"
                      + b"\x35\x03\x09\x00\x04" + more)
            s.send(struct.pack(">BHH", 6, tid, len(params)) + params)
            reply = s.recv(4096)
            if len(reply) < 8 or reply[0] != 7:
                raise ValueError("サービス照会に失敗しました")
            count = struct.unpack(">H", reply[5:7])[0]
            body += reply[7:7 + count]
            more = reply[7 + count:]
            if not more or more[0] == 0:
                return rfcomm_channels(body)
    raise ValueError("サービス照会が終わりません")


def bluetoothctl(*args):
    return subprocess.run(["bluetoothctl", *args], capture_output=True,
                          text=True, timeout=10).stdout


def find_device(wanted):
    pairs = re.findall(r"^Device ([0-9A-F:]{17}) (.+)$", bluetoothctl("devices"), re.M)
    if wanted:
        return wanted.upper(), dict(pairs).get(wanted.upper(), "名前不明")
    hits = [(a, n) for a, n in pairs if "DJI" in n.upper()]
    if len(hits) != 1:
        for a, n in hits:
            print(f"  {a}  {n}")
        sys.exit("DJI マイクが複数あります。--address で指定してください。" if hits
                 else "DJI マイクが見つかりません。先にペアリングしてください。")
    return hits[0]


def show_name(name):
    return re.sub(r"-\w{4,}$", "-****", name)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=40)
    ap.add_argument("--address")
    ap.add_argument("--wav", help="音声をこのファイルに保存する")
    args = ap.parse_args()
    if not hasattr(socket, "AF_BLUETOOTH"):
        sys.exit("この Python は Bluetooth 非対応です。/usr/bin/python3 で実行してください。")

    address, name = find_device(args.address)
    print(f"機器: {show_name(name)}")
    if "Connected: yes" not in bluetoothctl("info", address):
        sys.exit("未接続です。Bluetooth 設定でマイクを接続してから、もう一度実行してください。")
    try:
        channels = query_channels(address)
    except (OSError, ValueError) as error:
        sys.exit(f"サービス照会エラー: {error}")
    print(f"シリアル通信のチャンネル: {channels}")
    if channels != [CHANNEL]:
        sys.exit("想定の 12 番だけではないため、安全のため接続しません。この結果を送ってください。")

    try:
        decoder = Decoder()
    except (OSError, AttributeError) as error:
        decoder = None
        print(f"音声の復号は省略します ({error})")

    start = time.monotonic()
    state = {"down": None, "since": 0.0, "last": None, "presses": 0}
    gaps, holds = [], []
    level = {"sum": 0.0, "n": 0, "peak": 0}
    out = None
    if args.wav and decoder:
        out = wave.open(args.wav, "wb")
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)

    def on_button(pressed):
        now = time.monotonic()
        if state["last"] is not None:
            gaps.append(now - state["last"])
        state["last"] = now
        if pressed != state["down"]:
            if pressed:
                state["presses"] += 1
                state["since"] = now
                print(f"  {now - start:6.2f}s ボタン 押した ({state['presses']}回目)", flush=True)
            elif state["down"]:
                holds.append(now - state["since"])
                print(f"  {now - start:6.2f}s ボタン 離した", flush=True)
            state["down"] = pressed

    def on_voice(payload):
        if not decoder:
            return
        pcm = decoder.decode(payload)
        level["sum"] += sum(v * v for v in pcm)
        level["n"] += len(pcm)
        level["peak"] = max(level["peak"], max(pcm), -min(pcm))
        if out:
            out.writeframes(pcm.tobytes())

    radio = Radio(on_button, on_voice)
    total, note = 0, "時間どおり終了"
    with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM) as s:
        s.settimeout(10)
        try:
            s.connect((address, CHANNEL))
        except OSError as error:
            sys.exit(f"12 番チャンネルに接続できません: {error}")
        start = time.monotonic()
        print(f"接続しました。{args.seconds} 秒間、話しながら 3 秒おきに 1 回ずつ、"
              "ペアリングボタンを短く押してください。")
        s.settimeout(3)
        try:
            while time.monotonic() - start < args.seconds:
                data = s.recv(4096)
                if not data:
                    note = "マイク側から切断"
                    break
                total += len(data)
                radio.feed(data)
        except TimeoutError:
            note = "3 秒間データが届かず終了"
        except OSError as error:
            note = f"通信エラー: {error}"
        except KeyboardInterrupt:
            note = "手動で終了"
    if out:
        out.close()

    seconds = max(time.monotonic() - start, 0.001)
    print("\n===== 結果（ここから下を送ってください） =====")
    print(f"終了理由: {note} / {seconds:.1f} 秒 / {total} バイト")
    print(f"音声フレーム: {radio.frames} (毎秒 {radio.frames / seconds:.0f}、想定 200) "
          f"/ 欠落 {radio.lost} / 不正 {radio.bad} / 読み飛ばし {radio.garbage}")
    print(f"ボタン報告: {radio.reports} / 押下 {state['presses']} 回")
    if gaps:
        print(f"報告間隔: 平均 {sum(gaps) / len(gaps) * 1000:.0f} ms / 最大 {max(gaps) * 1000:.0f} ms")
    if holds:
        print(f"押下時間: {', '.join(f'{h * 1000:.0f}' for h in holds)} ms")
    if decoder and level["n"]:
        rms = math.sqrt(level["sum"] / level["n"])
        print(f"音量: 平均 {rms:.0f} / 最大 {level['peak']} (32767 が上限) "
              f"/ 復号失敗 {decoder.failed} / 補間 {decoder.concealed}")


if __name__ == "__main__":
    main()
