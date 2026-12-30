"""マイクの検索、サービス照会、接続。"""
import re
import socket
import struct
import subprocess

CHANNEL = 12
# 初代 Mic Mini だけを対象にする。Mini 2 などは名前で除く。
MINI = re.compile(r"\s*DJI ?Mic ?Mini(?:\s*[-_]\s*[0-9A-Z]{6}|\s*\([0-9A-Z]{6}\))?\s*", re.I)


def bluetoothctl(*args):
    return subprocess.run(["bluetoothctl", *args], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=10).stdout


def find_connected():
    """接続済みの Mic Mini のアドレス。なければ None。"""
    hits = [address for address, name in
            re.findall(r"^Device ([0-9A-F:]{17}) (.+)$", bluetoothctl("devices"), re.M)
            if MINI.fullmatch(name) and "Connected: yes" in bluetoothctl("info", address)]
    if len(hits) > 1:
        raise OSError("Mic Mini が複数接続されています。1 台だけにしてください")
    return hits[0] if hits else None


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


def connect():
    """接続済みのソケットを返す。マイクがつながっていなければ None。"""
    address = find_connected()
    if not address:
        return None
    try:
        channels = query_channels(address)
    except (ValueError, IndexError) as error:
        raise OSError(f"サービス照会の応答を読めません: {error}") from error
    if channels != [CHANNEL]:
        # 別のチャンネルを試すとマイクが固まるという報告がある。
        raise OSError(f"想定外のチャンネルです: {channels}")
    s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
    try:
        s.settimeout(10)
        s.connect((address, CHANNEL))
    except OSError:
        s.close()
        raise
    return s
