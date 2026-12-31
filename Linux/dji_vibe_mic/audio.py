"""LC3 の復号、音量の調整、仮想マイク。"""
import array
import ctypes
import ctypes.util
import fcntl
import math
import os
import stat
import struct
import termios
import threading
import time

from .desktop import RUNTIME, run

RATE, FRAME_US, SAMPLES, MAX_CONCEAL = 48000, 5000, 240, 4
SOURCE = "dji_vibe_mic"
S16 = 0


def gain_table(gain_db):
    """16 bit の値から、音量を上げた後の値を引く表。負の値は負の添字でそのまま引ける。

    元アプリの Audio.swift と同じく、最大の 75% を超えた分だけをなだらかに抑える。
    """
    gain = 10 ** (gain_db / 20) / 32768

    def convert(sample):
        value = abs(sample) * gain
        if value > 0.75:
            value = 1 - 0.25 / (1 + 4 * (value - 0.75))
        return round(value * 32767) * (1 if sample >= 0 else -1)

    return array.array("h", map(convert, [*range(32768), *range(-32768, 0)]))


class Decoder:
    def __init__(self, path=None, gain_db=6):
        self.set_gain(gain_db)
        path = path or ctypes.util.find_library("lc3")
        if not path:
            raise OSError("liblc3 がありません (sudo pacman -S liblc3)")
        lib = ctypes.CDLL(path)
        lib.lc3_decoder_size.restype = ctypes.c_uint
        size = lib.lc3_decoder_size(FRAME_US, RATE)
        if not size:
            raise OSError("この liblc3 は 5 ms フレームに未対応です")
        self._memory = ctypes.create_string_buffer(size + 16)
        self._aligned = (ctypes.addressof(self._memory) + 15) & ~15
        self._setup = lib.lc3_setup_decoder
        self._setup.restype = ctypes.c_void_p
        self._setup.argtypes = [ctypes.c_int] * 3 + [ctypes.c_void_p]
        self._decode = lib.lc3_decode
        self._decode.restype = ctypes.c_int
        self._decode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int,
                                 ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        self._out = (ctypes.c_int16 * SAMPLES)()
        self.concealed = 0
        self.reset()

    def set_gain(self, gain_db):
        self._gain = gain_table(gain_db)

    def reset(self):
        self.previous = None
        self._handle = self._setup(FRAME_US, RATE, 0, self._aligned)
        if not self._handle:
            raise OSError("liblc3 を初期化できません")

    def decode(self, sequence, payload):
        """16 bit の PCM を返す。短い欠落は補間する。"""
        pcm = b""
        if self.previous is not None:
            missing = ((sequence - self.previous) & 0xFF) - 1
            if missing < 0:
                return pcm
            if missing > MAX_CONCEAL:
                self.reset()
            else:
                for _ in range(missing):
                    pcm += self._one(None)
        self.previous = sequence
        return pcm + self._one(payload)

    def _one(self, payload):
        code = self._decode(self._handle, payload, len(payload or b""), S16, self._out, 1)
        self.concealed += code != 0
        if code < 0:
            return bytes(2 * SAMPLES)
        return array.array("h", map(self._gain.__getitem__, self._out)).tobytes()


def level(pcm):
    """元アプリの電平表示と同じ 0〜1 の値。-60 dB 以下を 0 とする。"""
    samples = array.array("h", pcm)
    if not samples:
        return 0.0
    rms = math.sqrt(sum(v * v for v in samples) / len(samples)) / 32768
    return min(1.0, max(0.0, (20 * math.log10(max(rms, 1e-5)) + 60) / 60))


class VirtualMic:
    """PipeWire の pipe-source。誰も録音していない間は復号せず、無音だけを置く。"""

    SILENCE = bytes(4096)  # 約 43 ms。待機中に置いておく量で、減れば誰かが読んでいる
    LIMIT = 12288          # 約 128 ms。ここまでたまったら読み手はいない

    def __init__(self, directory=None):
        self.path = (directory or RUNTIME / "dji-vibe-mic") / "audio.fifo"
        self.fd = self.module = None
        self.lock, self.opening = threading.RLock(), threading.Lock()
        self.reading = False
        self.retry_at = 0.0
        self.error = None
        self.failures = 0

    @property
    def ready(self):
        return self.fd is not None

    def open(self):
        self.close()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.exists() and not stat.S_ISFIFO(self.path.stat().st_mode):
            raise OSError(f"{self.path} が FIFO ではありません")
        if not self.path.exists():
            os.mkfifo(self.path, 0o600)
        for module in self._modules():
            run("pactl", "unload-module", module)
        self.module = run(
            "pactl", "load-module", "module-pipe-source", f"source_name={SOURCE}",
            f"file={self.path}", "format=s16le", f"rate={RATE}", "channels=1",
            "source_properties=device.description=DJI-Vibe-Mic").strip()
        # 読み出しもできる形で開き、たまった古い音をこちらで捨てられるようにする。
        self.fd = os.open(self.path, os.O_RDWR | os.O_NONBLOCK)
        fcntl.fcntl(self.fd, fcntl.F_SETPIPE_SZ, 16384)
        self._mute()
        # 音量は復号時に上げてある。以前の音量が復元されて二重にならないよう 100% に戻す。
        run("pactl", "set-source-volume", SOURCE, "100%")

    @staticmethod
    def _modules():
        return [line.split("\t")[0] for line in run("pactl", "list", "short", "modules").splitlines()
                if f"source_name={SOURCE} " in line + " "]

    def _mute(self):
        """たまった音を無音に置き換える。次の録音に前の音が混ざらない。"""
        with self.lock:
            self.reading = False
            try:
                while os.read(self.fd, 4096):
                    pass
            except BlockingIOError:
                pass
            os.write(self.fd, self.SILENCE)

    def ensure(self):
        """使える状態なら True。失敗したら 10 秒おきに作り直す。"""
        with self.opening:
            if self.fd is not None:
                return True
            if time.monotonic() < self.retry_at:
                return False
            try:
                self.open()
                self.error = None
            except Exception as error:  # 音声が使えなくてもボタンは動かし続ける
                self.close()
                self.failures += 1
                self.retry_at = time.monotonic() + 10
                if str(error) != self.error:
                    self.error = str(error)
                    print(f"仮想マイクを作れません: {error}", flush=True)
            return self.fd is not None

    def check(self):
        """PipeWire の再起動などで消えていたら閉じる。次の ensure で作り直す。"""
        if self.fd is not None:
            try:
                alive = self.module in self._modules()
            except Exception:
                alive = False
            if not alive:
                self.close()

    def _waiting(self):
        return struct.unpack("i", fcntl.ioctl(self.fd, termios.FIONREAD, bytes(4)))[0]

    def wanted(self):
        """録音しているアプリがあるか。"""
        with self.lock:
            if self.fd is None:
                return False
            if not self.reading:
                self.reading = self._waiting() < len(self.SILENCE)
            return self.reading

    def write(self, pcm):
        with self.lock:
            if self.fd is None:
                return
            if self._waiting() + len(pcm) > self.LIMIT:
                self._mute()
                return
            try:
                os.write(self.fd, pcm)
            except BlockingIOError:
                self._mute()

    def close(self):
        with self.lock:
            fd, self.fd, self.reading = self.fd, None, False
            if fd is not None:
                os.close(fd)
        if self.module:
            try:
                run("pactl", "unload-module", self.module)
            except Exception:
                pass
        self.module = None
