"""公開済みの状態バイトから、マイクが送るのと同じ形のデータを作る。実際の声は含まない。"""
import ctypes
import math
import subprocess
import sys
import tempfile
from pathlib import Path

LINUX = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LINUX))

REPORTS = [tuple(bytes.fromhex(r) for r in pair) for pair in (
    ("5516052D190000017759022000010020000000000000", "5516052C190000017797022001010020000000000000"),
    ("551605041900000177E6000000050008000000000000", "55160507190000017728000001050008000000000000"),
    ("55160501190000017794100000040008000000000000", "5516050819000001775A100001040008000000000000"),
)]


def report(down, version=1):
    return REPORTS[version][down]


def reports(bits, version=1):
    return b"".join(report(b == "1", version) for b in bits)


def packets(stream, group=5, voice=lambda _: bytes(111)):
    out = b""
    for base in range(0, len(stream), group):
        chunk = stream[base:base + group]
        out += bytes([0xAA, len(chunk) << 2, 3])
        for i, octet in enumerate(chunk, base):
            out += bytes([0] * 6 + [0x55, 0, 0, 0, 0x10, octet, i & 255]) + voice(i) + b"\0"
        out += b"\xaa\x55\xa5\xa5"
    return out


_built = None


def liblc3():
    """同梱の liblc3 をテスト用にビルドする。"""
    global _built
    if not _built:
        source = LINUX.parent / "Vendor/liblc3"
        _built = tempfile.mkdtemp() + "/liblc3.so"
        subprocess.run(["cc", "-O2", "-shared", "-fPIC", "-std=c11", f"-I{source}/include",
                        f"-I{source}/src", *map(str, sorted((source / "src").glob("*.c"))),
                        "-lm", "-o", _built], check=True, capture_output=True)
    return _built


def sine():
    """1 kHz の音を符号化する関数を返す。"""
    lib = ctypes.CDLL(liblc3())
    lib.lc3_encoder_size.restype = ctypes.c_uint
    memory = ctypes.create_string_buffer(lib.lc3_encoder_size(5000, 48000) + 16)
    lib.lc3_setup_encoder.restype = ctypes.c_void_p
    lib.lc3_setup_encoder.argtypes = [ctypes.c_int] * 3 + [ctypes.c_void_p]
    encoder = lib.lc3_setup_encoder(5000, 48000, 0, (ctypes.addressof(memory) + 15) & ~15)
    lib.lc3_encode.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                               ctypes.c_int, ctypes.c_int, ctypes.c_void_p]

    def voice(frame, _keep=memory):
        wave = (ctypes.c_int16 * 240)(*(
            int(8000 * math.sin(math.pi * (frame * 240 + i) / 24)) for i in range(240)))
        out = ctypes.create_string_buffer(111)
        assert lib.lc3_encode(encoder, 0, wave, 1, 111, out) == 0
        return out.raw
    return voice
