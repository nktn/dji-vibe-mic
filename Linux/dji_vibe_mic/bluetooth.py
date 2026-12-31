"""マイクの検索、サービス照会、接続。"""
import re
import socket
import struct
import subprocess

CHANNEL = 12
MODELS = {"mini": "DJI Mic Mini", "mini2": "DJI Mic Mini 2", "mini2s": "DJI Mic Mini 2S",
          "": "DJI Mic", "2": "DJI Mic 2", "3": "DJI Mic 3"}
NAME = re.compile(r"DJI[ -]?Mic(?:[ -]?(Mini ?2S|Mini ?2|Mini)|[ -]?([23]))?"
                  r"(?: *[-_] *[0-9A-Z]{6}| *\([0-9A-Z]{6}\))?", re.I)
SHARED = re.compile(r"DJI-MICX-(?:[0-9A-Z]{4}|[0-9A-Z]{6})", re.I)
CONFIRMED = ("DJI Mic Mini", "DJI Mic Mini 2")


def model(name):
    """名前から機種を推定する。DJI のマイクでなければ None。"""
    name = name.strip()
    if SHARED.fullmatch(name):
        return "DJI Mic (機種不明)"
    if re.fullmatch(r"DJI-MIC2-[0-9A-Z]{4}", name, re.I):
        return "DJI Mic 2"
    found = NAME.fullmatch(name)
    return found and MODELS[(found[1] or found[2] or "").lower().replace(" ", "")]


class Unsupported(OSError):
    """つなぎ直すまで再試行しても変わらない失敗。"""


def bluetoothctl(*args):
    return subprocess.run(["bluetoothctl", *args], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=10).stdout


def paired():
    """[(アドレス, 名前, 接続中か, 電池残量 or None)]"""
    found = []
    for address, name in re.findall(r"^Device ([0-9A-F:]{17}) (.+)$", bluetoothctl("devices"), re.M):
        if model(name):
            info = bluetoothctl("info", address)
            level = re.search(r"Battery Percentage: \S+ \((\d+)\)", info)
            found.append((address, name, "Connected: yes" in info, level and int(level[1])))
    return found


def choose(connected, preferred, pinned):
    """使う 1 台を決める。切れたマイクの代わりに、別のマイクへ勝手に移らない。"""
    if preferred or pinned:
        wanted = preferred or pinned
        return wanted if wanted in connected else None
    if len(connected) > 1:
        raise OSError("送信機を選択: DJI のマイクが複数接続されています。設定ファイルで 1 台を選んでください")
    return connected[0] if connected else None


def powered():
    """Bluetooth がオンか。確認できないときはオンとみなす。"""
    try:
        return "Powered: no" not in bluetoothctl("show")
    except (OSError, subprocess.SubprocessError):
        return True


def _element(data, i):
    kind, size = data[i] >> 3, data[i] & 7
    i += 1
    if kind == 0:
        return kind, i, i
    if size < 5:
        length = 1 << size
    else:
        width = 1 << (size - 5)
        length = int.from_bytes(data[i:i + width], "big")
        i += width
    return kind, i, i + length


def rfcomm_channels(data):
    """SDP 応答から RFCOMM のチャンネル番号を集める。"""
    found = []

    def walk(i, end):
        items = []
        while i < end:
            kind, start, stop = _element(data, i)
            if stop > end:
                raise ValueError("SDP 応答が壊れています")
            items.append((kind, data[start:stop]))
            if kind in (6, 7):
                walk(start, stop)
            i = stop
        if len(items) >= 2 and items[0][0] == 3 and items[1][0] == 1:
            uuid = int.from_bytes(items[0][1], "big")
            if uuid in (0x0003, 0x0000000300001000800000805F9B34FB):
                found.append(int.from_bytes(items[1][1], "big"))

    walk(0, len(data))
    return found


def query_channels(address):
    body, more = b"", b"\x00"
    with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP) as s:
        s.settimeout(10)
        s.connect((address, 1))
        for tid in range(1, 20):
            params = b"\x35\x03\x19\x11\x01\xff\xff\x35\x03\x09\x00\x04" + more
            s.send(struct.pack(">BHH", 6, tid, len(params)) + params)
            reply = s.recv(4096)
            if len(reply) < 8 or reply[0] != 7:
                break
            count = struct.unpack(">H", reply[5:7])[0]
            body += reply[7:7 + count]
            more = reply[7 + count:]
            if not more or more[0] == 0:
                return rfcomm_channels(body)
    raise OSError("サービス照会に失敗しました")


def connect(address):
    try:
        channels = query_channels(address)
    except (ValueError, IndexError) as error:
        raise OSError(f"サービス照会の応答を読めません: {error}") from error
    if channels != [CHANNEL]:
        # 別のチャンネルを試すとマイクが固まるという報告がある。
        raise Unsupported(f"対応する通信チャンネルがありません: {channels}")
    s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
    try:
        s.settimeout(10)
        s.connect((address, CHANNEL))
    except OSError:
        s.close()
        raise
    return s
