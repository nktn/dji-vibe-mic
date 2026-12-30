"""LC3 の復号と仮想マイク。"""
import ctypes
import ctypes.util
import errno
import fcntl
import os
import stat
import time

from .desktop import RUNTIME, run

RATE, FRAME_US, SAMPLES, MAX_CONCEAL = 48000, 5000, 240, 4
SOURCE = "dji_vibe_mic"
S16 = 0


class Decoder:
    def __init__(self, path=None):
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
        return bytes(self._out) if code >= 0 else bytes(2 * SAMPLES)


class VirtualMic:
    """PipeWire の pipe-source。読み手が遅れたら古い音をためずに捨てる。"""

    def __init__(self, gain_db=6, directory=None):
        self.gain_db = gain_db
        self.path = (directory or RUNTIME / "dji-vibe-mic") / "audio.fifo"
        self.fd = self.module = None
        self.retry_at = 0.0
        self.error = None

    def open(self):
        self.close()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.exists() and not stat.S_ISFIFO(self.path.stat().st_mode):
            raise OSError(f"{self.path} が FIFO ではありません")
        if not self.path.exists():
            os.mkfifo(self.path, 0o600)
        for line in run("pactl", "list", "short", "modules").splitlines():
            if f"source_name={SOURCE} " in line + " ":
                run("pactl", "unload-module", line.split("\t")[0])
        self.module = run(
            "pactl", "load-module", "module-pipe-source", f"source_name={SOURCE}",
            f"file={self.path}", "format=s16le", f"rate={RATE}", "channels=1",
            "source_properties=device.description=DJI-Vibe-Mic").strip()
        self.fd = os.open(self.path, os.O_WRONLY | os.O_NONBLOCK)
        # 録音を始めたときに古い音が混ざらないよう、ためる量を約 40 ms に抑える。
        fcntl.fcntl(self.fd, fcntl.F_SETPIPE_SZ, 4096)
        # 符号付きの dB は相対指定になるため、絶対値に直して渡す。
        run("pactl", "set-source-volume", SOURCE, str(round(65536 * 10 ** (self.gain_db / 60))))

    def write(self, pcm):
        if self.fd is None:
            if time.monotonic() < self.retry_at:
                return
            try:
                self.open()
                self.error = None
            except Exception as error:  # 音声が使えなくてもボタンは動かし続ける
                self.close()
                self.retry_at = time.monotonic() + 10
                if str(error) != self.error:
                    self.error = str(error)
                    print(f"仮想マイクを作れません: {error}", flush=True)
                return
        try:
            os.write(self.fd, pcm)
        except BlockingIOError:
            pass
        except OSError as error:
            if error.errno != errno.EPIPE:
                raise
            self.close()

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
        if self.module:
            try:
                run("pactl", "unload-module", self.module)
            except Exception:
                pass
        self.fd = self.module = None
